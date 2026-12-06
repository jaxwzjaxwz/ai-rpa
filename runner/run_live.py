"""Live joint run: let runner/run_case.py drive real UFO, then convert + check.

Requires the baseline environment (Python 3.12, UFO installed, model.local.json with a key).
This wrapper does not modify UFO internals.

Usage:
    python runner/run_live.py --out runs/live_web_success
"""
import argparse
import json
import re
import shutil
import subprocess
import sys
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from tempfile import TemporaryDirectory
from pathlib import Path

RUNNER_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(RUNNER_DIR.parent))

from trajectory.convert_ufo import convert  # noqa: E402
from trajectory.live_annotations import sync_live_trajectory  # noqa: E402
from checker.web_submit import check  # noqa: E402
from checker.multimodal_web import apply_business_evidence, verify  # noqa: E402

from fixture_server import make_server, query_result
from web_scenarios import POST_VERIFICATION, RESULT_QUERY_SCENARIOS, SCENARIOS

WEB_CASES = ("web_success", "web_failure", "web_false_success")
TASK_STATUS = {"continue": "completed", "stop": "stopped",
               "pause": "paused", "terminated": "terminated"}


def observed_check(task_id, source, withhold_saved_record):
    if not withhold_saved_record:
        return check(task_id, source)
    with TemporaryDirectory() as observed:
        for name in ("manifest.json", "server_events.jsonl"):
            if (source / name).is_file():
                shutil.copy2(source / name, observed)
        return check(task_id, observed)


def collect_step(raw_dir, ocr_python):
    if ocr_python is None:
        return verify(raw_dir, include_business=False)
    proc = subprocess.run(
        [str(ocr_python), "-X", "utf8", "-m", "checker.multimodal_web", str(raw_dir),
         "--local-ocr", "--without-business-evidence"],
        cwd=RUNNER_DIR.parent, encoding="utf-8", capture_output=True, check=True, timeout=60,
    )
    return json.loads(proc.stdout)


def check_submission(verification, raw_dir, source_dir, withhold_saved_record):
    checks = []
    for source in (raw_dir, source_dir):
        result = observed_check(verification["task_id"], source, withhold_saved_record)
        apply_business_evidence(verification, result)
        checks.append({"source": str(source), "verdict": verification["verdict"], "check": result})
        if verification["verdict"] != "insufficient_evidence" or verification["step"] is None:
            break
    verification["business_checks"] = checks
    return result


def next_action(verdict):
    return {"success": "continue", "failure": "stop", "insufficient_evidence": "pause"}[verdict]


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def submission_counts(evidence_dir):
    path = evidence_dir / "server_events.jsonl"
    events = [json.loads(line) for line in path.read_text(encoding="utf-8-sig").splitlines()
              if line.strip()] if path.is_file() else []
    return {
        "submissions": sum(event.get("event") == "submission" for event in events),
        "duplicates_blocked": sum(event.get("event") == "duplicate_submission_blocked" for event in events),
    }


@contextmanager
def decision_lock(out):
    with (out / ".decision.lock").open("a+b") as lock:
        if sys.platform == "win32":
            import msvcrt
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def handle_human_command(out, task_id, command, evidence_dir=None):
    """Update the original task from archived evidence, without launching the executor."""
    decision_path = out / "decision.json"
    raw = out / "raw"
    with decision_lock(out):
        decision = read_json(decision_path)
        manifest = read_json(raw / "manifest.json")
        if task_id != decision["task_id"] or task_id != manifest["run_id"]:
            raise ValueError("Task ID does not match the run archive.")
        if decision["next_action"] not in {"pause", "stop"}:
            raise ValueError("The task is already completed or terminated.")
        if (decision.get("missing_field") or decision.get("control_issue")) and command != "terminate":
            raise ValueError("The browser blocked submission. Supply the missing input before executing again.")
        if decision["next_action"] == "stop" and (
                command != "terminate" and not decision.get("recheck_allowed", False)):
            raise ValueError("This stop is terminal. Only termination can be recorded.")

        previous = decision["next_action"]
        counts_before = submission_counts(raw)
        entry = {"timestamp": datetime.now(timezone.utc).isoformat(),
                 "task_id": task_id, "command": command, "previous_action": previous,
                 "archive_counts_before": counts_before}
        if command == "terminate":
            action, reason = "terminated", "Human operator terminated the task."
        else:
            source = evidence_dir or raw
            evidence_manifest = read_json(source / "manifest.json")
            identity = ("run_id", "case", "route", "name", "message", "scenario")
            if any(evidence_manifest.get(key) != manifest.get(key) for key in identity):
                raise ValueError("Evidence does not belong to the original submission.")
            verification = read_json(out / "verification.json")
            fresh_query = None
            if manifest.get("scenario") in RESULT_QUERY_SCENARIOS:
                with make_server(source, 0, result_task=manifest, query_only=True) as server:
                    thread = threading.Thread(target=server.serve_forever, daemon=True)
                    thread.start()
                    try:
                        fresh_query = query_result(server.server_port, task_id)
                    finally:
                        server.shutdown()
                        thread.join()
            result = check(task_id, source, result_query=fresh_query)
            apply_business_evidence(verification, result)
            evidence_counts = submission_counts(source)
            action = next_action(verification["verdict"])
            reason = verification["reason"]
            if counts_before["duplicates_blocked"] or evidence_counts["duplicates_blocked"] or (
                    counts_before["submissions"] > 1 or evidence_counts["submissions"] > 1):
                action, reason = "stop", "Multiple submission attempts require investigation."
            if previous == "stop" and action == "pause":
                action = "stop"
            entry.update(evidence_dir=str(source), evidence_counts=evidence_counts,
                         verification=verification)
            decision["check_status"] = result["status"]
            decision["business_checks"] += 1
        entry.update(next_action=action, reason=reason,
                     archive_counts_after=submission_counts(raw))
        decision.setdefault("human_history", []).append(entry)
        decision.update(next_action=action, reason=reason,
                        status=TASK_STATUS[action],
                        completion_record=decision_path.name if action == "continue" else None)
        # Commit the transition and its evidence together.
        pending = out / ".decision.pending.json"
        pending.write_text(json.dumps(decision, ensure_ascii=False, indent=2), encoding="utf-8")
        pending.replace(decision_path)
        sync_live_trajectory(out, decision)
    return decision


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--runner-dir", type=Path, default=RUNNER_DIR, help="directory containing run_case.py")
    ap.add_argument("--case", choices=WEB_CASES, default="web_success")
    ap.add_argument("--withhold-saved-record", action="store_true",
                    help="simulate an unavailable persistence record in the checker input")
    ap.add_argument("--ocr-python", type=Path, help="Python interpreter with the local OCR dependencies")
    ap.add_argument("--timeout", type=int, default=600)
    ap.add_argument("--scoped", choices=("offline", "cloud", "hybrid"))
    ap.add_argument("--out", required=True)
    ap.add_argument("--stop-file", type=Path, help=argparse.SUPPRESS)
    ap.add_argument("--omit-message", action="store_true")
    ap.add_argument("--message")
    ap.add_argument("--name")
    ap.add_argument("--scenario", choices=SCENARIOS)
    ap.add_argument("--retry-of")
    ap.add_argument("--human", choices=("confirm", "continue-check", "terminate"))
    ap.add_argument("--task-id")
    ap.add_argument("--evidence-dir", type=Path,
                    help="updated evidence for the same task; defaults to the original raw archive")
    args = ap.parse_args()
    out = Path(args.out).resolve()
    if args.human:
        if not args.task_id:
            ap.error("--human requires --task-id")
        if args.human == "terminate" and args.evidence_dir:
            ap.error("termination does not consume --evidence-dir")
        try:
            decision = handle_human_command(
                out, args.task_id, args.human, args.evidence_dir.resolve() if args.evidence_dir else None)
        except (OSError, ValueError, KeyError) as exc:
            ap.error(str(exc))
        print(json.dumps(decision, ensure_ascii=False, indent=2))
        return 0
    if args.task_id or args.evidence_dir:
        ap.error("--task-id and --evidence-dir require --human")
    if args.withhold_saved_record and args.case != "web_success":
        ap.error("--withhold-saved-record requires web_success")
    if args.omit_message and (args.case != "web_success" or not args.scoped
                              or args.message is not None or args.withhold_saved_record):
        ap.error("--omit-message requires a scoped web_success run")
    if any(value is not None and not value.strip() for value in (args.message, args.name)):
        ap.error("--message and --name require nonempty values")
    if args.scenario and (not args.scoped or args.case != SCENARIOS[args.scenario][1]):
        ap.error("--scenario requires scoped execution and a matching case")

    runner_dir = Path(args.runner_dir).resolve()
    out.mkdir(parents=True, exist_ok=False)
    cmd = [sys.executable, "-X", "utf8", "run_case.py", args.case, "--timeout", str(args.timeout)]
    if args.scoped:
        cmd += ["--scoped", args.scoped]
    if args.stop_file:
        cmd += ["--stop-file", str(args.stop_file.resolve())]
    if args.omit_message:
        cmd += ["--omit-message"]
    if args.message is not None:
        cmd += [f"--message={args.message}"]
    if args.name is not None:
        cmd += [f"--name={args.name}"]
    if args.scenario:
        cmd += ["--scenario", args.scenario]
    if args.retry_of:
        cmd += [f"--retry-of={args.retry_of}"]
    print("$", " ".join(cmd), "(cwd=%s)" % runner_dir)
    stdout_path = out / "runner.stdout.log"
    stderr_path = out / "runner.stderr.log"
    try:
        with stdout_path.open("wb") as stdout, stderr_path.open("wb") as stderr:
            proc = subprocess.run(cmd, cwd=runner_dir, stdout=stdout, stderr=stderr)
    except OSError as exc:
        stderr_path.write_text(str(exc), encoding="utf-8")
        print(exc, file=sys.stderr)
        return 2
    stdout_text = stdout_path.read_text(encoding="utf-8", errors="replace")
    print(stdout_text)
    if proc.returncode != 0:
        print(stderr_path.read_text(encoding="utf-8", errors="replace"), file=sys.stderr)

    m = re.search(r"^Run artifacts:[ \t]*(.+)$", stdout_text, re.MULTILINE)
    if not m:
        print("cannot locate run directory from runner output", file=sys.stderr)
        return proc.returncode or 2
    source_dir = (runner_dir / m.group(1).strip()).resolve()
    print("run dir:", source_dir)

    run_dir = out / "raw"
    shutil.copytree(source_dir, run_dir)
    manifest = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8-sig"))
    task_id = manifest["run_id"]
    try:
        verification = collect_step(run_dir, args.ocr_python.resolve() if args.ocr_python else None)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        verification = {
            "task_id": task_id, "step": None, "interface_evidence": [],
            "verdict": "insufficient_evidence",
            "reason": f"Step evidence extraction failed: {type(exc).__name__}",
        }

    check_result = check_submission(verification, run_dir, source_dir, args.withhold_saved_record)
    (out / "verification.json").write_text(json.dumps(verification, ensure_ascii=False, indent=2), encoding="utf-8")

    truth = check(task_id, source_dir) if args.withhold_saved_record else check_result
    if args.withhold_saved_record:
        (out / "ground_truth.json").write_text(
            json.dumps(truth, ensure_ascii=False, indent=2), encoding="utf-8")
    check_passed = verification["verdict"] == "success"
    (out / "check.json").write_text(json.dumps(check_result, ensure_ascii=False, indent=2), encoding="utf-8")
    cancelled = bool(args.stop_file and args.stop_file.exists())
    try:
        trajectory = convert(run_dir, out)
    except (OSError, ValueError, KeyError):
        if not cancelled:
            raise
        trajectory = {"task_id": task_id, "expected": manifest.get("expected"),
                      "outcome": {"status": "cancelled", "task_success": None,
                                  "exit_code": None, "evidence": {}},
                      "stats": {"steps": 0, "screenshots": 0, "missing_screenshots": []}}
    ufo_success = trajectory["outcome"]["task_success"]
    verdict = verification["verdict"]
    if args.withhold_saved_record:
        expected_verdict = "insufficient_evidence"
    else:
        expected_verdict = "success" if args.case == "web_success" else "failure"
    submissions = truth["evidence"]["submission_events"]
    counts = submission_counts(run_dir)
    browser = check_result["evidence"].get("browser_outcome", {})
    missing_field = manifest.get("missing_field") or ("message" if args.omit_message else None)
    missing_input = (missing_field and counts["submissions"] == 0
                     and browser.get("missing_field") == missing_field and browser.get("validation_message"))
    blocked_path = run_dir / "control-blocked.json"
    blocked = read_json(blocked_path) if blocked_path.is_file() else {}
    control_issue = (blocked.get("control") if blocked.get("task_id") == task_id
                     and counts["submissions"] == 0 else None)
    frontend_only = (args.case == "web_false_success" and counts["submissions"] == 0
                     and browser.get("heading") == "Submission successful" and verdict == "failure")
    expected_http = 503 if args.case == "web_failure" else 200
    expected_truth = "completed" if args.case == "web_success" else "not_completed"
    scenario_passed = (
        verdict == expected_verdict and truth["status"] == expected_truth
        and len(submissions) == 1 and submissions[0]["record"]["http_status"] == expected_http
        and counts == {"submissions": 1, "duplicates_blocked": 0}
        and trajectory["outcome"]["exit_code"] == 0
        and bool(trajectory["stats"]["steps"]) and not trajectory["stats"]["missing_screenshots"]
    )
    if args.omit_message or frontend_only:
        scenario_passed = bool(missing_input or frontend_only) and not counts["duplicates_blocked"]
    execution_clean = not proc.returncode and trajectory["outcome"]["exit_code"] == 0
    multiple_attempts = counts["duplicates_blocked"] or counts["submissions"] > 1
    cancelled = cancelled or bool(args.stop_file and args.stop_file.exists())
    if cancelled:
        action, reason = "terminated", "Operator stopped live execution. Existing POST events are preserved."
    elif multiple_attempts:
        action, reason = "stop", "Multiple submission attempts require investigation."
    elif missing_input:
        action, reason = "pause", f"{missing_field.title()} is required. Browser validation blocked Submit before any POST."
    elif control_issue:
        action, reason = "pause", f"Could not uniquely verify an operable {control_issue} control."
    elif frontend_only:
        action, reason = "stop", verification["reason"]
    elif counts["submissions"] == 0:
        action, reason = "stop", "No POST was recorded. See the UFO log for the execution failure."
    elif verdict == "failure":
        action, reason = "stop", verification["reason"]
    elif manifest.get("scenario") in POST_VERIFICATION and len(submissions) == 1:
        action, reason = next_action(verdict), verification["reason"]
    elif not execution_clean:
        if counts["submissions"] == 1 and len(submissions) == 1 and verdict == "insufficient_evidence":
            action, reason = "pause", verification["reason"]
        else:
            action, reason = "stop", "UFO execution did not exit cleanly."
    else:
        action, reason = next_action(verdict), verification["reason"]
    scenario = manifest.get("scenario")
    if scenario in SCENARIOS:
        _, _, expected_posts, expected_saved, expected_action = SCENARIOS[scenario]
        if not missing_field and scenario in {"missing_name", "missing_message"}:
            expected_posts, expected_saved, expected_action = 1, 1, "continue"
        expected_verdict = {"continue": "success", "stop": "failure",
                            "pause": "insufficient_evidence"}[expected_action]
        page_success = (browser.get("heading") == "Submission successful" or
                        any(item.get("claim") == "success" for item in verification["interface_evidence"]))
        scenario_passed = (not counts["duplicates_blocked"] and counts["submissions"] == expected_posts
                           and len(truth["evidence"]["saved_records"]) == expected_saved
                           and action == expected_action and not control_issue
                           and (args.case != "web_false_success" or page_success)
                           and (scenario != "browser_closed" or browser.get("page_close_acknowledged") is True))

    completion = out / "completion.json"
    decision = {
        "task_id": manifest["run_id"],
        "step": "verify_web_submission",
        "next_action": action,
        "status": TASK_STATUS[action],
        "reason": reason,
        "initial_reason": reason,
        "decided_at": datetime.now(timezone.utc).isoformat(),
        "check_status": check_result["status"],
        "checker_report": "check.json",
        "verification_report": "verification.json",
        "business_checks": len(verification["business_checks"]),
        "submission_counts": counts,
        "recheck_allowed": bool(execution_clean and counts["submissions"] == 1
                                and not multiple_attempts and action in {"pause", "stop"}),
        "human_history": [],
        "completion_record": completion.name if action == "continue" else None,
    }
    if cancelled:
        decision["forced_stop_at"] = datetime.now(timezone.utc).isoformat()
    if missing_input:
        decision["missing_field"] = missing_field
    if control_issue:
        decision["control_issue"] = control_issue
    if scenario:
        decision["scenario"] = scenario
    if manifest.get("retry_of"):
        decision["retry_of"] = manifest["retry_of"]
    (out / "decision.json").write_text(json.dumps(decision, ensure_ascii=False, indent=2), encoding="utf-8")
    if action == "continue":
        record = {"task_id": manifest["run_id"], "status": "completed", "verification": "verification.json"}
        completion.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    sync_live_trajectory(out, decision)

    summary = {
        "task_id": trajectory["task_id"],
        "mode": f"live_scoped_{args.scoped}" if args.scoped else "live",
        "expected": trajectory["expected"],
        "ufo_status": trajectory["outcome"]["status"],
        "ufo_task_success": ufo_success,
        "check_status": check_result["status"],
        "verification_verdict": verdict,
        "expected_verification_verdict": expected_verdict,
        "scenario_passed": scenario_passed and not cancelled,
        "withheld_saved_record": args.withhold_saved_record,
        "agent_terminal_status": (trajectory["outcome"]["evidence"] or {}).get("agent_terminal_status"),
        "check_passed": check_passed,
        "consistent": None if ufo_success is None or verdict not in {"success", "failure"}
        else check_passed == ufo_success,
        "steps": trajectory["stats"]["steps"],
        "screenshots": trajectory["stats"]["screenshots"],
        "runner_exit_code": proc.returncode,
        "next_action": action,
        "artifacts": {"trajectory": str(out / "trajectory.json"), "check": str(out / "check.json"),
                      "decision": str(out / "decision.json"), "completion": decision["completion_record"],
                      "verification": str(out / "verification.json")},
    }
    (out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if cancelled else proc.returncode or int(not scenario_passed)


if __name__ == "__main__":
    raise SystemExit(main())

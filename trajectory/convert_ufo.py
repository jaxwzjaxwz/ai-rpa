"""Convert UFO raw logs into the unified trajectory format (v1.1).

Adds: anomalies, verifications, task status history and human decisions,
read from an optional `annotations.jsonl` in the run directory.
"""
import argparse
import csv
import json
import shutil
from pathlib import Path


def read_jsonl(path):
    path = Path(path)
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _action_success(step):
    items = step.get("action_success") or []
    if not items:
        return None
    result = items[0].get("result") or {}
    return result.get("status")


def read_annotations(run_dir):
    return annotation_groups(read_jsonl(Path(run_dir) / "annotations.jsonl"))


def annotation_groups(records):
    anomalies, verifications, statuses, decisions = [], [], [], []
    for a in records:
        kind = a.get("kind")
        if kind == "anomaly":
            anomalies.append({
                "id": a.get("id"),
                "type": a.get("type"),
                "step_id": a.get("step_id"),
                "at": a.get("at"),
                "severity": a.get("severity", "medium"),
                "detail": a.get("detail"),
                "resolved": False,
                "resolution": None,
                "resolved_at": None,
            })
        elif kind == "anomaly_resolution":
            for x in anomalies:
                if x["id"] == a.get("id"):
                    x["resolved"] = True
                    x["resolution"] = a.get("resolution")
                    x["resolved_at"] = a.get("at")
        elif kind == "verification":
            verifications.append({
                "step_id": a.get("step_id"),
                "at": a.get("at"),
                "passed": a.get("passed"),
                "detail": a.get("detail"),
                **{key: a[key] for key in ("evidence_ref", "check_status", "matching_posts",
                                          "matching_saved_records", "result_query") if key in a},
            })
        elif kind == "status":
            statuses.append({
                "at": a.get("at"),
                "from": a.get("from"),
                "to": a.get("to"),
                "reason": a.get("reason"),
                "by": a.get("by", "system"),
            })
        elif kind == "human_decision":
            decisions.append({
                "id": a.get("id"),
                "at": a.get("at"),
                "step_id": a.get("step_id"),
                "action": a.get("action"),
                "reason": a.get("reason"),
                "operator": a.get("operator"),
                "outcome": a.get("outcome"),
                **{key: a[key] for key in ("command", "post_counts_before", "post_counts_after") if key in a},
            })
    return anomalies, verifications, statuses, decisions


def write_steps_csv(path, steps):
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow(["step_id", "agent", "status", "functions", "action_status",
                         "verification", "anomalies", "pre_img", "post_img", "result_text"])
        for step in steps:
            verification = step.get("verification")
            writer.writerow([step["step_id"], step.get("agent"), step.get("agent_status"),
                             ";".join(name for name in step["action"]["functions"] if name),
                             step.get("action_status"), "" if not verification else verification["passed"],
                             ";".join(step.get("anomaly_ids", [])), step.get("pre_img"), step.get("post_img"),
                             str(step.get("result_text") or "")[:200]])


def convert(run_dir, out_dir):
    run_dir, out_dir = Path(run_dir), Path(out_dir)
    manifest = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8-sig"))
    result = json.loads((run_dir / "result.json").read_text(encoding="utf-8-sig"))
    live_trace = run_dir / "trajectory"
    log_dir = live_trace if live_trace.is_dir() else run_dir
    screenshot_dir = live_trace if live_trace.is_dir() else run_dir / "screenshots"
    source_rows = [(line, json.loads(text)) for line, text in enumerate(
        (log_dir / "response.log").read_text(encoding="utf-8-sig").splitlines(), 1)
        if text.strip()] if (log_dir / "response.log").is_file() else []
    rows = [(line, row) for line, row in source_rows if row.get("clean_screenshot_path")]

    anomalies, verifications, statuses, decisions = read_annotations(run_dir)

    shots_dir = out_dir / "screenshots"
    shots_dir.mkdir(parents=True, exist_ok=True)

    steps, missing = [], []
    for i, (source_line, row) in enumerate(rows):
        pre_src = screenshot_dir / Path(row["clean_screenshot_path"]).name
        if i + 1 < len(rows):
            post_src = screenshot_dir / Path(rows[i + 1][1]["clean_screenshot_path"]).name
        else:
            post_src = screenshot_dir / "action_step_final.png"
            if not post_src.exists():
                post_src = pre_src

        pre_name = f"step_{i + 1:04d}_pre.png"
        post_name = f"step_{i + 1:04d}_post.png"
        for src, name in ((pre_src, pre_name), (post_src, post_name)):
            if src.exists():
                shutil.copy2(src, shots_dir / name)
            else:
                missing.append(str(src))

        actions = row.get("action") or []
        step_anoms = [x["id"] for x in anomalies if x.get("step_id") == i + 1]
        step_ver = [v for v in verifications if v.get("step_id") == i + 1]
        steps.append({
            "step_id": i + 1,
            "source_line": source_line,
            "agent": row.get("agent_type"),
            "agent_status": row.get("status"),
            "application": row.get("app_root"),
            "window": row.get("application_process_name"),
            "action": {
                "functions": [a.get("function") for a in actions],
                "calls": row.get("function_call") or [],
                "arguments": [a.get("arguments") for a in actions],
                "targets": [a.get("target") for a in actions],
            },
            "action_status": _action_success(row),
            "result_text": row.get("result"),
            "pre_img": f"screenshots/{pre_name}",
            "post_img": f"screenshots/{post_name}",
            "raw_status": row.get("status"),
            "anomaly_ids": step_anoms,
            "verification": step_ver[-1] if step_ver else None,
        })

    write_steps_csv(out_dir / "steps.csv", steps)

    success = result.get("task_success")
    final_status = "success" if success else ("failed" if success is False else "unknown")

    if statuses:
        latest = statuses[-1]["to"]
        final_status = {"paused": "uncertain", "running": "uncertain",
                        "resumed": "uncertain", "created": "unknown"}.get(latest, latest)
    else:
        statuses = [
            {"at": manifest.get("created_at"), "from": None, "to": "running",
             "reason": "任务开始", "by": "system"},
        ]
        if final_status != "unknown":
            statuses.append({"at": None, "from": "running", "to": final_status,
                             "reason": "运行结束", "by": "system"})

    trajectory = {
        "schema_version": "1.1",
        "task_id": manifest.get("run_id"),
        "source": "ufo",
        "case": manifest.get("case"),
        "app": (rows[0][1].get("app_root") if rows else None) or "msedge.exe",
        "request": manifest.get("request"),
        "expected": manifest.get("expected"),
        "created_at": manifest.get("created_at"),
        "status": final_status,
        "steps": steps,
        "anomalies": anomalies,
        "verifications": verifications,
        "status_history": statuses,
        "human_decisions": decisions,
        "outcome": {
            "task_success": success,
            "status": result.get("status"),
            "exit_code": result.get("exit_code"),
            "elapsed_seconds": result.get("elapsed_seconds"),
            "evidence": result.get("evidence"),
        },
        "stats": {
            "steps": len(steps),
            "screenshots": len(list(shots_dir.glob("*.png"))),
            "missing_screenshots": missing,
            "anomalies": len(anomalies),
            "human_decisions": len(decisions),
        },
    }
    (out_dir / "trajectory.json").write_text(
        json.dumps(trajectory, ensure_ascii=False, indent=2), encoding="utf-8")
    return trajectory


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--run-dir", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    traj = convert(args.run_dir, out)
    print(json.dumps({"task_id": traj["task_id"], "status": traj["status"],
                      "steps": traj["stats"]["steps"],
                      "anomalies": traj["stats"]["anomalies"],
                      "human_decisions": traj["stats"]["human_decisions"],
                      "missing": traj["stats"]["missing_screenshots"]},
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

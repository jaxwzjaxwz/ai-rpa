"""Project verified run and operator decisions onto the R3 trajectory."""

import json
from datetime import datetime, timezone

from trajectory.convert_ufo import annotation_groups, read_jsonl, write_steps_csv


STATES = {"continue": "success", "stop": "failed", "pause": "paused", "terminated": "aborted"}
HUMAN_ACTIONS = {"continue-check": "resume", "confirm": "resume", "terminate": "abort"}


def _load(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def _replace(path, content):
    pending = path.with_suffix(path.suffix + ".pending")
    pending.write_text(content, encoding="utf-8")
    pending.replace(path)


def _verification(report, step_id, at, reference):
    verdict = report.get("verdict")
    business = report.get("business_evidence") or {}
    evidence = business.get("evidence") or {}
    return {
        "kind": "verification", "step_id": step_id, "at": at,
        "passed": {"success": True, "failure": False}.get(verdict),
        "detail": report.get("reason"),
        "evidence_ref": reference,
        "check_status": business.get("status"),
        "matching_posts": len(evidence.get("submission_events", [])),
        "matching_saved_records": len(evidence.get("saved_records", [])),
        "result_query": evidence.get("result_query"),
    }


def _anomaly_type(decision, report, initial_action):
    if decision.get("control_issue"):
        return "element_not_found"
    if decision.get("scenario") == "query_unavailable":
        return "network_error"
    if report.get("interface_conflict") and report.get("verdict") == "failure":
        return "false_success"
    if initial_action == "pause":
        return "result_uncertain"
    return "verification_failed" if report.get("verdict") == "failure" else "unknown"


def project_live_trajectory(out, decision):
    manifest = _load(out / "raw" / "manifest.json")
    initial_report = _load(out / "verification.json")
    trajectory_path = out / "trajectory.json"
    trajectory = _load(trajectory_path) if trajectory_path.is_file() else {
        "task_id": decision["task_id"], "case": manifest.get("case"), "source": "ufo",
        "created_at": manifest.get("created_at"), "steps": [],
        "outcome": _load(out / "raw" / "result.json"),
        "stats": {"steps": 0, "screenshots": 0, "missing_screenshots": []},
    }
    if trajectory["task_id"] != decision["task_id"]:
        raise ValueError("Trajectory and decision task IDs differ")
    source = ((initial_report.get("step") or {}).get("source") or {}).get("line")
    step_id = next((step["step_id"] for step in trajectory["steps"]
                    if source is not None and step.get("source_line") == source), None)
    if step_id is None and source is not None:
        submitted = [step["step_id"] for step in trajectory["steps"]
                     if any(isinstance(target, dict) and (target.get("name") or "").casefold() == "submit"
                            for target in step["action"].get("targets", []))]
        if len(submitted) == 1:
            step_id = submitted[0]
    history = decision.get("human_history", [])
    first_action = history[0]["previous_action"] if history else decision["next_action"]
    first_reason = decision.get("initial_reason") or (
        initial_report.get("reason") if history else decision["reason"])
    checked_at = (initial_report.get("business_evidence") or {}).get("checked_at")
    at = decision.get("decided_at")
    stage = STATES[first_action]
    events = [
        {"kind": "status", "at": manifest.get("created_at"), "from": None, "to": "running",
         "reason": "任务开始", "by": "system"},
    ]
    if decision.get("retry_of"):
        events.append({"kind": "human_decision", "id": f"{decision['task_id']}:human:input",
                       "at": manifest.get("created_at"), "step_id": None, "action": "manual_fix",
                       "reason": f"人工补填或修正后重新执行，原任务 {decision['retry_of']}",
                       "operator": "operator", "outcome": "resumed"})
    events.append(_verification(initial_report, step_id, checked_at or at, "verification.json"))
    anomaly_id = None
    if first_action not in {"continue", "terminated"}:
        anomaly_id = f"{decision['task_id']}:anomaly:1"
        events.append({"kind": "anomaly", "id": anomaly_id, "step_id": step_id,
                       "type": _anomaly_type(decision, initial_report, first_action),
                       "at": at or checked_at, "detail": first_reason})
    events.append({"kind": "status", "at": at or checked_at, "from": "running", "to": stage,
                   "reason": first_reason, "by": "operator" if decision.get("forced_stop_at") else "system"})
    if decision.get("forced_stop_at"):
        events.append({"kind": "human_decision", "id": f"{decision['task_id']}:human:force-stop",
                       "at": decision["forced_stop_at"], "step_id": step_id, "action": "abort",
                       "reason": first_reason, "operator": "operator", "outcome": "aborted"})
    for index, item in enumerate(history, 1):
        next_stage = STATES[item["next_action"]]
        events.append({"kind": "human_decision", "id": f"{decision['task_id']}:human:{index}",
                       "at": item["timestamp"], "step_id": step_id,
                       "action": HUMAN_ACTIONS.get(item["command"], "other"),
                       "reason": item["reason"], "operator": "operator", "outcome": next_stage,
                       "command": item["command"], "post_counts_before": item["archive_counts_before"],
                       "post_counts_after": item["archive_counts_after"]})
        if item.get("verification"):
            events.append(_verification(item["verification"], step_id, item["timestamp"], "decision.json"))
        events.append({"kind": "status", "at": item["timestamp"], "from": stage, "to": next_stage,
                       "reason": item["reason"], "by": "operator"})
        if anomaly_id and next_stage == "success":
            events.append({"kind": "anomaly_resolution", "id": anomaly_id,
                           "at": item["timestamp"], "resolution": item["command"]})
        stage = next_stage
    upstream_records = read_jsonl(out / "raw" / "annotations.jsonl")
    anomalies, verifications, statuses, decisions = annotation_groups(upstream_records + events)
    for step in trajectory["steps"]:
        step["anomaly_ids"] = [event["id"] for event in anomalies if event["step_id"] == step["step_id"]]
        step["verification"] = next((event for event in reversed(verifications)
                                     if event["step_id"] == step["step_id"]), None)
    trajectory.update(schema_version="1.1", status="uncertain" if stage == "paused" else stage,
                      anomalies=anomalies, verifications=verifications, status_history=statuses,
                      human_decisions=decisions, scenario=decision.get("scenario"),
                      retry_of=decision.get("retry_of"))
    trajectory["stats"].update(anomalies=len(anomalies), human_decisions=len(decisions))
    return trajectory, events


def sync_live_trajectory(out, decision):
    trajectory, events = project_live_trajectory(out, decision)
    _replace(out / "annotations.jsonl", "".join(json.dumps(event, ensure_ascii=False) + "\n" for event in events))
    _replace(out / "trajectory.json", json.dumps(trajectory, ensure_ascii=False, indent=2))
    pending_csv = out / "steps.csv.pending"
    write_steps_csv(pending_csv, trajectory["steps"])
    pending_csv.replace(out / "steps.csv")

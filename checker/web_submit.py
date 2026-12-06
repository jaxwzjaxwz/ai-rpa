"""Check existing web evidence without executing UFO or contacting a server."""

import json
from datetime import datetime, timezone
from pathlib import Path


def _jsonl(path):
    if not path.exists():
        return None
    records = []
    for number, line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
        if line.strip():
            value = json.loads(line)
            if not isinstance(value, dict):
                raise ValueError(f"{path.name}:{number}: expected a JSON object")
            records.append((number, value))
    return records


def check(task_id, evidence_root, *, result_query=None):
    """Return {status, evidence, checked_at}; never write to the evidence directory.

    task_id is the manifest run_id. evidence_root is that run's directory.
    Only existing web cases are supported; execution health belongs to the runner.
    """
    evidence = {"task_id": task_id, "submission_events": [], "saved_records": []}

    def result(status, reason):
        evidence["reason"] = reason
        return {"status": status, "evidence": evidence,
                "checked_at": datetime.now(timezone.utc).isoformat()}

    try:
        if not isinstance(task_id, str) or not task_id:
            return result("error", "task_id must be a nonempty string")
        root = Path(evidence_root)
        manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8-sig"))
        if not isinstance(manifest, dict):
            return result("error", "manifest.json must contain an object")
        if manifest.get("run_id") != task_id:
            return result("error", "task_id does not match manifest.run_id")
        if manifest.get("case") not in {"web_success", "web_failure", "web_false_success"}:
            return result("error", "Unsupported case; this adapter checks web submissions only")
        for key in ("name", "message", "route"):
            if not isinstance(manifest.get(key), str) or not manifest[key]:
                return result("error", f"Missing or invalid manifest field: {key}")
        fields = {"name": manifest["name"], "message": manifest["message"]}
        evidence.update(manifest="manifest.json", route=manifest["route"], expected_fields=fields,
                        scenario=manifest.get("scenario"))
        requires_query = manifest.get("scenario") in {"query_unavailable", "records_conflict"}
        if requires_query and result_query is None:
            query_path = root / "result-query.json"
            if query_path.is_file():
                result_query = json.loads(query_path.read_text(encoding="utf-8-sig"))
        query_body = (result_query or {}).get("response")
        query_ok = (isinstance(query_body, dict) and result_query.get("task_id") == task_id
                    and query_body.get("task_id") == task_id and result_query.get("http_status") == 200
                    and type(query_body.get("matching_records")) is int and query_body["matching_records"] >= 0)
        if requires_query and result_query is not None:
            evidence["result_query"] = result_query
        events = _jsonl(root / "server_events.jsonl")
        saved = _jsonl(root / "accepted_submissions.jsonl") if not requires_query or query_ok else None
        evidence["files_present"] = {"server_events.jsonl": events is not None,
                                     "accepted_submissions.jsonl": saved is not None}
        matching = [(line, item) for line, item in (events or [])
                    if item.get("event") == "submission"
                    and item.get("route") == manifest["route"] and item.get("fields") == fields]
        stored = [(line, item) for line, item in (saved or []) if item == fields]
        evidence["submission_events"] = [dict(path="server_events.jsonl", line=line, record=item)
                                          for line, item in matching]
        evidence["saved_records"] = [dict(path="accepted_submissions.jsonl", line=line, record=item)
                                      for line, item in stored]
        browser_path = root / "browser-outcome.json"
        if browser_path.is_file():
            browser = json.loads(browser_path.read_text(encoding="utf-8"))
            if browser.get("task_id") == task_id:
                evidence["browser_outcome"] = browser
        if not matching:
            if (manifest["case"] == "web_false_success" and events is not None
                    and evidence.get("browser_outcome", {}).get("heading") == "Submission successful" and not stored
                    and not any(item.get("event") == "submission" for _, item in events)):
                return result("not_completed", "Browser showed success; no submission reached the backend.")
            return result("inconclusive", "No matching submission event; completion cannot be determined")
        if requires_query:
            if not query_ok:
                return result("inconclusive", "A matching POST exists, but the business result query is unavailable.")
            if query_body["matching_records"] != len(stored):
                return result("inconclusive", "The business result query and its saved records disagree.")
        for _, item in matching:
            status_code = item.get("http_status")
            if type(item.get("accepted")) is not bool or (
                    type(status_code) is not int and
                    not (status_code is None and item.get("detail") == "response_disconnected")):
                return result("error", "Matching event has invalid accepted or http_status fields")
        accepted = [item for _, item in matching if item["accepted"] is True]
        if accepted and stored:
            if any(item.get("persisted") is False or
                   (item["http_status"] != 200 and item.get("persisted") is not True
                    and not (item.get("detail") == "outcome_pending" and item.get("persisted") is None))
                   for item in accepted):
                return result("inconclusive", "Acceptance event contains conflicting persistence or HTTP evidence")
            return result("completed", "Matching backend acceptance and saved record found")
        if accepted or stored:
            if requires_query and not stored and any(item.get("persisted") is True for item in accepted):
                return result("inconclusive",
                              "The submission log reports persistence, but the business query found no matching record.")
            if any(item.get("detail") == "outcome_pending" for item in accepted):
                return result("inconclusive", "A matching POST was received, but its final storage outcome is pending.")
            return result("inconclusive", "Acceptance event and saved record do not corroborate each other")
        if len(matching) == 1 and matching[0][1].get("detail") in {"write_rolled_back", "business_rule_rejected"}:
            return result("not_completed", matching[0][1]["detail"])
        return result("not_completed", "Matching backend submission was not accepted; no matching saved record found")
    except (OSError, ValueError, TypeError) as exc:
        return result("error", f"{type(exc).__name__}: {exc}")

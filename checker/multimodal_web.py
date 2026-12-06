"""Associate evidence at a UFO Submit step and verify its business outcome."""

import argparse
import hashlib
import json
from pathlib import Path

from checker.web_submit import check


VERDICTS = {
    "completed": "success",
    "not_completed": "failure",
    "inconclusive": "insufficient_evidence",
}


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def visible_names(node):
    if isinstance(node, dict):
        if isinstance(node.get("name"), str):
            yield node["name"]
        for value in node.values():
            yield from visible_names(value)
    elif isinstance(node, list):
        for item in node:
            yield from visible_names(item)


def page_claim(text):
    normalized = " ".join(text.casefold().split()).rstrip(".!")
    if normalized in {"submission successful", "your data was saved"}:
        return "success"
    if normalized == "submission failed" or normalized.startswith("503: service unavailable"):
        return "failure"
    return None


def identify_submit(rows):
    matches = []
    for line_number, row in enumerate(rows, 1):
        for index, action in enumerate(row.get("action") or []):
            target = action.get("target") or {}
            function = action.get("function")
            is_activation = function == "click_input" or (
                function == "keyboard_input" and (action.get("arguments") or {}).get("keys") == "{ENTER}"
            )
            if is_activation and (target.get("name") or "").casefold() == "submit":
                matches.append((line_number, index, action))
    return matches[0] if len(matches) == 1 else None


def capture_ref(trace, row):
    if not row:
        return {"source_step": None, "screenshot": None, "uia": None}
    step = row.get("session_step")
    screenshot = row.get("clean_screenshot_path")
    image = trace / screenshot.replace("\\", "/").rsplit("/", 1)[-1] if screenshot else None
    tree = trace / "ui_trees" / f"ui_tree_step{step}.json"
    return {
        "source_step": step,
        "screenshot": image.relative_to(trace.parent).as_posix() if image and image.is_file() else None,
        "uia": tree.relative_to(trace.parent).as_posix() if tree.is_file() else None,
    }


def scoped_page_capture(raw, manifest, source_step):
    """Associate page-only captures when UFO prompts and audited captures are one-to-one."""
    audits = sorted((raw / "scoped_requests").glob("request-*.json"))
    log = raw / "trajectory" / "request.log"
    if not audits or not log.is_file():
        return None
    try:
        rows = [json.loads(line) for line in log.read_text(encoding="utf-8-sig").splitlines() if line.strip()]
        app_steps = [row["step"] for row in rows if "control_info" in row]
        if len(app_steps) != len(audits) or len(set(app_steps)) != len(app_steps):
            return None
        index = app_steps.index(source_step)
        audit = read_json(audits[index])
        name = f"request-{index + 1:02}.png"
        if (audits[index].stem != Path(name).stem or audit.get("screenshot") != name
                or audit.get("image_source") != "isolated_edge_page"
                or audit.get("task_instruction") != manifest.get("request")):
            return None
        image = audits[index].with_suffix(".png")
        if hashlib.sha256(image.read_bytes()).hexdigest() == audit.get("screenshot_sha256"):
            return image.relative_to(raw).as_posix()
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return None


def local_screenshot_reader():
    from rapidocr_onnxruntime import RapidOCR

    engine = RapidOCR(intra_op_num_threads=2, inter_op_num_threads=1)

    def read_image(path):
        lines, _ = engine(str(path))
        return [text for _, text, _ in (lines or [])]

    return read_image


def verify(raw_dir, *, read_image=None, include_business=True):
    """Use one unambiguous Submit action to link GUI and backend evidence."""
    raw = Path(raw_dir).resolve()
    trace = raw / "trajectory"
    manifest = read_json(raw / "manifest.json")
    task_id = manifest["run_id"]
    response = trace / "response.log"
    rows = [json.loads(line) if line.strip() else {}
            for line in response.read_text(encoding="utf-8-sig").splitlines()] if response.is_file() else []
    submit = identify_submit(rows)
    result = {"task_id": task_id, "evidence_root": str(raw), "step": None,
              "interface_evidence": [], "interface_conflict": False,
              "business_evidence": None, "verdict": "insufficient_evidence"}
    if submit is None:
        result["reason"] = "The trajectory does not identify exactly one Submit action."
        return result

    line_number, index, action = submit
    row = rows[line_number - 1]
    after = next((item for item in rows[line_number:]
                  if item.get("clean_screenshot_path")
                  and item.get("application_process_name") == row.get("application_process_name")), None)
    before_ref, after_ref = capture_ref(trace, row), capture_ref(trace, after)
    for ref in (before_ref, after_ref):
        page_capture = scoped_page_capture(raw, manifest, ref["source_step"])
        if page_capture:
            ref["window_screenshot"] = ref["screenshot"]
            ref["screenshot"] = page_capture
    receipts = row.get("action_success") or []
    receipt = receipts[index].get("result") if len(receipts) == len(row["action"]) else None
    result["step"] = {
        "step_id": f"{task_id}:submit",
        "action_id": f"{task_id}:response:{line_number}:action:{index + 1}",
        "action": action,
        "receipt": receipt,
        "source": {"path": "trajectory/response.log", "line": line_number},
        "before": before_ref,
        "after": after_ref,
    }

    observations = {}
    for modality in ("uia", "screenshot"):
        ref = after_ref[modality]
        if not ref or (modality == "screenshot" and read_image is None):
            continue
        try:
            texts = visible_names(read_json(raw / ref)) if modality == "uia" else read_image(raw / ref)
            texts = sorted({text for text in texts if page_claim(text)})
            for text in texts:
                claim = page_claim(text)
                observations.setdefault(claim, []).append({"modality": modality, "path": ref, "text": text})
        except (OSError, ValueError) as exc:
            result.setdefault("observation_errors", []).append({"modality": modality, "error": type(exc).__name__})

    for claim, sources in sorted(observations.items()):
        result["interface_evidence"].append({
            "event_id": f"{result['step']['step_id']}:page_claim:{claim}",
            "claim": claim,
            "observations": sources,
        })
    result["interface_conflict"] = len(observations) > 1
    if not include_business:
        result["reason"] = "Independent persistence evidence was unavailable to the verifier."
        return result

    return apply_business_evidence(result, check(task_id, raw))


def apply_business_evidence(result, business):
    """Update a linked step with a fresh lookup of the same submission."""
    result["business_evidence"] = business
    if (business["status"] == "not_completed"
            and business["evidence"].get("browser_outcome", {}).get("heading") == "Submission successful"
            and not business["evidence"]["submission_events"]):
        result.update(verdict="failure", interface_conflict=True, reason=business["evidence"]["reason"])
        return result
    if result["step"] is None:
        if len(business["evidence"]["submission_events"]) == 1 and (
                business["status"] == "not_completed" or
                business["evidence"].get("scenario") in {"response_lost", "browser_closed", "page_failed", "pending",
                                                         "query_unavailable", "records_conflict"}):
            result["verdict"] = VERDICTS.get(business["status"], "insufficient_evidence")
            result["reason"] = business["evidence"]["reason"]
        return result

    claims = {group["claim"] for group in result["interface_evidence"]}
    result["verdict"] = "insufficient_evidence"
    result["interface_conflict"] = len(claims) > 1
    if len(business["evidence"]["submission_events"]) != 1:
        result["reason"] = "There is no unique backend submission to associate with this action."
        return result

    verdict = VERDICTS.get(business["status"], "insufficient_evidence")
    result["verdict"] = verdict
    if verdict in {"success", "failure"} and any(claim != verdict for claim in claims):
        result["interface_conflict"] = True
    result["reason"] = business["evidence"]["reason"]
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("raw_dir", type=Path, help="Archived UFO run directory containing manifest.json")
    parser.add_argument("--local-ocr", action="store_true", help="Extract screenshot text locally with RapidOCR")
    parser.add_argument("--without-business-evidence", action="store_true")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    result = verify(
        args.raw_dir,
        read_image=local_screenshot_reader() if args.local_ocr else None,
        include_business=not args.without_business_evidence,
    )
    result["visual_extractor"] = "rapidocr-onnxruntime" if args.local_ocr else None
    report = json.dumps(result, ensure_ascii=False, indent=2) + "\n"
    if args.out:
        with args.out.open("x", encoding="utf-8") as output:
            output.write(report)
    else:
        print(report, end="")


if __name__ == "__main__":
    main()

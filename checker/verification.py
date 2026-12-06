"""Run the rule-based checker and VLM evaluation for one web submission."""

from .vlm_web import evaluate
from .web_submit import check


def verify_web(task_id, evidence_root, *, task, screenshots, actions):
    """Return both judgments for the same run and provide only GUI evidence to the VLM."""
    checker_result = check(task_id, evidence_root)
    vlm_result = evaluate(task, screenshots, actions)
    return {
        "task_id": task_id,
        "checker_result": checker_result,
        "vlm_result": vlm_result,
    }

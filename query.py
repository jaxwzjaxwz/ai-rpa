"""Query a trajectory by task id.

Examples:
    python query.py --task-id 20261201_150000_000001_web_anomaly_demo
    python query.py --task-id web_anomaly --json
    python query.py --task-id web_anomaly --step 3
"""
import argparse
import json
import sys
from pathlib import Path

from trajectory.live_annotations import project_live_trajectory


ROOT = Path(__file__).resolve().parent
RUN_ROOTS = (ROOT / "runs" / "desktop-demo", ROOT / "runs", ROOT / "examples")


def archives(runs_dir):
    for p in sorted(Path(runs_dir).glob("*/trajectory.json")):
        try:
            t = json.loads(p.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue
        if isinstance(t, dict) and isinstance(t.get("task_id"), str):
            yield p, t


def project_archive(path, trajectory):
    decision = path.parent / "decision.json"
    if trajectory.get("schema_version") == "1.0" and decision.is_file():
        try:
            trajectory, _ = project_live_trajectory(
                path.parent, json.loads(decision.read_text(encoding="utf-8-sig")))
        except (OSError, ValueError, KeyError):
            pass
    return path, trajectory


def find(runs_dir, task_id):
    return [project_archive(path, trajectory) for path, trajectory in archives(runs_dir)
            if task_id.strip() and task_id in trajectory["task_id"]]


def search(task_id, roots=RUN_ROOTS):
    hits = [hit for root in roots for hit in find(root, task_id)]
    exact = [hit for hit in hits if hit[1]["task_id"] == task_id]
    return exact or hits


def related_attempts(selected_path, selected, roots=RUN_ROOTS):
    """Find verified retry links in both directions without changing the run archives."""
    by_id = {selected["task_id"]: (selected_path, selected, selected.get("retry_of"))}
    for root in roots:
        for path, trajectory in archives(root):
            task_id = trajectory["task_id"]
            if task_id in by_id:
                continue
            parent = trajectory.get("retry_of")
            if parent is None and trajectory.get("schema_version") == "1.0":
                try:
                    decision = json.loads((path.parent / "decision.json").read_text(encoding="utf-8-sig"))
                    if decision.get("task_id") == task_id:
                        parent = decision.get("retry_of")
                except (OSError, ValueError):
                    pass
            by_id[task_id] = path, trajectory, parent

    pending = [selected["task_id"]]
    visited = set()
    related = []
    while pending:
        task_id = pending.pop()
        if task_id in visited or task_id not in by_id:
            continue
        visited.add(task_id)
        path, trajectory, parent = by_id[task_id]
        related.append(project_archive(path, trajectory))
        if parent:
            pending.append(parent)
        pending.extend(key for key, record in by_id.items() if record[2] == task_id)
    return related


def checked_label(passed):
    return {True: "通过", False: "未通过", None: "无法判定"}[passed]


def print_step(t, n):
    step = next((s for s in t.get("steps", []) if s.get("step_id") == n), None)
    if not step:
        print(f"没有第 {n} 步", file=sys.stderr)
        return 1
    print(f"步骤 {n}")
    print(f"  动作: {', '.join(x for x in step['action']['functions'] if x) or '-'}")
    print(f"  调用: {', '.join(step['action'].get('calls') or [])}")
    print(f"  动作结果: {step.get('action_status')}")
    print(f"  前截图: {step.get('pre_img')}")
    print(f"  后截图: {step.get('post_img')}")
    if step.get("verification"):
        v = step["verification"]
        print(f"  验证: {checked_label(v.get('passed'))}（{v.get('detail')}）")
    if step.get("anomaly_ids"):
        for a in t.get("anomalies", []):
            if a["id"] in step["anomaly_ids"]:
                print(f"  异常: {a['id']} {a['type']} [{a['severity']}] {a.get('detail')}")
    return 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--task-id", required=True)
    ap.add_argument("--runs", type=Path)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--step", type=int)
    args = ap.parse_args()

    hits = search(args.task_id.strip(), (args.runs,) if args.runs else RUN_ROOTS)
    if not hits:
        print(f"未找到匹配的任务编号：{args.task_id}", file=sys.stderr)
        return 1

    if (args.json or args.step is not None) and len(hits) > 1:
        print("匹配到多条轨迹，请提供完整的任务编号。", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(hits[0][1], ensure_ascii=False, indent=2))
        return 0

    print(f"匹配到 {len(hits)} 条轨迹：")
    for p, t in hits:
        print(f"- {t.get('task_id')}  状态={t.get('status')}  步数={t.get('stats', {}).get('steps')}  "
              f"异常={len(t.get('anomalies', []))}  人工决定={len(t.get('human_decisions', []))}  {p}")

    if args.step is not None:
        return print_step(hits[0][1], args.step)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Build a static HTML viewer from a unified trajectory.json (v1.1)."""
import argparse
import html
import json
import os
from datetime import datetime, timezone
from pathlib import Path


STATUS_LABELS = {"running": "运行中", "paused": "已暂停", "resumed": "已恢复",
                 "success": "已完成", "failed": "已停止", "aborted": "已终止",
                 "uncertain": "等待人工", "created": "已创建", "unknown": "未知"}
ACTION_LABELS = {"manual_fix": "人工补填或修正后重新执行", "continue-check": "继续核验原提交",
                 "confirm": "人工确认", "terminate": "停止任务", "abort": "停止任务",
                 "retry": "重试", "resume": "继续执行"}


def timestamp(value):
    try:
        date = datetime.fromisoformat(value or "")
        return date.replace(tzinfo=timezone.utc).timestamp() if date.tzinfo is None else date.timestamp()
    except ValueError:
        return float("inf")


def timeline(t):
    ev = []
    for s in t.get("status_history", []):
        before = STATUS_LABELS.get(s.get("from"), s.get("from") or "开始")
        after = STATUS_LABELS.get(s.get("to"), s.get("to") or "未知")
        ev.append((s.get("at") or "", "状态", f"{before} → {after}（{s.get('reason') or ''}）"))
    for a in t.get("anomalies", []):
        ev.append((a.get("at") or "", "异常", f"{a.get('id')} {a.get('type')}（第 {a.get('step_id')} 步）：{a.get('detail') or ''}"))
        if a.get("resolved"):
            ev.append((a.get("resolved_at") or "", "异常解决", f"{a.get('id')} 已解决：{a.get('resolution')}"))
    for v in t.get("verifications", []):
        label = {True: "通过", False: "未通过", None: "无法判定"}[v.get("passed")]
        step = f"第 {v['step_id']} 步" if v.get("step_id") else "任务级"
        query = v.get("result_query") or {}
        http = f" · 业务查询 HTTP {query['http_status']}" if query.get("http_status") else ""
        ev.append((v.get("at") or "", "验证", f"{step} {label}：{v.get('detail') or ''}{http}"))
    for d in t.get("human_decisions", []):
        before = d.get("post_counts_before")
        after = d.get("post_counts_after")
        counts = f" · POST {before['submissions']} → {after['submissions']}" if before and after else ""
        action = d.get("command") or d.get("action")
        label = ACTION_LABELS.get(action, action)
        ev.append((d.get("at") or "", "人工操作", f"{label}：{d.get('reason') or ''}{counts}"))
    ev.sort(key=lambda event: timestamp(event[0]))
    return ev


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--trajectory", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    write_viewer(Path(args.trajectory), Path(args.out))
    print("wrote", args.out)


def write_viewer(trajectory_path, output, *, trajectory=None, attempts=None):
    trajectory_path, output = Path(trajectory_path), Path(output)
    t = trajectory if trajectory is not None else json.loads(trajectory_path.read_text(encoding="utf-8-sig"))
    attempts = sorted(attempts or [(trajectory_path, t)], key=lambda item: timestamp(item[1].get("created_at")))

    def preview(archive, relative_path):
        if not relative_path:
            return "无截图"
        target = (archive / relative_path).resolve()
        if not target.is_relative_to(archive) or not target.is_file():
            return "无截图"
        url = html.escape(os.path.relpath(target, output.parent).replace("\\", "/"), quote=True)
        return f"<a href='{url}'><img src='{url}' alt='点击查看原图'></a>"

    parts = [f"""<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<title>{html.escape(t['task_id'])}</title><style>
body{{font-family:"Microsoft YaHei UI",sans-serif;margin:24px;background:#f6f8fb;color:#1b1f24}}
h1{{font-size:20px}} h2{{font-size:16px;margin-top:28px;border-left:4px solid #0b5cad;padding-left:10px}}
.meta{{color:#5b6572;font-size:13px;margin:6px 0 18px}}
table{{border-collapse:collapse;width:100%;background:#fff;font-size:13px}}
th,td{{border:1px solid #e3e7ed;padding:6px 8px;vertical-align:top}}
th{{background:#f3f6fa}} img{{width:420px;border:1px solid #dfe4ea;border-radius:4px}}
.ok{{color:#157347;font-weight:600}} .bad{{color:#b42318;font-weight:600}}
.tag{{display:inline-block;padding:1px 6px;border-radius:3px;background:#eef2f7;font-size:12px}}
</style></head><body>"""]
    cls = "ok" if t["status"] == "success" else "bad"
    status = STATUS_LABELS.get(t["status"], t["status"])
    parts.append(f"<h1>{html.escape(t['task_id'])} <span class='{cls}'>{html.escape(status)}</span></h1>")
    steps = sum(len(attempt["steps"]) for _, attempt in attempts)
    anomalies = sum(len(attempt.get("anomalies", [])) for _, attempt in attempts)
    decisions = sum(len(attempt.get("human_decisions", [])) for _, attempt in attempts)
    parts.append(f"<div class='meta'>执行记录 {len(attempts)}　操作步骤 {steps}　"
                 f"异常 {anomalies}　人工决定 {decisions}</div>")
    if t.get("retry_of"):
        parts.append(f"<p>原任务编号 {html.escape(t['retry_of'])}</p>")

    parts.append("<h2>事件时间线</h2><table><tr><th>时间</th><th>任务编号</th><th>类型</th><th>内容</th></tr>")
    events = [(at, attempt["task_id"], kind, detail) for _, attempt in attempts
              for at, kind, detail in timeline(attempt)]
    for at, task_id, kind, text in sorted(events, key=lambda event: timestamp(event[0])):
        parts.append(f"<tr><td>{html.escape(at or '时间未记录')}</td><td>{html.escape(task_id)}</td>"
                     f"<td>{html.escape(kind)}</td><td>{html.escape(text)}</td></tr>")
    parts.append("</table>")

    for path, attempt in attempts:
        task_id = html.escape(attempt["task_id"])
        label = "补填或修正后的执行" if attempt.get("retry_of") else "原始执行"
        parts.append(f"<h2>{label} · {task_id}</h2>")
        append_steps(parts, attempt, path.parent.resolve(), preview)
    parts.append("</body></html>")
    output.write_text("".join(parts), encoding="utf-8")


def append_steps(parts, attempt, archive, preview):
    parts.append("<table><tr><th>#</th><th>动作</th><th>验证</th><th>前</th><th>后</th><th>结果</th></tr>")
    for s in attempt["steps"]:
        v = s.get("verification")
        vtxt = "-" if not v else ("通过" if v.get("passed") is True else ("<span class='bad'>未通过</span>" if v.get("passed") is False else "无法判定"))
        fn = ", ".join(x for x in s["action"]["functions"] if x) or "-"
        if s.get("anomaly_ids"):
            fn += " · " + " ".join(f"异常 {x}" for x in s["anomaly_ids"])
        calls = "\n".join(str(call) for call in s["action"].get("calls", []))
        if calls:
            fn += "\n" + calls
        parts.append(
            f"<tr><td>{s['step_id']}</td><td style='white-space:pre-line'>{html.escape(fn)}</td><td>{vtxt}</td>"
            f"<td>{preview(archive, s.get('pre_img'))}</td><td>{preview(archive, s.get('post_img'))}</td>"
            f"<td>{html.escape(str(s.get('action_status')))}<br>{html.escape(str(s.get('result_text') or '')[:300])}</td></tr>")
    parts.append("</table>")


if __name__ == "__main__":
    main()

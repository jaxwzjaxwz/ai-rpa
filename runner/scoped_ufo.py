"""UFO child entry point for the isolated loopback form."""

import asyncio
import base64
import hashlib
import http.client
import json
import os
import socket
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit


HOST = "dashscope.aliyuncs.com"
API_PATH = "/compatible-mode/v1/chat/completions"
MODEL = "qwen3-vl-plus"
APP_INSTRUCTIONS = (
    'Locate the requested control in the screenshot. Return JSON with "control_id" '
    'set to one ID from the supplied UI Automation candidates, or null if ambiguous. '
    'Do not infer or generate field values.'
)
CONTROLS = {"enter_name": ("Name", "Edit"), "enter_message": ("Message", "Edit"),
            "submit": ("Submit", "Button")}


def snapshot(scope, endpoint, *, close_page=False):
    from websockets.sync.client import connect

    parsed = urlsplit(endpoint)
    if parsed.scheme != "ws" or parsed.hostname != "127.0.0.1" or not parsed.port:
        raise RuntimeError("Invalid isolated Edge endpoint")
    with socket.create_connection(("127.0.0.1", parsed.port), timeout=8) as local, connect(
        endpoint, sock=local, max_size=16 * 1024 * 1024
    ) as ws:
        def call(request_id, method, **params):
            ws.send(json.dumps({"id": request_id, "method": method, "params": params}))
            while (response := json.loads(ws.recv(timeout=8))).get("id") != request_id:
                pass
            if "error" in response:
                raise RuntimeError(f"DevTools failed during {method}")
            return response["result"]

        def state(request_id):
            result = call(request_id, "Runtime.evaluate", returnByValue=True, expression=(
                "({url: location.href, title: document.title,"
                " heading: document.querySelector('h1')?.textContent,"
                " name: document.querySelector('#name')?.value,"
                " message: document.querySelector('#message')?.value,"
                " missing: Object.fromEntries([...document.querySelectorAll('[data-rejected=true]')]"
                ".filter(e => e.validity.valueMissing).map(e => [e.id, e.validationMessage])),"
                " controls: Object.fromEntries(Object.entries({enter_name:'#name',enter_message:'#message',submit:'button[type=submit]'})"
                ".map(([key,selector]) => { const e=document.querySelector(selector);"
                "return [key,e && !e.disabled && !e.readOnly && !!e.getClientRects().length"
                " ? (e.getAttribute('aria-label') || e.labels?.[0]?.textContent || e.textContent).trim() : null]; }))})"
            ))["result"].get("value")
            if not result or result.get("url") != scope["url"] or result.get("title") != scope["title"]:
                raise RuntimeError("The active page is outside the authorized fixture")
            return result

        before = state(1)
        image = call(2, "Page.captureScreenshot", format="png", fromSurface=True)["data"]
        if before != state(3):
            raise RuntimeError("The fixture changed during capture")
        if close_page:
            target_id = parsed.path.removeprefix("/devtools/page/")
            if not target_id.isalnum():
                raise RuntimeError("Invalid browser target ID")
            connection = http.client.HTTPConnection("127.0.0.1", parsed.port, timeout=3)
            try:
                connection.request("GET", "/json/close/" + target_id)
                response = connection.getresponse()
                if response.status != 200:
                    raise RuntimeError("Edge did not acknowledge the page-close request")
            finally:
                connection.close()
        return before, image


def locate_control(out, scope, image, action, candidates, trusted_name):
    png = base64.b64decode(image, validate=True)
    if not png.startswith(b"\x89PNG\r\n\x1a\n"):
        raise RuntimeError("Invalid screenshot")
    index = len(list(out.glob("request-*.json"))) + 1
    screenshot = f"request-{index:02}.png"
    (out / screenshot).write_bytes(png)
    messages = [
        {"role": "system", "content": APP_INSTRUCTIONS},
        {"role": "user", "content": [
            {"type": "text", "text": json.dumps({"target": CONTROLS[action][0], "candidates": candidates})},
            {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{image}"}},
        ]},
    ]
    audit_path = out / f"request-{index:02}.json"
    audit = {
        "transport": "cloud", "system_instruction": APP_INSTRUCTIONS, "task_instruction": scope["request"],
        "image_source": "isolated_edge_page", "screenshot": screenshot,
        "screenshot_sha256": hashlib.sha256(png).hexdigest(),
        "target": f"https://{HOST}{API_PATH}",
    }
    audit_path.write_text(json.dumps(audit, indent=2), encoding="utf-8")
    payload = json.dumps({"model": MODEL, "messages": messages, "enable_thinking": False,
                          "response_format": {"type": "json_object"}, "temperature": 0})
    connection = http.client.HTTPSConnection(HOST, timeout=45)
    started = time.monotonic()
    try:
        connection.request("POST", API_PATH, payload, {
            "Authorization": "Bearer " + os.environ["UFO_SCOPED_API_KEY"],
            "Content-Type": "application/json",
        })
        response = connection.getresponse()
        if response.status != 200:
            raise RuntimeError(f"Scoped endpoint returned HTTP {response.status}")
        body = json.load(response)
    finally:
        connection.close()
        audit["model_elapsed_seconds"] = round(time.monotonic() - started, 3)
        audit_path.write_text(json.dumps(audit, indent=2), encoding="utf-8")
    answer = json.loads(body["choices"][0]["message"]["content"])
    chosen = answer.get("control_id") if isinstance(answer, dict) else None
    verified = [row for row in candidates if row["name"] == trusted_name]
    if trusted_name and type(chosen) in {str, int} and len(verified) == 1 and str(chosen) == verified[0]["id"]:
        return verified[0]
    return None


def main():
    from ufo import ufo
    from ufo.agents.agent.app_agent import AppAgent
    from ufo.agents.agent.host_agent import HostAgent
    from ufo.llm import AgentType, llm_call

    scope_path = Path(os.environ["UFO_SCOPED_MANIFEST"])
    scope = json.loads(scope_path.read_text(encoding="utf-8"))
    mode = os.environ["UFO_SCOPED_MODE"]
    if mode not in {"offline", "cloud", "hybrid"}:
        raise RuntimeError("Unknown scoped transport")
    out = scope_path.parent / "scoped_requests"
    out.mkdir(exist_ok=False)
    endpoint = (scope_path.parent / "edge-endpoint.txt").read_text(encoding="ascii")
    assigned = False
    submitted = False
    windows = []
    controls = []

    def host_context(self, **kwargs):
        windows[:] = [row for row in kwargs["os_info"] if row.get("kind") == "window"
                      and scope["title"] in row.get("name", "")]
        return []

    def app_context(self, **kwargs):
        controls[:] = [{"id": str(row["id"]), "name": row.get("name"), "type": row.get("type"),
                        "rect": row.get("rect")} for row in kwargs["control_info"] if row.get("id") is not None]
        return []

    def complete(_messages, agent=AgentType.APP, **_options):
        nonlocal assigned, submitted
        if agent == AgentType.HOST:
            reply = {"observation": "Isolated browser fixture", "thought": "Use the scoped test window",
                     "status": "FINISH", "message": [], "questions": [], "plan": []}
            if not assigned:
                if len(windows) != 1:
                    raise RuntimeError("The scoped Edge test window is not unique")
                target = windows[0]
                reply.update(status="ASSIGN", current_subtask=scope["request"],
                             function="select_application_window",
                             arguments={"id": target["id"], "name": target["name"]})
                assigned = True
            return json.dumps(reply), 0.0
        if agent != AgentType.APP:
            raise RuntimeError("Only the scoped Host and App agents are enabled")
        reply = {"observation": "Isolated test page", "plan": []}
        close_page = submitted and scope.get("scenario") == "browser_closed"
        try:
            state, image = snapshot(scope, endpoint, close_page=close_page)
        except Exception as exc:
            if not submitted:
                raise
            print(f"Browser response unavailable after Submit: {type(exc).__name__}", flush=True)
            reply.update(result="Browser response unavailable; verify the original POST.", status="FINISH", action=[])
            return json.dumps(reply), 0.0
        missing = scope.get("missing_field")
        validation = state.get("missing", {}).get(missing)
        if submitted:
            capture = out.parent / "browser-outcome.png"
            capture.write_bytes(base64.b64decode(image, validate=True))
            (out.parent / "browser-outcome.json").write_text(json.dumps({
                "task_id": scope["run_id"], "heading": state.get("heading"),
                "missing_field": missing if validation else None,
                "validation_message": validation,
                "page_close_acknowledged": close_page,
                "screenshot": capture.name,
            }, ensure_ascii=False, indent=2), encoding="utf-8")
            reply.update(result="Submit attempted; verify using independent evidence.", status="FINISH", action=[])
            return json.dumps(reply), 0.0
        action = next((f"enter_{field}" for field in ("name", "message")
                       if field != missing and state.get(field) != scope[field]), "submit")
        name, target_type = CONTROLS[action]
        trusted_name = state["controls"][action]
        candidates = [row for row in controls if row["type"] == target_type]
        exact = [row for row in candidates if row["name"] == name]
        target = exact[0] if len(exact) == 1 and trusted_name == name else None
        if target is None and os.environ.get("UFO_SCOPED_API_KEY"):
            try:
                target = locate_control(out, scope, image, action, candidates, trusted_name)
                if target and snapshot(scope, endpoint)[0] != state:
                    target = None
            except (OSError, ValueError, KeyError, IndexError, TypeError,
                    RuntimeError, http.client.HTTPException):
                target = None
        if target is None:
            (out.parent / "control-blocked.json").write_text(json.dumps({
                "task_id": scope["run_id"], "control": name, "candidate_count": len(exact)
            }), encoding="utf-8")
            reply.update(result=f"Cannot uniquely identify an operable {name}.", status="FINISH", action=[])
            return json.dumps(reply), 0.0
        arguments = {"id": target["id"], "name": target["name"]}
        if action == "submit":
            if any(state.get(field) != ("" if field == missing else scope[field]) for field in ("name", "message")):
                raise RuntimeError("Form fields do not match the authorized test state")
            arguments.update(keys="{ENTER}", control_focus=True)
            submitted = True
        else:
            arguments.update(text=scope[action.removeprefix("enter_")], clear_current_text=True)
        reply.update(thought=action, action=[{
            "function": "keyboard_input" if action == "submit" else "set_edit_text",
            "status": "CONTINUE", "arguments": arguments,
            "target": {"kind": "control", "name": target["name"], "type": target_type, "id": target["id"]},
        }])
        return json.dumps(reply), 0.0

    HostAgent.message_constructor = host_context
    AppAgent.message_constructor = app_context
    llm_call.get_completion = complete
    asyncio.run(ufo.main())


if __name__ == "__main__":
    main()

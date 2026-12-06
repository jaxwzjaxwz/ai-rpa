"""Run loopback browser fixtures in Microsoft Edge through DevTools."""

import base64
import json
import socket
import subprocess
import time
from contextlib import contextmanager, suppress
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, build_opener


def wait_for(probe, process, timeout=20, *, stop_file=None):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if stop_file and stop_file.exists():
            raise InterruptedError("Edge startup cancelled")
        if process.poll() is not None:
            raise RuntimeError(f"Edge exited with code {process.returncode}")
        value = probe()
        if value:
            return value
        time.sleep(0.2)
    raise TimeoutError("Timed out waiting for the Edge fixture")


def demo_window_args(profile, url):
    preferences_dir = profile / "Default"
    preferences_dir.mkdir()
    (preferences_dir / "Preferences").write_text(json.dumps({
        "signin": {"allowed": False},
        "translate": {"enabled": False},
        "intl": {"accept_languages": "en-US,en,zh-CN,zh"},
    }), encoding="utf-8")
    return ["--inprivate", "--disable-sync", "--new-window", "--start-maximized", url]


@contextmanager
def edge_page(attempt, url, endpoint_file=None, *, stop_file=None):
    from websockets.exceptions import ConnectionClosed
    from websockets.sync.client import connect

    edge = Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")
    if not edge.is_file():
        raise FileNotFoundError(edge)
    opener = build_opener(ProxyHandler({}))
    trace = attempt / "browser_steps.jsonl"
    with TemporaryDirectory(prefix="edge-profile-", dir=attempt, ignore_cleanup_errors=True) as profile:
        profile = Path(profile)
        window_args = demo_window_args(profile, url) if endpoint_file else [f"--app={url}"]
        process = subprocess.Popen([
            str(edge), f"--user-data-dir={profile}", "--remote-debugging-port=0",
            "--remote-debugging-address=127.0.0.1", "--no-first-run", "--no-default-browser-check",
            "--disable-background-networking", "--disable-extensions",
            "--disable-features=Translate,AutofillServerCommunication", *window_args,
        ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            port_file = profile / "DevToolsActivePort"

            def debug_port():
                if port_file.is_file():
                    lines = port_file.read_text(encoding="ascii").splitlines()
                    if lines and lines[0].isdigit():
                        return int(lines[0])

            debugging_port = wait_for(debug_port, process, stop_file=stop_file)

            def target():
                with opener.open(f"http://127.0.0.1:{debugging_port}/json/list", timeout=3) as response:
                    pages = json.load(response)
                return next((page["webSocketDebuggerUrl"] for page in pages
                             if page["type"] == "page" and page["url"] == url), None)

            debugger_url = wait_for(target, process, stop_file=stop_file)
            endpoint = urlsplit(debugger_url)
            if (endpoint.scheme, endpoint.hostname, endpoint.port) != ("ws", "127.0.0.1", debugging_port):
                raise RuntimeError("Edge returned a DevTools endpoint outside the expected loopback port")
            if endpoint_file is not None:
                endpoint_file.write_text(debugger_url, encoding="ascii")
            with socket.create_connection(("127.0.0.1", debugging_port), timeout=10) as local_socket, connect(
                debugger_url, sock=local_socket, max_size=16 * 1024 * 1024
            ) as websocket:
                message_id = 0

                def command(method, **params):
                    nonlocal message_id
                    message_id += 1
                    websocket.send(json.dumps({"id": message_id, "method": method, "params": params}))
                    while (message := json.loads(websocket.recv(timeout=10))).get("id") != message_id:
                        pass
                    if "error" in message:
                        raise RuntimeError(f"{method}: {message['error']}")
                    return message["result"]

                def evaluate(expression):
                    result = command("Runtime.evaluate", expression=expression, returnByValue=True)
                    if "exceptionDetails" in result:
                        raise RuntimeError("An Edge form operation raised an exception")
                    return result["result"].get("value")

                def capture(step):
                    screenshot = f"{step}.png"
                    image = command("Page.captureScreenshot", format="png", fromSurface=True)
                    (attempt / screenshot).write_bytes(base64.b64decode(image["data"]))
                    with trace.open("a", encoding="utf-8") as log:
                        log.write(json.dumps({"step": step, "url": url, "screenshot": screenshot}) + "\n")

                try:
                    yield command, evaluate, capture, process
                finally:
                    if not (stop_file and stop_file.exists()):
                        with suppress(ConnectionClosed, OSError, RuntimeError, TimeoutError, subprocess.TimeoutExpired):
                            command("Browser.close")
                            process.wait(timeout=3)
        finally:
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=10)


def upload(attempt, port):
    with edge_page(attempt, f"http://127.0.0.1:{port}/upload") as (command, evaluate, capture, process):
        wait_for(lambda: evaluate("document.querySelector('#pdf') !== null"), process)
        capture("01-open-form")
        root = command("DOM.getDocument")["root"]["nodeId"]
        control = command("DOM.querySelector", nodeId=root, selector="#pdf")["nodeId"]
        command("DOM.setFileInputFiles", nodeId=control, files=[str(attempt / "export.pdf")])
        if evaluate("document.querySelector('#pdf').files.length") != 1:
            raise RuntimeError("Edge did not select the verified PDF")
        capture("02-select-pdf")
        evaluate("document.querySelector('#submit').click()")
        status = wait_for(lambda: evaluate("Number(document.querySelector('#result').dataset.status)"), process)
        capture("03-submit-result")
        if status != 201:
            raise RuntimeError(f"Edge upload returned HTTP {status}")
        return status

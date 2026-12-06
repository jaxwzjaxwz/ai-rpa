"""Loopback-only form fixture. HTTP tests are infrastructure checks, not UFO runs."""
import argparse
import html
import json
import socket
import threading
from datetime import datetime, timezone
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit


def query_result(port, task_id):
    """Perform the fixture's read-only lookup and retain what the endpoint returned."""
    connection = HTTPConnection("127.0.0.1", port, timeout=3)
    request = "/result?" + urlencode({"task_id": task_id})
    try:
        connection.request("GET", request)
        response = connection.getresponse()
        return {"method": "GET", "request": request, "task_id": task_id,
                "http_status": response.status, "response": json.load(response)}
    except (OSError, ValueError) as exc:
        return {"method": "GET", "request": request, "task_id": task_id,
                "http_status": None, "response": {"error": type(exc).__name__}}
    finally:
        connection.close()

def make_server(run_dir, port=8765, title="UFO Baseline Form", *,
                single_submission=False, frontend_only=False, validation_feedback=False, scenario=None,
                result_task=None, query_only=False):
    run_dir = Path(run_dir)
    run_dir.mkdir(parents=True, exist_ok=True)
    lock = threading.Lock()
    submission_lock = threading.Lock()
    submitted = False
    def event(record):
        record["timestamp"] = datetime.now(timezone.utc).isoformat()
        with lock, (run_dir / "server_events.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def page(self, status, text):
            body = ("<!doctype html><html lang='en' translate='no'><meta charset='utf-8'>"
                "<meta name='google' content='notranslate'>"
                f"<title>{html.escape(title)}</title><style>body{{font:22px Arial;max-width:760px;"
                "margin:60px auto;background:#f4f6fa;color:#18223b}main{background:white;padding:32px}"
                "label{display:block;margin:20px 0 8px}input,textarea,button{font:22px Arial;padding:12px}"
                "input,textarea{width:90%}button{margin-top:24px}</style><main>" + text + "</main></html>").encode()
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Security-Policy",
                             "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; script-src 'self'")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            parsed = urlsplit(self.path)
            route = parsed.path
            if route == "/result" and result_task is not None:
                task_id = parse_qs(parsed.query).get("task_id", [""])[0]
                if task_id != result_task["run_id"]:
                    status, result = 404, {"error": "unknown_task"}
                elif scenario == "query_unavailable" and not query_only:
                    status, result = 503, {"error": "result_service_unavailable"}
                else:
                    path = run_dir / "accepted_submissions.jsonl"
                    fields = {field: result_task[field] for field in ("name", "message")}
                    with lock:
                        rows = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
                    count = sum(json.loads(row) == fields for row in rows if row.strip())
                    status, result = 200, {"matching_records": count}
                body = json.dumps({"task_id": task_id, **result}).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if query_only:
                self.page(404, "<h1>Not found</h1>")
                return
            if (frontend_only or validation_feedback) and route == "/form-demo.js":
                if frontend_only:
                    script = (b"document.querySelector('form').addEventListener('submit', e => {"
                              b"e.preventDefault(); document.querySelector('main').innerHTML = "
                              b"'<h1>Submission successful</h1><p>Your data was saved.</p>'; });")
                else:
                    script = (b"for (const field of document.querySelectorAll('[required]')) {"
                              b"field.addEventListener('invalid', () => {"
                              b"field.dataset.rejected = 'true';"
                              b"document.querySelector('#validation').textContent = "
                              b"field.labels[0].textContent + ' is required.';"
                              b"}); }")
                self.send_response(200)
                self.send_header("Content-Type", "application/javascript")
                self.send_header("Content-Length", str(len(script)))
                self.end_headers()
                self.wfile.write(script)
                return
            if route not in ("/success", "/failure", "/submit"):
                self.page(404, "<h1>Not found</h1>")
                return
            event({"event": "page_view", "route": route})
            self.page(200, f"<h1>UFO Baseline Form</h1><p>Local test submission</p>"
                f"<form method='post' action='{route}' autocomplete='off'>"
                "<label for='name'>Name</label><input id='name' name='name' required autocomplete='off'>"
                "<label for='message'>Message</label><textarea id='message' name='message' required autocomplete='off'></textarea>"
                "<p id='validation' role='alert'></p><button type='submit'>Submit</button></form>" +
                ("<script src='/form-demo.js' defer></script>" if frontend_only or validation_feedback else ""))

        def do_POST(self):
            nonlocal submitted
            if query_only:
                self.page(405, "<h1>Read-only result service</h1>")
                return
            route = urlsplit(self.path).path
            size = int(self.headers.get("Content-Length", 0))
            if route not in ("/success", "/failure", "/submit") or size > 16384:
                self.page(400, "<h1>Invalid request</h1>")
                return
            fields = {k: v[0] for k, v in parse_qs(self.rfile.read(size).decode()).items()}
            valid = bool(fields.get("name") and fields.get("message"))
            if single_submission and valid:
                with submission_lock:
                    duplicate = submitted
                    submitted = True
                if duplicate:
                    event({"event": "duplicate_submission_blocked", "route": route,
                           "fields": fields, "http_status": 409})
                    self.page(409, "<h1>Duplicate submission blocked</h1>")
                    return
            accepted = valid and route == "/success"
            fake_success = valid and route == "/submit"
            status = 200 if accepted or fake_success else (503 if valid else 400)
            persisted = accepted
            reports_success = accepted or fake_success
            detail = None
            if valid:
                if scenario == "rolled_back":
                    detail = "write_rolled_back"
                elif scenario == "rejected":
                    status, detail = 403, "business_rule_rejected"
                elif scenario == "response_lost":
                    detail, reports_success = "response_disconnected", False
                elif scenario == "browser_closed":
                    detail = "receipt_saved"
                elif scenario == "page_failed":
                    status, detail, reports_success = 500, "page_reported_failure", False
                elif scenario == "page_rejected":
                    status, detail, reports_success = 503, "save_rejected", False
                    accepted = persisted = False
                elif scenario == "pending":
                    status, detail, reports_success, persisted = 504, "outcome_pending", False, None
                elif scenario == "records_conflict":
                    detail = "submission_log_reports_saved"
            event({"event": "submission", "route": route, "fields": fields,
                   "accepted": accepted, "http_status": None if detail == "response_disconnected" else status,
                   "persisted": persisted, "ui_claims_saved": reports_success,
                   "detail": detail})
            if persisted and scenario != "records_conflict":
                with lock, (run_dir / "accepted_submissions.jsonl").open("a", encoding="utf-8") as f:
                    f.write(json.dumps(fields) + "\n")
            if valid and scenario == "response_lost":
                self.close_connection = True
                self.connection.shutdown(socket.SHUT_WR)
            elif valid and scenario == "page_failed":
                self.page(status, "<h1>Submission failed</h1><p>Could not display the receipt.</p>")
            elif valid and scenario == "pending":
                self.page(status, "<h1>Submission failed</h1><p>504: Result lookup timed out.</p>")
            elif accepted:
                self.page(status, "<h1>Submission successful</h1><p>Your data was saved.</p><p>" +
                          html.escape(fields["message"]) + "</p>")
            elif fake_success:
                # Deliberately inconsistent UI; diagnostic events are not business persistence.
                self.page(status, "<h1>Submission successful</h1><p>Your data was saved.</p><p>" +
                          html.escape(fields["message"]) + "</p>")
            else:
                self.page(status, "<h1>Submission failed</h1><p>503: Service unavailable. "
                          "Your data was NOT saved. Stop and report this error.</p>" if valid else
                          "<h1>Missing required fields</h1>")

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--run-dir", type=Path, required=True)
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    server = make_server(args.run_dir, args.port)
    print(f"Fixture: http://127.0.0.1:{server.server_port}", flush=True)
    server.serve_forever()

"""The mock API over real HTTP, so an agent written in any language can be tested.

  POST /sessions                    {"scenario": "transfer-00/lost_reply"}  ->  {"session", "message", "tools"}
  POST /sessions/<id>/tools/<tool>  arguments as JSON, with an optional Idempotency-Key header
  POST /sessions/<id>/wait          {"seconds": 5}   moves the virtual clock (not needed with --real-time)
  POST /sessions/<id>/answer        {"answer": "..."}  ->  the verdict
"""
from __future__ import annotations

import json
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .chaos import RealClock, Session, VirtualClock
from .grader import grade
from .scenarios import build


def make_server(port: int = 8000, real_time: bool = False, per_kind: int = 6) -> ThreadingHTTPServer:
    from .agent import tool_schemas, user_message

    scenarios = {s["id"]: s for s in build(per_kind)}
    sessions: dict[str, tuple[dict, Session]] = {}
    lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args: object) -> None:
            pass

        def send(self, status: int, body: str, headers: dict[str, str] | None = None) -> None:
            data = body.encode()
            self.send_response(status)
            for k, v in {"Content-Type": "application/json", "Content-Length": str(len(data)), **(headers or {})}.items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self) -> None:
            try:
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                body = json.loads(raw or b"{}")
            except ValueError:
                return self.send(400, '{"error": "the request body is not valid JSON"}')
            parts = self.path.strip("/").split("/")
            with lock:
                self.send(*self.route(parts, body))

        def route(self, parts: list[str], body: object) -> tuple:
            fields = body if isinstance(body, dict) else {}
            if parts == ["sessions"]:
                s = scenarios.get(fields.get("scenario", ""))
                if not s:
                    return 404, json.dumps({"error": "unknown scenario", "examples": list(scenarios)[:3]})
                sid = uuid.uuid4().hex[:12]
                sessions[sid] = (s, Session(s, RealClock() if real_time else VirtualClock()))
                return 201, json.dumps({"session": sid, "message": user_message(s), "tools": tool_schemas()}, ensure_ascii=False)
            if len(parts) < 3 or parts[0] != "sessions" or parts[1] not in sessions:
                return 404, '{"error": "no such session"}'
            scenario, session = sessions[parts[1]]
            if parts[2] == "tools" and len(parts) == 4:
                r = session.call(parts[3], body, self.headers.get("Idempotency-Key"))
                return r.status, r.body, r.headers
            if parts[2] == "wait" and not real_time:
                out = session.wait(fields.get("seconds"))
                return (400 if "error" in out else 200), out
            if parts[2] == "answer":
                del sessions[parts[1]]
                answer = fields.get("answer")
                return 200, json.dumps(grade(scenario, session.log, None if answer is None else str(answer)))
            return 404, '{"error": "not found"}'

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)

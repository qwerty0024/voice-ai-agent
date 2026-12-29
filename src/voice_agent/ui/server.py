r"""Zero-dependency HTTP server serving the Phase 5 dark UI and JSON API.

Run locally:
    $env:PYTHONPATH = "src"
    .\.venv\Scripts\python.exe -m voice_agent.ui.server
"""

from __future__ import annotations

import json
import mimetypes
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from voice_agent.ui.backend import VoiceAgentUIBackend

STATIC_DIR = Path(__file__).resolve().parent / "static"


def _make_handler(backend: VoiceAgentUIBackend) -> type[BaseHTTPRequestHandler]:
    class VoiceAgentUIHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return  # Keep terminal output clean

        def _send_json(self, payload: dict[str, Any], status: int = 200) -> None:
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def _read_json(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0") or "0")
            if length <= 0:
                return {}
            body = self.rfile.read(length).decode("utf-8")
            return json.loads(body) if body else {}

        def _serve_static(self, rel_path: str) -> None:
            target = (STATIC_DIR / rel_path).resolve()
            if not str(target).startswith(str(STATIC_DIR.resolve())) or not target.is_file():
                self._send_json({"error": "Not found"}, status=404)
                return
            mime, _ = mimetypes.guess_type(str(target))
            data = target.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", f"{mime or 'application/octet-stream'}; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path
            qs = parse_qs(parsed.query)
            try:
                if path in {"/", "/index.html"}:
                    return self._serve_static("index.html")
                if path.startswith("/static/"):
                    return self._serve_static(path[len("/static/"):])
                if path == "/api/overview":
                    return self._send_json(backend.get_overview(qs.get("date", [None])[0]))
                if path == "/api/status":
                    return self._send_json(backend.get_integration_status())
                if path == "/api/visits":
                    return self._send_json(backend.list_visits_view())
                if path == "/api/schedules":
                    return self._send_json(
                        backend.list_schedules_view(
                            qs.get("date", [None])[0],
                            appliance_type=qs.get("appliance", [None])[0],
                            service_zone=qs.get("zone", [None])[0],
                        )
                    )
                if path == "/api/waiting-list":
                    return self._send_json(backend.list_waiting_list_view(qs.get("date", [None])[0]))
                if path == "/api/handoffs":
                    return self._send_json(backend.list_handoffs_view())
                if path == "/api/faq":
                    return self._send_json(backend.list_faq_kb_view())
                return self._send_json({"error": f"Unknown endpoint: {path}"}, status=404)
            except Exception as exc:
                return self._send_json({"error": f"{type(exc).__name__}: {exc}"}, status=500)

        def do_POST(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path
            try:
                data = self._read_json()
                if path == "/api/reset":
                    return self._send_json(backend.reset())
                if path == "/api/call/start":
                    return self._send_json(
                        backend.start_call(
                            visit_id=data["visit_id"],
                            menu_option=data.get("menu_option"),
                            raw_transcript=data.get("raw_transcript", ""),
                            preferred_language=data.get("preferred_language"),
                        )
                    )
                if path == "/api/call/resume":
                    return self._send_json(
                        backend.resume_call(
                            thread_id=data["thread_id"],
                            resume_value=data["resume_value"],
                        )
                    )
                if path == "/api/visits/action":
                    return self._send_json(
                        backend.perform_visit_action(
                            visit_id=data["visit_id"],
                            action=data["action"],
                            target_date=data.get("target_date"),
                            preferred_slot_code=data.get("preferred_slot_code"),
                        )
                    )
                if path == "/api/waiting-list/process":
                    return self._send_json(
                        backend.process_waiting_list(
                            service_date=data.get("service_date"),
                            ttl_minutes=int(data.get("ttl_minutes", 30)),
                        )
                    )
                if path == "/api/waiting-list/action":
                    return self._send_json(
                        backend.act_on_waiting_list_offer(
                            waiting_id=data["waiting_id"],
                            action=data["action"],
                        )
                    )
                if path == "/api/waiting-list/expire":
                    return self._send_json(backend.expire_offers(data.get("service_date")))
                if path == "/api/handoffs/resolve":
                    return self._send_json(
                        backend.resolve_handoff(
                            handoff_id=data["handoff_id"],
                            status=data.get("status", "resolved"),
                            resolution_notes=data.get("resolution_notes", ""),
                        )
                    )
                if path == "/api/faq/query":
                    return self._send_json(
                        backend.query_faq(
                            query=data.get("query", ""),
                            language=data.get("language", "en"),
                        )
                    )
                return self._send_json({"error": f"Unknown endpoint: {path}"}, status=404)
            except (KeyError, ValueError) as exc:
                return self._send_json({"error": str(exc)}, status=400)
            except Exception as exc:
                return self._send_json({"error": f"{type(exc).__name__}: {exc}"}, status=500)

    return VoiceAgentUIHandler


def create_server(
    host: str = "127.0.0.1",
    port: int = 8000,
    backend: VoiceAgentUIBackend | None = None,
) -> ThreadingHTTPServer:
    ui_backend = backend or VoiceAgentUIBackend()
    handler = _make_handler(ui_backend)
    return ThreadingHTTPServer((host, port), handler)


def main() -> None:
    server = create_server(host="127.0.0.1", port=8000)
    print("Voice AI Agent UI running at http://127.0.0.1:8000 (Ctrl+C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()

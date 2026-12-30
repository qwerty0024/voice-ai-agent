"""Phase 5 UI backend adapter and HTTP server integration tests.

Uses an ephemeral localhost port inside the test process — zero external servers,
zero live DBs, and zero live LLM calls required.
"""

from __future__ import annotations

import http.client
import json
import sys
import threading
import unittest
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
SRC_DIR = ROOT_DIR / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from voice_agent.ui import VoiceAgentUIBackend, create_server


class TestPhase5UI(unittest.TestCase):
    """Verify the zero-dependency Phase 5 UI wraps existing Phase 1-4 modules cleanly."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.backend = VoiceAgentUIBackend(force_in_memory=True)
        cls.server = create_server(host="127.0.0.1", port=0, backend=cls.backend)
        cls.port = cls.server.server_address[1]
        cls.base_url = f"http://127.0.0.1:{cls.port}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self) -> None:
        self.backend.reset()

    def _get(self, path: str) -> tuple[int, str, bytes]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            conn.request("GET", path)
            resp = conn.getresponse()
            return resp.status, resp.getheader("Content-Type", ""), resp.read()
        finally:
            conn.close()

    def _post_json(self, path: str, body: dict) -> tuple[int, dict]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            payload = json.dumps(body).encode("utf-8")
            conn.request("POST", path, body=payload, headers={"Content-Type": "application/json"})
            resp = conn.getresponse()
            return resp.status, json.loads(resp.read().decode("utf-8"))
        finally:
            conn.close()

    def test_static_assets_serve_and_include_accessibility_and_reduced_motion(self) -> None:
        for path, marker in (
            ("/", b"Skip to main content"),
            ("/static/tokens.css", b"#155EEF"),
            ("/static/tokens.css", b"#080B12"),
            ("/static/tokens.css", b"#EF3340"),
            ("/static/styles.css", b"prefers-reduced-motion"),
            ("/static/orb.js", b"VoiceAgentOrb"),
            ("/static/orb.js", b"calcNormal"),
            ("/static/orb.js", b"sdTorus"),
            ("/static/orb.js", b"particles"),
            ("/static/interactions.js", b"--rx"),
            ("/static/styles.css", b"rotateX"),
            ("/static/app.js", b"setupPushToTalk"),
        ):
            status, _ctype, body = self._get(path)
            self.assertEqual(status, 200)
            self.assertIn(marker, body)

        # Ensure previous teal/cyan/violet palette is completely removed from tokens & styles
        for css_path in ("/static/tokens.css", "/static/styles.css", "/static/orb.js"):
            _, _, css_body = self._get(css_path)
            for forbidden in (b"#2dd4bf", b"#0f766e", b"#14b8a6", b"#34d399"):
                self.assertNotIn(forbidden, css_body.lower())

    def test_overview_status_and_attribution(self) -> None:
        status, _, body = self._get("/api/overview")
        self.assertEqual(status, 200)
        data = json.loads(body.decode("utf-8"))
        self.assertEqual(data["counts"]["total_capacity"], 12)
        self.assertEqual(data["counts"]["open_slots"], 2)
        attr = data["integration"]["orb_attribution"]
        self.assertIn("vladkolokolnikov", attr["reference"])
        self.assertEqual(attr["license"], "CC BY 4.0")

    def test_call_simulator_confirm_multi_turn_and_burning_smell_handoff(self) -> None:
        # 1) Press 1 -> pauses for follow-up details -> resume confirms visit
        code, paused = self._post_json(
            "/api/call/start",
            {"visit_id": "VISIT-001", "menu_option": "1", "raw_transcript": ""},
        )
        self.assertEqual(code, 200)
        self.assertEqual(paused["status"], "paused")

        code, final = self._post_json(
            "/api/call/resume",
            {
                "thread_id": paused["thread_id"],
                "resume_value": "AC not cooling, near Green Park Metro, 9 to 11 am works",
            },
        )
        self.assertEqual(code, 200)
        self.assertEqual(final["status"], "completed")
        self.assertEqual(final["decision"]["action"], "confirm_appointment")

        # 2) Burning smell in Hindi -> creates human handoff -> visible in /api/handoffs -> resolve
        code, esc = self._post_json(
            "/api/call/start",
            {"visit_id": "VISIT-002", "raw_transcript": "AC से जलने की बदबू आ रही है"},
        )
        self.assertEqual(code, 200)
        self.assertEqual(esc["status"], "paused")
        self.assertEqual(esc["interrupt"]["type"], "human_handoff")

        _, _, ho_body = self._get("/api/handoffs")
        handoffs = json.loads(ho_body.decode("utf-8"))["handoffs"]
        self.assertEqual(len(handoffs), 1)
        handoff_id = handoffs[0]["handoff_id"]

        code, resolved = self._post_json(
            "/api/handoffs/resolve",
            {"handoff_id": handoff_id, "status": "resolved", "resolution_notes": "Advised MCB off."},
        )
        self.assertEqual(code, 200)
        self.assertEqual(resolved["handoff"]["status"], "resolved")

    def test_waiting_list_process_invalid_action_and_expire(self) -> None:
        code, proc = self._post_json("/api/waiting-list/process", {})
        self.assertEqual(code, 200)
        statuses = {r["waiting_id"]: r["status"] for r in proc["results"]}
        self.assertEqual(statuses["WAIT-001"], "offered")

        # Invalid waiting-list action returns 400
        bad_code, bad_body = self._post_json(
            "/api/waiting-list/action",
            {"waiting_id": "WAIT-001", "action": "maybe"},
        )
        self.assertEqual(bad_code, 400)
        self.assertIn("accept", bad_body["error"])

        # Expire stale offers releases hold
        code, exp = self._post_json("/api/waiting-list/expire", {})
        self.assertEqual(code, 200)
        self.assertEqual(exp["expired_count"], 2)

    def test_faq_query_distinguishes_inspection_fee_from_repair_cost(self) -> None:
        code, fee = self._post_json(
            "/api/faq/query",
            {"query": "What is the AC inspection charge?", "language": "hinglish"},
        )
        self.assertEqual(code, 200)
        self.assertTrue(fee["supported"])
        self.assertIn("INR 299 hai", fee["answer"])

        code, unknown = self._post_json(
            "/api/faq/query",
            {"query": "How much will the repair cost?", "language": "en"},
        )
        self.assertEqual(code, 200)
        self.assertFalse(unknown["supported"])
        self.assertTrue(unknown["unknown_repair_cost"])


if __name__ == "__main__":
    unittest.main()

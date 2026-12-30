"""Council and compact-wave tests. Fake local servers stand in for the
providers, so no keys or network are needed."""
import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from frozen_ai import council as C  # noqa: E402
from frozen_ai import wave as W  # noqa: E402
from frozen_ai.backend import Backend  # noqa: E402

try:
    import anthropic  # noqa: F401
    HAVE_SDK = True
except ImportError:
    HAVE_SDK = False


class _Fake(BaseHTTPRequestHandler):
    """OpenAI-compatible (/chat/completions, /models) and Anthropic (/v1/messages)."""
    seen: list = []
    reply = "fake answer"

    def log_message(self, *a):
        pass

    def _json(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.endswith("/models"):
            return self._json(200, {"data": [{"id": "gemini-4-neon"}, {"id": "grok-4.7"}, {"id": "local"}]})
        self._json(404, {})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        _Fake.seen.append({"path": self.path, "headers": dict(self.headers), "body": body})
        if self.path.endswith("/v1/messages"):
            return self._json(200, {
                "id": "msg_1", "type": "message", "role": "assistant", "model": body["model"],
                "content": [{"type": "text", "text": "Reason: " + _Fake.reply}],
                "stop_reason": "end_turn", "stop_sequence": None,
                "usage": {"input_tokens": 5, "output_tokens": 3}})
        if self.path.endswith("/chat/completions"):
            system = body["messages"][0]["content"]
            text = ("Agree: x. Differ: y. Your call: z." if system.startswith("You are Frozen AI")
                    else f"{body['model']}: {_Fake.reply}")
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for piece in (text[:5], text[5:]):
                chunk = {"choices": [{"delta": {"content": piece}}]}
                self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
            self.wfile.write(b"data: [DONE]\n\n")
            return
        self._json(404, {})


class CouncilTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = HTTPServer(("127.0.0.1", 0), _Fake)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.srv.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def setUp(self):
        _Fake.seen.clear()
        self.env = dict(os.environ)
        os.environ.update({"GEMINI_API_KEY": "g-test", "XAI_API_KEY": "x-test"})

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self.env)

    def seats(self):
        seats = [dict(s) for s in C.DEFAULT_SEATS]
        for s in seats:
            if s["kind"] == "openai":
                s["url"] = self.url + "/v1"
        return seats

    def test_default_seats_are_the_three_branches_plus_open(self):
        self.assertEqual([s["seat"] for s in C.DEFAULT_SEATS], ["gemini", "claude", "grok", "open"])
        self.assertIn("Ayn Rand", C.DEFAULT_SEATS[1]["role"])

    def test_openai_seats_get_role_key_and_only_the_question(self):
        ops = C.convene("Is it raining?", self.seats(), only=["gemini", "grok", "open"])
        self.assertTrue(all(o.ok for o in ops), [o.error for o in ops])
        self.assertEqual(ops[0].text, "gemini-4-neon: fake answer")
        by_key = {r["headers"].get("Authorization"): r["body"] for r in _Fake.seen}
        self.assertIn("Bearer g-test", by_key)
        self.assertIn("Bearer x-test", by_key)
        self.assertIn("Authority & Data", by_key["Bearer g-test"]["messages"][0]["content"])
        for r in _Fake.seen:  # system role + the question, nothing from a vault
            self.assertEqual(len(r["body"]["messages"]), 2)
            self.assertEqual(r["body"]["messages"][1]["content"], "Is it raining?")

    def test_missing_key_skips_seat_without_breaking_the_others(self):
        del os.environ["XAI_API_KEY"]
        ops = {o.seat: o for o in C.convene("q", self.seats(), only=["gemini", "grok"])}
        self.assertTrue(ops["gemini"].ok)
        self.assertEqual(ops["grok"].error, "set XAI_API_KEY")
        self.assertIn("skipped: set XAI_API_KEY", C.render("q", list(ops.values())))

    def test_unreachable_seat_is_reported(self):
        seats = self.seats()
        seats[0]["url"] = "http://127.0.0.1:9/v1"
        op = C.convene("q", seats, only=["gemini"], timeout=3)[0]
        self.assertFalse(op.ok)
        self.assertIn("not reachable", op.error)

    def test_clerk_summarizes_locally_and_needs_two_answers(self):
        ops = C.convene("q", self.seats(), only=["gemini", "grok"])
        local = Backend(self.url + "/v1")
        self.assertTrue(C.clerk_summary("q", ops, local).startswith("Agree:"))
        self.assertEqual(C.clerk_summary("q", ops[:1], local), "")

    def test_config_roundtrip_and_check(self):
        with tempfile.TemporaryDirectory() as d:
            p = C.write_default(Path(d) / "council.json")
            with self.assertRaises(FileExistsError):
                C.write_default(p)
            self.assertEqual(C.load_seats(p)[2]["seat"], "grok")
        rows = dict(C.check([s for s in self.seats() if s["kind"] == "openai"]))
        self.assertEqual(rows["gemini"], "ok: gemini-4-neon")
        seats = self.seats()
        seats[0]["model"] = "gemini-9"
        self.assertIn("not listed", dict(C.check(seats[:1]))["gemini"])

    @unittest.skipUnless(HAVE_SDK, "anthropic SDK not installed")
    def test_claude_seat_uses_sdk_with_effort_and_fallbacks(self):
        os.environ.update({"ANTHROPIC_API_KEY": "a-test", "ANTHROPIC_BASE_URL": self.url})
        op = C.convene("Should I own it?", self.seats(), only=["claude"])[0]
        self.assertTrue(op.ok, op.error)
        self.assertEqual(op.text, "Reason: fake answer")
        req = [r for r in _Fake.seen if r["path"].endswith("/v1/messages")][0]
        self.assertEqual(req["body"]["model"], "claude-opus-5-6")
        self.assertEqual(req["body"]["output_config"], {"effort": "medium"})
        self.assertEqual(req["body"]["fallbacks"], "default")
        self.assertIn("server-side-fallback-2026-07-01", req["headers"].get("anthropic-beta", ""))
        self.assertIn("Ayn Rand", req["body"]["system"])


class CompactWaveTest(unittest.TestCase):
    def test_roundtrip_and_fewer_tones(self):
        text = ("Gemini says the data shows prices rose. Claude says the choice is yours to make, "
                "and Grok says the obvious answer could be wrong this week.")
        pcm = W.encode_compact(text)
        self.assertEqual(W.unpack_compact(W.decode_bytes(pcm)), text)
        toks = [t if i == 0 else " " + t for i, t in enumerate(text.split(" "))]
        self.assertLess(len(pcm), 0.75 * len(W.encode_tokens(toks)))

    def test_tiny_and_unicode_text(self):
        for text in ["", "ok", "héllo ❄️ Frost"]:
            self.assertEqual(W.unpack_compact(W.pack_compact(text)), text)

    def test_damaged_and_foreign_blobs(self):
        with self.assertRaises(ValueError):
            W.unpack_compact(b"FZ1\x01whatever")
        blob = bytearray(W.pack_compact("a longer answer that compresses well " * 3))
        blob[6] ^= 0xFF
        try:
            W.unpack_compact(bytes(blob))
        except ValueError:
            pass  # damaged deflate: a clear error, not a crash


if __name__ == "__main__":
    unittest.main()

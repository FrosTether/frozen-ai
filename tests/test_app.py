"""The desktop app's calls, over real HTTP, against a stand-in model server."""
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_frozen import fake_model  # noqa: E402


class AppTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_home = os.environ.get("FROZEN_HOME")
        os.environ["FROZEN_HOME"] = self.tmp.name
        from frozen_ai import app as A
        self.A = A
        self.model, self.model_url, self.seen = fake_model("Frozen")
        self.app = A.App(home=Path(self.tmp.name), local_url=self.model_url)
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), A.make_handler(self.app))
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"

    def tearDown(self):
        self.srv.shutdown()
        self.model.shutdown()
        self.app.stop()
        self.tmp.cleanup()
        if self.old_home is None:
            os.environ.pop("FROZEN_HOME", None)
        else:
            os.environ["FROZEN_HOME"] = self.old_home

    def call(self, name, args=None, origin=None):
        req = urllib.request.Request(self.base + "/app/" + name, data=json.dumps(args or {}).encode(),
                                     headers={"Content-Type": "application/json"}, method="POST")
        if origin:
            req.add_header("Origin", origin)
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                raw = r.read().decode()
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())
        if name == "chat":
            return 200, [json.loads(x) for x in raw.splitlines() if x.strip()]
        return 200, json.loads(raw)

    def test_page_and_flow(self):
        with urllib.request.urlopen(self.base + "/", timeout=5) as r:
            self.assertIn(b"Frozen AI", r.read())
        code, st = self.call("status")
        self.assertEqual(code, 200)
        self.assertIsNone(st["unlocked"])
        self.assertIn(st["recommended"], [t["name"] for t in st["tiers"]])

        code, r = self.call("chat", {"prompt": "hi"})
        self.assertIn("error", r[-1])  # vault still locked

        code, r = self.call("unlock", {"user": "jacob", "pass": "short"})
        self.assertEqual(code, 400)
        code, r = self.call("unlock", {"user": "jacob", "pass": "correct horse"})
        self.assertEqual(r["unlocked"], "jacob")

        code, lines = self.call("chat", {"prompt": "remember: I like pancakes"})
        self.assertTrue(lines[-1]["done"])
        self.assertEqual(lines[-1]["learned"], "I like pancakes")
        text = "".join(x["t"] for x in lines if "t" in x)
        self.assertIn("pancakes", text)

        code, f = self.call("facts")
        self.assertEqual([x["text"] for x in f["facts"]], ["I like pancakes"])

        # tones: plain, then locked with a passphrase, each read back
        code, w = self.call("wave", {"mode": "data"})
        code, d = self.call("decode", {"wav_b64": w["wav_b64"]})
        self.assertEqual(d, {"text": text, "locked": False})
        code, w = self.call("wave", {"mode": "locked", "pass": "tone pass 123"})
        code, bad = self.call("decode", {"wav_b64": w["wav_b64"], "pass": "wrong pass 1"})
        self.assertEqual(code, 400)
        code, d = self.call("decode", {"wav_b64": w["wav_b64"], "pass": "tone pass 123"})
        self.assertEqual(d, {"text": text, "locked": True})

        code, f = self.call("forget", {"text": "pancakes"})
        self.assertEqual(f["removed"], 1)

        # lock, then a wrong passphrase is refused and the right one reopens it
        self.call("lock")
        code, r = self.call("unlock", {"user": "jacob", "pass": "wrong horse"})
        self.assertEqual(code, 400)
        self.assertIn("passphrase", r["error"])
        code, r = self.call("unlock", {"user": "jacob", "pass": "correct horse"})
        self.assertEqual(r["unlocked"], "jacob")

    def test_other_web_pages_cannot_call(self):
        code, r = self.call("status", origin="https://evil.example")
        self.assertEqual(code, 403)

    def test_phone_uses_pc_with_code(self):
        A = self.A
        self.app.settings.update(lan_code="ice snow frost polar glacier north")
        lan = ThreadingHTTPServer(("127.0.0.1", 0), A.make_lan_handler(self.app))
        threading.Thread(target=lan.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{lan.server_address[1]}"
        try:
            from frozen_ai.backend import Backend, BackendError
            with self.assertRaises(BackendError):
                Backend(url + "/v1", api_key="wrong words").chat([{"role": "user", "content": "hi"}])
            out = Backend(url + "/v1", api_key="Ice Snow frost polar glacier  north").chat([{"role": "user", "content": "hi"}])
            self.assertTrue(out.startswith("Frozen here."))
            # the phone's own app: hard questions go to the PC address it saved
            phone_home = tempfile.mkdtemp()
            phone = A.App(home=Path(phone_home), local_url=None)
            phone.set_pc(url, "ice snow frost polar glacier north")
            self.assertEqual(phone.settings["pc_url"], url)
            r = phone.router()
            self.assertIsNone(r.local)
            self.assertEqual(r.upstream.chat([{"role": "user", "content": "x"}])[:6], "Frozen")
        finally:
            lan.shutdown()


if __name__ == "__main__":
    unittest.main()

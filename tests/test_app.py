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
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_frozen import fake_model  # noqa: E402


class AppTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        home = patch.dict(os.environ, FROZEN_HOME=self.tmp.name)
        home.start()
        self.addCleanup(home.stop)
        from frozen_ai import app as A
        self.A = A
        self.model, self.model_url, self.seen = fake_model("Frozen")
        self.app = A.App(home=Path(self.tmp.name), local_url=self.model_url)
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), A.make_handler(self.app))
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.model.shutdown()
        self.model.server_close()
        self.app.stop()
        self.tmp.cleanup()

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

    def test_prompt_freeze_precedes_learning_and_model_call(self):
        from frozen_ai import seal, wave
        self.call("unlock", {"user": "test", "pass": "test vault"})
        prompt = "remember: fresh snow ❄"
        args = {"prompt": prompt, "freeze": True, "tone_pass": "test tones"}
        folder = self.app.home / "prompt-waves"

        def during_hold(seconds):
            self.assertEqual(seconds, 7.5)
            self.assertFalse(self.seen)
            self.assertFalse(self.app.vault.facts)
            self.assertFalse(list(folder.glob("*.wav")))

        with patch("frozen_ai.freeze.time") as clock:
            clock.monotonic.side_effect = [100, 100.5]
            clock.sleep.side_effect = during_hold
            _, lines = self.call("chat", args)
            clock.sleep.assert_called_once()
        self.assertTrue(lines[-1]["done"], lines)
        saved = Path(lines[-1]["prompt_wav"])
        self.assertEqual(list(folder.iterdir()), [saved])
        self.assertEqual(saved.suffix, ".wav")
        if os.name == "posix":
            self.assertEqual(saved.stat().st_mode & 0o777, 0o600)
        pcm, rate = wave.read_wav(saved)
        blob = wave.decode_bytes(pcm, wave.config_for_rate(rate))
        self.assertEqual(seal.open_sealed(blob, passphrase="test tones"), [prompt])
        self.assertEqual(self.seen[0]["messages"][-1]["content"], prompt)
        self.assertNotIn("test tones", json.dumps(self.seen))
        self.assertEqual(lines[-1]["learned"], "fresh snow ❄")

    def test_failed_freeze_never_dispatches_or_teaches(self):
        self.call("unlock", {"user": "test", "pass": "test vault"})
        args = {"prompt": "remember: hello", "freeze": True, "tone_pass": "test tones"}
        with patch("frozen_ai.freeze.time.sleep"), patch("frozen_ai.freeze.wave.decode_bytes", return_value=b"wrong"):
            _, lines = self.call("chat", args)
        self.assertIn("verification failed", lines[-1]["error"])
        with patch("frozen_ai.freeze.wave.write_wav", side_effect=OSError("disk full")):
            _, lines = self.call("chat", args)
        self.assertIn("disk full", lines[-1]["error"])
        self.assertFalse(list((self.app.home / "prompt-waves").iterdir()))
        for change in ({"tone_pass": ""}, {"prompt": "❄" * 342}):
            _, lines = self.call("chat", {**args, **change})
            self.assertIn("not sent", lines[-1]["error"])
        self.assertFalse(self.seen)
        self.assertFalse(self.app.vault.facts)

    def test_vault_lock_during_hold_stops_dispatch(self):
        self.call("unlock", {"user": "test", "pass": "test vault"})
        with patch("frozen_ai.freeze.time.sleep", side_effect=lambda _: self.app.lock_vault()):
            _, lines = self.call("chat", {"prompt": "hi", "freeze": True, "tone_pass": "test tones"})
        self.assertIn("not sent", lines[-1]["error"])
        self.assertFalse(self.seen)

    def test_cli_freeze_cancellation_and_reply_waves(self):
        from frozen_ai.cli import main
        folder = self.app.home / "waves"
        args = ["--user", "cli", "chat", "--local", self.model_url, "--prefer", "local",
                "--freeze-prompt", "--wave-dir", str(folder), "--wave", "data"]
        with patch.dict(os.environ, FROZEN_PASS="test vault", FROZEN_WAVE_PASS="test tones"), \
                patch("builtins.input", side_effect=["cancel me", "hi", "again", EOFError]), \
                patch("frozen_ai.freeze.time.sleep", side_effect=[KeyboardInterrupt, None, None]), \
                patch("builtins.print"):
            main(args)
        self.assertEqual([req["messages"][-1]["content"] for req in self.seen], ["hi", "again"])
        self.assertEqual(len(list(folder.glob("prompt-*.wav"))), 2)
        self.assertEqual(len(list(folder.glob("reply-*.wav"))), 2)
        self.assertFalse(list(folder.glob("*.part")))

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

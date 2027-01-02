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

from frozen_ai import wave as W  # noqa: E402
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
        code, w = self.call("wave", {"mode": "locked", "pass": "tone pass 123 snow"})
        code, bad = self.call("decode", {"wav_b64": w["wav_b64"], "pass": "wrong pass 1"})
        self.assertEqual(code, 400)
        code, d = self.call("decode", {"wav_b64": w["wav_b64"], "pass": "tone pass 123 snow"})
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
        args = {"prompt": prompt, "freeze": True, "tone_pass": "test tones and snow"}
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
        saved = Path(lines[-1]["prompt_file"])
        self.assertEqual(list(folder.iterdir()), [saved])
        self.assertEqual(saved.suffix, ".wav")
        if os.name == "posix":
            self.assertEqual(saved.stat().st_mode & 0o777, 0o600)
        pcm, rate = wave.read_wav(saved)
        blob = wave.decode_bytes(pcm, wave.config_for_rate(rate))
        self.assertEqual(seal.open_sealed(blob, passphrase="test tones and snow"), [prompt])
        self.assertEqual(self.seen[0]["messages"][-1]["content"], prompt)
        self.assertNotIn("test tones and snow", json.dumps(self.seen))
        self.assertEqual(lines[-1]["learned"], "fresh snow ❄")

    def test_failed_freeze_never_dispatches_or_teaches(self):
        self.call("unlock", {"user": "test", "pass": "test vault"})
        args = {"prompt": "remember: hello", "freeze": True, "tone_pass": "test tones and snow"}
        with patch("frozen_ai.freeze.time.sleep"), patch("frozen_ai.freeze.wave.decode_bytes", return_value=b"wrong"):
            _, lines = self.call("chat", args)
        self.assertIn("verification failed", lines[-1]["error"])
        with patch("frozen_ai.freeze.os.fsync", side_effect=OSError("disk full")):
            _, lines = self.call("chat", args)
        self.assertIn("disk full", lines[-1]["error"])
        self.assertFalse(list((self.app.home / "prompt-waves").iterdir()))
        for change in ({"tone_pass": ""}, {"tone_pass": "tooshort"}, {"format": "mp3"}, {"prompt": "❄" * 342}):
            _, lines = self.call("chat", {**args, **change})
            self.assertIn("not sent", lines[-1]["error"])
        self.assertFalse(self.seen)
        self.assertFalse(self.app.vault.facts)

    def test_vault_lock_during_hold_stops_dispatch(self):
        self.call("unlock", {"user": "test", "pass": "test vault"})
        with patch("frozen_ai.freeze.time.sleep", side_effect=lambda _: self.app.lock_vault()):
            _, lines = self.call("chat", {"prompt": "hi", "freeze": True, "tone_pass": "test tones and snow"})
        self.assertIn("not sent", lines[-1]["error"])
        self.assertFalse(self.seen)

    def test_private_chat_follows_up_but_saves_nothing(self):
        self.call("unlock", {"user": "test", "pass": "test vault"})
        self.call("teach", {"text": "I like snow"})
        self.call("chat", {"prompt": "ordinary question"})
        home = self.app.home

        def on_disk():
            return {p.relative_to(home): p.read_bytes() for p in home.rglob("*") if p.is_file()}

        before, vault = on_disk(), json.dumps(self.app.vault.data)
        _, lines = self.call("chat", {"prompt": "remember: secret one", "private": True})
        self.assertTrue(lines[-1]["private"])
        self.assertIsNone(lines[-1]["learned"])
        self.call("chat", {"prompt": "forget: snow", "private": True})
        sent = [m["content"] for m in self.seen[-1]["messages"]]
        self.assertIn("I like snow", sent[0])
        self.assertIn("remember: secret one", sent)
        self.assertNotIn("ordinary question", sent[1:])
        _, lines = self.call("chat", {"prompt": "hi", "private": True, "freeze": True, "tone_pass": "test tones and snow"})
        self.assertIn("error", lines[-1])
        self.assertEqual(on_disk(), before)
        self.assertEqual(json.dumps(self.app.vault.data), vault)

        self.call("end_private")
        self.call("chat", {"prompt": "fresh", "private": True})
        self.assertNotIn("secret one", json.dumps(self.seen[-1]))
        self.call("chat", {"prompt": "ordinary again"})
        self.assertNotIn("fresh", json.dumps(self.seen[-1]))
        self.assertFalse(self.app.private_turns)
        self.call("chat", {"prompt": "last one", "private": True})
        self.call("lock")
        self.assertFalse(self.app.private_turns)

    def test_cli_private_chat_saves_nothing(self):
        from frozen_ai.cli import main
        from frozen_ai.vault import Vault
        args = ["--user", "cli", "chat", "--local", self.model_url, "--prefer", "local", "--private"]
        with patch.dict(os.environ, FROZEN_PASS="test vault"), patch("builtins.print"), \
                patch("builtins.input", side_effect=["remember: secret", "and then?", EOFError]):
            main(args)
            for extra in (["--freeze-prompt"], ["--wave", "data"]):
                with self.assertRaises(SystemExit):
                    main(args + extra)
        self.assertIn("remember: secret", [m["content"] for m in self.seen[-1]["messages"]])
        v = Vault.open("cli", "test vault")
        self.assertEqual((v.facts, v.data["history"]), ([], []))

    @unittest.skipUnless(W.has_opus(), "soundfile isn't installed")
    def test_opus_prompt_opens_in_app_and_cli(self):
        import base64
        import contextlib
        import io
        from frozen_ai.cli import main
        self.call("unlock", {"user": "test", "pass": "test vault"})
        pw, prompt = "test tones and snow", "❄ " + "x" * 1020
        with patch("frozen_ai.freeze.time.sleep"):
            _, lines = self.call("chat", {"prompt": prompt, "freeze": True, "tone_pass": pw, "format": "opus"})
        self.assertTrue(lines[-1].get("done"), lines)
        saved = Path(lines[-1]["prompt_file"])
        self.assertEqual(saved.suffix, ".opus")
        self.assertLess(saved.stat().st_size, 250_000)   # the WAV is 2.7 MB
        _, d = self.call("decode", {"wav_b64": base64.b64encode(saved.read_bytes()).decode(), "pass": pw})
        self.assertEqual(d, {"text": prompt, "locked": True})
        out = io.StringIO()
        with patch.dict(os.environ, FROZEN_WAVE_PASS=pw), contextlib.redirect_stdout(out):
            main(["wave", "decode", str(saved)])
        self.assertEqual(out.getvalue().strip(), prompt)

    def test_missing_opus_support_blocks_the_send(self):
        self.call("unlock", {"user": "test", "pass": "test vault"})
        with patch.dict(sys.modules, soundfile=None):
            self.assertFalse(W.has_opus())
            _, lines = self.call("chat", {"prompt": "hi", "freeze": True, "tone_pass": "test tones and snow", "format": "opus"})
        self.assertIn("soundfile", lines[-1]["error"])
        self.assertFalse(self.seen)

    def test_cli_freeze_cancellation_and_reply_waves(self):
        from frozen_ai.cli import main
        folder = self.app.home / "waves"
        args = ["--user", "cli", "chat", "--local", self.model_url, "--prefer", "local",
                "--freeze-prompt", "--wave-dir", str(folder), "--wave", "data"]
        with patch.dict(os.environ, FROZEN_PASS="test vault", FROZEN_WAVE_PASS="test tones and snow"), \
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

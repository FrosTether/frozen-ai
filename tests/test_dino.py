"""dino/act and dido: Frozen AI asks, the owner approves with a passphrase, Undo puts it back."""
import contextlib
import io
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from frozen_ai import vault as V  # noqa: E402
from frozen_ai import dino as D  # noqa: E402
from frozen_ai.backend import Backend  # noqa: E402
from frozen_ai.engine import Engine  # noqa: E402
from frozen_ai.router import Router  # noqa: E402

V.SCRYPT_N = 2 ** 12
PW = "correct horse battery"

BLOCK = ('Sure, I can make that list.\n```dino/act\n'
         '{"goal": "Make a shopping list", "steps": ['
         '{"action": "file.write", "args": {"path": "lists/shop.txt", "text": "buns\\npatties\\n"}, "why": "you asked"},'
         '{"action": "memory.remember", "args": {"text": "Jacob shops on Fridays"}, "why": "so I know next time"}]}\n```')


def act_model(reply=BLOCK):
    seen = []

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append(body)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            self.wfile.write(f"data: {json.dumps({'choices': [{'delta': {'content': reply}}]})}\n\n".encode())
            self.wfile.write(b"data: [DONE]\n\n")

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}/v1", seen


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_home = os.environ.get("FROZEN_HOME")
        os.environ["FROZEN_HOME"] = self.tmp.name
        os.environ.pop("FROZEN_WORKSPACE", None)
        self.v = V.Vault.create("jacob", PW)
        self.d = D.Dino(self.v)
        self.root = D.workspace_root("jacob")

    def tearDown(self):
        self.tmp.cleanup()
        if self.old_home is None:
            os.environ.pop("FROZEN_HOME", None)
        else:
            os.environ["FROZEN_HOME"] = self.old_home


class DinoTests(Base):
    def test_nothing_runs_until_dido(self):
        plan = self.d.request([{"action": "file.write", "args": {"path": "a/b.txt", "text": "hi\n"}, "why": "test"}])
        self.assertFalse((self.root / "a/b.txt").exists())
        self.assertIn("Make the file a/b.txt (1 line)", plan["steps"][0]["preview"])
        self.assertEqual([p["id"] for p in self.d.pending()], [plan["id"]])

    def test_wrong_passphrase_runs_nothing(self):
        plan = self.d.request([{"action": "file.write", "args": {"path": "x.txt", "text": "hi"}}])
        with self.assertRaises(D.ActError):
            self.d.run(plan["id"], "not it")
        self.assertFalse((self.root / "x.txt").exists())
        self.assertEqual(len(self.d.pending()), 1)

    def test_run_and_undo_file_and_memory(self):
        (self.root / "keep").mkdir(parents=True)
        (self.root / "keep/old.txt").write_text("old\n")
        plan = self.d.request([
            {"action": "file.write", "args": {"path": "keep/old.txt", "text": "new\n"}},
            {"action": "file.append", "args": {"path": "keep/old.txt", "text": "more\n"}},
            {"action": "file.write", "args": {"path": "deep/new/n.txt", "text": "n"}},
            {"action": "memory.remember", "args": {"text": "likes pancakes"}},
        ])
        run = self.d.run(plan["id"], PW)
        self.assertEqual((self.root / "keep/old.txt").read_text(), "new\nmore\n")
        self.assertTrue((self.root / "deep/new/n.txt").exists())
        self.assertIn("likes pancakes", [f["text"] for f in self.v.facts])
        self.assertEqual(self.d.pending(), [])
        r = self.d.undo(run["id"])
        self.assertEqual((r["back"], r["kept"]), (4, 0))
        self.assertEqual((self.root / "keep/old.txt").read_text(), "old\n")
        self.assertFalse((self.root / "deep").exists())
        self.assertNotIn("likes pancakes", [f["text"] for f in self.v.facts])
        with self.assertRaises(D.ActError):
            self.d.undo(run["id"])  # already undone

    def test_undo_leaves_edited_files_alone(self):
        plan = self.d.request([{"action": "file.write", "args": {"path": "n.txt", "text": "from ai"}}])
        run = self.d.run(plan["id"], PW)
        (self.root / "n.txt").write_text("I edited this")
        r = self.d.undo(run["id"])
        self.assertEqual(r["kept"], 1)
        self.assertEqual((self.root / "n.txt").read_text(), "I edited this")

    def test_forget_and_undo(self):
        self.v.teach("my dog is Rex")
        plan = self.d.request([{"action": "memory.forget", "args": {"text": "dog"}}])
        self.assertIn("my dog is Rex", plan["steps"][0]["preview"])
        run = self.d.run(plan["id"], PW)
        self.assertEqual(self.v.facts, [])
        self.d.undo(run["id"])
        self.assertEqual([f["text"] for f in self.v.facts], ["my dog is Rex"])

    def test_only_some_steps(self):
        plan = self.d.request([{"action": "folder.make", "args": {"path": "one"}},
                               {"action": "folder.make", "args": {"path": "two"}}])
        self.d.run(plan["id"], PW, only=[2])
        self.assertFalse((self.root / "one").exists())
        self.assertTrue((self.root / "two").is_dir())

    def test_refuses_escapes_and_unknown(self):
        bad = [{"action": "file.write", "args": {"path": "../out.txt", "text": "x"}},
               {"action": "file.write", "args": {"path": "/etc/passwd", "text": "x"}},
               {"action": "file.write", "args": {"path": "~/x", "text": "x"}},
               {"action": "shell.run", "args": {"cmd": "rm -rf /"}},
               {"action": "file.write", "args": {"path": "a.txt"}},
               {"action": "file.write", "args": {"path": "a.txt", "text": "x", "mode": "777"}}]
        for s in bad:
            with self.subTest(s=s), self.assertRaises(D.ActError):
                self.d.request([s])
        self.root.mkdir(parents=True, exist_ok=True)
        outside = Path(self.tmp.name) / "outside"
        outside.mkdir()
        (self.root / "link").symlink_to(outside)
        with self.assertRaises(D.ActError):
            self.d.request([{"action": "file.write", "args": {"path": "link/x.txt", "text": "x"}}])

    def test_failed_step_puts_back_earlier_steps(self):
        plan = self.d.request([{"action": "file.write", "args": {"path": "a.txt", "text": "a"}},
                               {"action": "file.write", "args": {"path": "b/c.txt", "text": "c"}}])
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / "b").write_text("now a file, so b/c.txt can't be made")
        with self.assertRaises(Exception):
            self.d.run(plan["id"], PW)
        self.assertFalse((self.root / "a.txt").exists())
        self.assertEqual(len(self.d.pending()), 1)

    def test_state_is_inside_the_encrypted_vault(self):
        self.d.request([{"action": "file.write", "args": {"path": "secret-plan.txt", "text": "top secret words"}}])
        raw = V.vault_path("jacob").read_text()
        self.assertNotIn("secret-plan", raw)
        again = D.Dino(V.Vault.open("jacob", PW))
        self.assertEqual(len(again.pending()), 1)

    def test_parse(self):
        goal, steps = D.parse_requests(BLOCK + "\n```dino/act\nnot json\n```")
        self.assertEqual(goal, "Make a shopping list")
        self.assertEqual([s["action"] for s in steps], ["file.write", "memory.remember"])
        self.assertEqual(D.parse_requests("no blocks here"), ("", []))
        self.assertEqual(D.strip_requests(BLOCK), "Sure, I can make that list.")


class ForwardSecrecyTests(Base):
    """Each run's undo data has its own throwaway key; once it's gone, the passphrase can't bring it back."""

    def secret_run(self, now):
        (self.root).mkdir(parents=True, exist_ok=True)
        (self.root / "plans.txt").write_text("OLD SECRET WORDS")
        d = D.Dino(self.v, now=lambda: now)
        plan = d.request([{"action": "file.write", "args": {"path": "plans.txt", "text": "new text"}}])
        return d, d.run(plan["id"], PW)

    def everything_on_disk(self):
        out = V.vault_path("jacob").read_bytes()
        rec = D.records_dir("jacob")
        for f in (rec.glob("*") if rec.exists() else []):
            out += f.read_bytes()
        return out

    def test_undo_data_is_sealed_under_its_own_key(self):
        d, run = self.secret_run(1000.0)
        sealed = D.records_dir("jacob") / f"{run['id']}.sealed"
        self.assertTrue(sealed.exists())
        self.assertNotIn(b"OLD SECRET WORDS", sealed.read_bytes())
        self.assertNotIn("OLD SECRET WORDS", json.dumps(self.v.data))  # the vault holds only the key
        self.assertIn(run["id"], self.v.data["dino"]["keys"])

    def test_undo_throws_the_key_away(self):
        d, run = self.secret_run(1000.0)
        d.undo(run["id"])
        self.assertEqual((self.root / "plans.txt").read_text(), "OLD SECRET WORDS")
        self.assertEqual(self.v.data["dino"]["keys"], {})
        self.assertFalse((D.records_dir("jacob") / f"{run['id']}.sealed").exists())

    def test_after_the_window_the_passphrase_cant_bring_it_back(self):
        d, run = self.secret_run(1000.0)
        (self.root / "plans.txt").write_text("moved on")
        later = D.Dino(V.Vault.open("jacob", PW), now=lambda: 1000.0 + D.UNDO_WINDOW + 1)
        with self.assertRaises(D.ActError):
            later.undo(run["id"])
        self.assertEqual(later.log()[0]["state"], "expired")
        # someone with the passphrase, the vault and the records folder finds nothing of the old text
        self.assertEqual(V.Vault.open("jacob", PW).data["dino"]["keys"], {})
        self.assertNotIn(b"OLD SECRET WORDS", self.everything_on_disk())

    def test_window_setting(self):
        d = D.Dino(self.v, now=lambda: 0.0)
        d.set_window(2)
        self.assertEqual(d.window(), 7200)
        with self.assertRaises(D.ActError):
            d.set_window(0)

    def test_old_requests_expire(self):
        d = D.Dino(self.v, now=lambda: 0.0)
        plan = d.request([{"action": "folder.make", "args": {"path": "x"}}])
        later = D.Dino(self.v, now=lambda: D.REQUEST_TTL + 1)
        self.assertEqual(later.pending(), [])
        with self.assertRaises(D.ActError):
            later.run(plan["id"], PW)

    def test_what_you_saw_is_what_runs(self):
        plan = self.d.request([{"action": "folder.make", "args": {"path": "x"}}])
        with self.assertRaises(D.ActError):
            self.d.run(plan["id"], PW, seen="0000000000000000")
        self.assertFalse((self.root / "x").exists())
        self.d.run(plan["id"], PW, seen=D.summary(plan)["hash"])
        self.assertTrue((self.root / "x").is_dir())


class EngineTests(Base):
    def setUp(self):
        super().setUp()
        self.srv, self.url, self.seen = act_model()

    def tearDown(self):
        self.srv.shutdown()
        super().tearDown()

    def test_act_mode_saves_a_request_and_runs_nothing(self):
        rep = Engine(self.v, Router(Backend(self.url)), act=True).ask("make my shopping list")
        self.assertIn("dino/act", self.seen[0]["messages"][0]["content"])
        self.assertEqual(rep.dino["goal"], "Make a shopping list")
        self.assertFalse((self.root / "lists/shop.txt").exists())
        self.assertNotIn("Jacob shops on Fridays", [f["text"] for f in self.v.facts])

    def test_user_mode_ignores_blocks(self):
        rep = Engine(self.v, Router(Backend(self.url))).ask("make my shopping list")
        self.assertIsNone(rep.dino)
        self.assertNotIn("dino/act", self.seen[0]["messages"][0]["content"])
        self.assertEqual(D.Dino(self.v).pending(), [])


class DidoCliTests(Base):
    def dido(self, *args, typed=PW):
        from frozen_ai import dido
        out = io.StringIO()
        os.environ["FROZEN_PASS"] = PW  # opens the vault for list/show, never approves
        try:
            with contextlib.redirect_stdout(out):
                dido.main(["--user", "jacob", *args], prompt=lambda _msg: typed)
        finally:
            os.environ.pop("FROZEN_PASS", None)
        return out.getvalue()

    def test_list_run_undo(self):
        plan = self.d.request([{"action": "file.write", "args": {"path": "hi.txt", "text": "hi"}}])
        self.assertIn(plan["id"], self.dido("list"))
        out = self.dido("run", plan["id"])
        self.assertIn("kernel access", out)
        self.assertTrue((self.root / "hi.txt").exists())
        self.assertIn("Undid", self.dido("undo"))
        self.assertFalse((self.root / "hi.txt").exists())
        self.assertIn("undone", self.dido("log"))

    def test_run_ignores_frozen_pass(self):
        plan = self.d.request([{"action": "file.write", "args": {"path": "hi.txt", "text": "hi"}}])
        with self.assertRaises(SystemExit):
            self.dido("run", plan["id"], typed="")  # FROZEN_PASS is set, but nobody typed
        self.assertFalse((self.root / "hi.txt").exists())

    def test_do_and_enter_means_not_now(self):
        out = self.dido("do", "file.write", "path=n.txt", "text=one\\ntwo", typed="")
        self.assertIn("Not run", out)
        self.assertFalse((self.root / "n.txt").exists())
        self.dido("do", "file.write", "path=n.txt", "text=one\\ntwo")
        self.assertEqual((self.root / "n.txt").read_text(), "one\ntwo")

    def test_deny(self):
        plan = self.d.request([{"action": "folder.make", "args": {"path": "f"}}])
        self.assertIn("Said no", self.dido("deny", plan["id"]))
        self.assertIn("Nothing is waiting", self.dido("list"))


class ServerTests(Base):
    def setUp(self):
        super().setUp()
        from frozen_ai.server import serve
        self.model, url, _ = act_model()
        self.srv = serve(Router(Backend(url)), port=0)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"

    def tearDown(self):
        self.srv.shutdown()
        self.model.shutdown()
        super().tearDown()

    def post(self, path, body):
        req = urllib.request.Request(self.base + path, data=json.dumps(body).encode(), method="POST",
                                     headers={"X-Frozen-User": "jacob", "X-Frozen-Passphrase": PW})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_chat_then_approve(self):
        code, out = self.post("/v1/chat/completions", {"messages": [{"role": "user", "content": "make my list"}], "frozen_act": True})
        self.assertEqual(code, 200)
        rid = out["frozen"]["dino"]["id"]
        self.assertEqual(self.post("/v1/dino/run", {"id": rid})[0], 401)  # headers alone don't approve
        self.assertEqual(self.post("/v1/dino/run", {"id": rid, "dido_passphrase": "nope"})[0], 400)
        self.assertEqual(self.post("/v1/dino/run", {"id": rid, "dido_passphrase": PW, "hash": "wrong"})[0], 400)
        code, r = self.post("/v1/dino/run", {"id": rid, "dido_passphrase": PW, "only": [1], "hash": out["frozen"]["dino"]["hash"]})
        self.assertEqual(code, 200, r)
        self.assertTrue((self.root / "lists/shop.txt").exists())
        self.assertEqual(self.post("/v1/dino/undo", {})[1]["back"], 1)
        self.assertFalse((self.root / "lists/shop.txt").exists())

    def test_chat_without_act(self):
        code, out = self.post("/v1/chat/completions", {"messages": [{"role": "user", "content": "make my list"}]})
        self.assertNotIn("dino", out["frozen"])
        self.assertEqual(self.post("/v1/dino/pending", {})[1]["pending"], [])


class AppTests(Base):
    def test_app_calls(self):
        from frozen_ai import app as A
        model, url, _ = act_model()
        try:
            app = A.App(home=Path(self.tmp.name), local_url=url)
            app.unlock("jacob", PW)
            self.assertFalse(app.status()["act"])
            self.assertNotIn("dino", app.chat("make my list", on_token=lambda t: None))
            self.assertTrue(app.set_act(True)["act"])
            fin = app.chat("make my list", on_token=lambda t: None)
            rid = fin["dino"]["id"]
            self.assertEqual([s["n"] for s in fin["dino"]["steps"]], [1, 2])
            with self.assertRaises(D.ActError):
                app.dido_run(rid, "wrong")
            r = app.dido_run(rid, PW, [2], fin["dino"]["hash"])
            self.assertEqual(r["undo_hours"], 24)
            self.assertIn("Remember: Jacob shops on Fridays", r["done"])
            self.assertEqual(app.dido_undo(r["run"])["back"], 1)
            app.stop()
        finally:
            model.shutdown()


if __name__ == "__main__":
    unittest.main()

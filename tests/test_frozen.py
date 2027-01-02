import base64
import io
import json
import os
import random
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

TMP = tempfile.mkdtemp(prefix="frozen-test-")
os.environ["FROZEN_HOME"] = TMP

from frozen_ai import wave as W  # noqa: E402
from frozen_ai import vault as V  # noqa: E402
from frozen_ai.backend import Backend  # noqa: E402
from frozen_ai.engine import Engine  # noqa: E402
from frozen_ai.router import Router  # noqa: E402
from frozen_ai import tiers  # noqa: E402

V.SCRYPT_N = 2 ** 12  # keep tests quick


def fake_model(name):
    """A stand-in OpenAI-compatible server that streams a reply word by word
    and echoes whether the system prompt carried the user's notes."""
    seen = []

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            self.send_response(200); self.end_headers(); self.wfile.write(b'{"data":[]}')

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append(body)
            sys = body["messages"][0]["content"]
            reply = f"{name} here." + (" I know you like pancakes." if "pancakes" in sys else "")
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for i, w in enumerate(reply.split(" ")):
                piece = w if i == 0 else " " + w
                self.wfile.write(f"data: {json.dumps({'choices': [{'delta': {'content': piece}}]})}\n\n".encode())
            self.wfile.write(b"data: [DONE]\n\n")

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}/v1", seen


class WaveTests(unittest.TestCase):
    TOKS = ["Hello", ",", " Jacob", "!", " ❄️", " ünï", ""]

    def test_roundtrip(self):
        self.assertEqual(W.decode_tokens(W.encode_tokens(self.TOKS)), self.TOKS)

    def test_noise_gain_offset(self):
        rnd = random.Random(1)
        pcm = [0.0] * 1234 + [0.4 * v + rnd.gauss(0, 0.07) for v in W.encode_tokens(self.TOKS)]
        self.assertEqual(W.decode_tokens(pcm), self.TOKS)

    def test_fast_and_wav_file(self):
        pcm = W.encode_tokens(self.TOKS, W.FAST)
        buf = io.BytesIO(W.wav_bytes(pcm, W.FAST.rate))
        back, rate = W.read_wav(buf)
        self.assertEqual(W.decode_tokens(back, W.config_for_rate(rate, fast=True)), self.TOKS)

    def test_pure_python_path(self):
        saved = W._np
        W._np = None
        try:
            self.assertEqual(W.decode_tokens(W.encode_tokens(["hi", " there"])), ["hi", " there"])
        finally:
            W._np = saved

    def test_music_mode(self):
        self.assertGreater(len(W.music_tokens(["a", "b"])), 0)


class SealTests(unittest.TestCase):
    TOKS = ["Secret", " plan", " ❄️", ""]

    def test_passphrase_tones(self):
        from frozen_ai import seal as S
        blob = S.seal_with_passphrase(self.TOKS, "tone-pass-for-tests", n_log2=12)
        self.assertNotIn(b"Secret", blob)
        back = W.decode_bytes(W.encode_bytes(blob))
        self.assertEqual(S.open_sealed(back, passphrase="tone-pass-for-tests"), self.TOKS)
        with self.assertRaises(S.SealError):
            S.open_sealed(back, passphrase="wrong")

    def test_new_passphrase_rule_keeps_old_files_readable(self):
        from unittest.mock import patch
        from frozen_ai import seal as S
        for weak in ("short pass", "a" * 40, "abcabcabcabcabcabc"):
            with self.assertRaises(S.SealError):
                S.seal_with_passphrase(self.TOKS, weak, n_log2=12)
        with patch.object(S, "check_new_passphrase"):
            old = S.seal_with_passphrase(self.TOKS, "old pass", n_log2=12)
        self.assertEqual(S.open_sealed(old, passphrase="old pass"), self.TOKS)
        made = S.new_passphrase()
        S.check_new_passphrase(made)
        self.assertNotEqual(made, S.new_passphrase())

    def test_pq_pairing_and_channel_tones(self):
        from frozen_ai import seal as S
        a = V.Vault.create("phone", "phone-pass")
        b = V.Vault.create("pc", "pc-pass-1")
        key_a, kx = S.join(S.public_key_bytes(b.identity()))   # phone joins the PC
        key_b = S.accept(b.identity(), kx)
        self.assertEqual(key_a, key_b)
        a.add_channel("home", key_a); b.add_channel("home", key_b)
        self.assertEqual(a.data["channels"]["home"]["code"], b.data["channels"]["home"]["code"])
        k, kid = a.channel("home")
        rnd = random.Random(2)
        pcm = [0.0] * 500 + [0.5 * v + rnd.gauss(0, 0.05) for v in W.encode_bytes(S.seal_with_channel(self.TOKS, k, kid))]
        blob = W.decode_bytes(pcm)
        self.assertEqual(S.open_sealed(blob, channels=b.channel_keys()), self.TOKS)
        tampered = blob[:-1] + bytes([blob[-1] ^ 1])
        with self.assertRaises(S.SealError):
            S.open_sealed(tampered, channels=b.channel_keys())
        with self.assertRaises(S.SealError):  # a stranger's vault can't open it
            S.open_sealed(blob, channels={})

    def test_mitm_changes_code(self):
        from frozen_ai import seal as S
        b = V.Vault.create("pc2", "pc2-pass-1")
        eve = V.Vault.create("eve", "eve-pass-1")
        key_a, _ = S.join(S.public_key_bytes(eve.identity()))  # phone tricked into eve's key
        key_b, kx = S.join(S.public_key_bytes(b.identity()))
        self.assertNotEqual(S.channel_code(key_a), S.channel_code(S.accept(b.identity(), kx)))


def fake_qoin_node(network="OM-REHEARSAL"):
    """Speaks qoin-node's framing (b'QDEV' + u32 length + text) and answers status."""
    import socket, struct
    srv = socket.socket(); srv.bind(("127.0.0.1", 0)); srv.listen(4)

    def loop():
        while True:
            try:
                c, _ = srv.accept()
            except OSError:
                return
            with c:
                head = c.recv(8)
                n = struct.unpack(">I", head[4:])[0]
                cmd = c.recv(n).decode()
                reply = f"{network} {'ab' * 32} 42 {'cd' * 32} 561.54561540 9000 41" if cmd == "status" else "ERR unknown"
                c.sendall(b"QDEV" + struct.pack(">I", len(reply)) + reply.encode())
    threading.Thread(target=loop, daemon=True).start()
    return srv, srv.getsockname()[1]


class NodeTests(unittest.TestCase):
    def test_status_over_node_framing(self):
        from frozen_ai import node as N
        srv, port = fake_qoin_node()
        try:
            st = N.status(port)
            self.assertEqual((st["network"], st["next_height"], st["blocks"]), ("OM-REHEARSAL", 42, 41))
            with self.assertRaises(N.NodeError):
                N.rpc(port, "balance x")
        finally:
            srv.close()

    def test_only_test_network_and_loopback(self):
        from frozen_ai import node as N
        bins = Path(TMP) / "bins"; bins.mkdir(exist_ok=True)
        for b in ("qoin-node", "icelynx"):
            (bins / b).write_text("#!/bin/sh\n")
        N.NodeConfig(bin_dir=bins).check()
        for net in ("QOIN-RC", "QTST", "OM-SHARED"):
            with self.assertRaises(N.NodeError):
                N.NodeConfig(bin_dir=bins, network=net).check()
        with self.assertRaises(N.NodeError):
            N.NodeConfig(bin_dir=bins, viewer="0.0.0.0:8088").check()
        os.environ["QOIN_PUBLIC_ADDR"] = "0.0.0.0:47101"; os.environ["QOIN_PEERS"] = "1.2.3.4:1"
        try:
            env = N._child_env()
            self.assertNotIn("QOIN_PUBLIC_ADDR", env); self.assertNotIn("QOIN_PEERS", env)
        finally:
            del os.environ["QOIN_PUBLIC_ADDR"], os.environ["QOIN_PEERS"]
        node_cmd, viewer_cmd = N.command(N.NodeConfig(bin_dir=bins))
        self.assertEqual(node_cmd[-3:], [str(N.NodeConfig(bin_dir=bins).data_dir), "35534", "OM-REHEARSAL"])
        self.assertEqual(viewer_cmd[1:3], ["--http", "127.0.0.1:8088"])


class VaultTests(unittest.TestCase):
    def test_encrypt_teach_recall_forget(self):
        p = Path(TMP) / "v1.vault"
        v = V.Vault.create("jacob", "correct horse", path=p)
        v.teach("My favorite food is pancakes")
        v.teach("I work at Track's End")
        raw = p.read_text()
        self.assertNotIn("pancakes", raw)  # encrypted on disk
        v2 = V.Vault.open("jacob", "correct horse", path=p)
        self.assertEqual(v2.recall("what food do I like")[0]["text"], "My favorite food is pancakes")
        self.assertEqual(v2.forget("pancakes"), 1)
        with self.assertRaises(V.WrongPassphrase):
            V.Vault.open("jacob", "wrong pass", path=p)

    def test_users_are_separate(self):
        a = V.Vault.create("alice", "alicepass1")
        b = V.Vault.create("bob", "bobpass12")
        a.teach("Alice's secret is 42")
        self.assertNotEqual(a.path, b.path)
        self.assertEqual(V.Vault.open("bob", "bobpass12").recall("secret"), [])

    def test_export(self):
        v = V.Vault.create("exp", "exportpass")
        v.teach("I like snow")
        v.add_turn("user", "hi"); v.add_turn("assistant", "hello")
        out = Path(TMP) / "train.jsonl"
        self.assertEqual(v.export_training(out), 2)


class RouterEngineTests(unittest.TestCase):
    def test_learns_and_uses_memory(self):
        srv, url, seen = fake_model("tiny")
        try:
            v = V.Vault.create("eng", "engine-pass")
            eng = Engine(v, Router(Backend(url)))
            r = eng.ask("remember that I like pancakes")
            self.assertEqual(r.learned, "I like pancakes")
            r = eng.ask("hi")
            self.assertIn("pancakes", r.text)
            self.assertEqual("".join(r.tokens), r.text)
        finally:
            srv.shutdown()

    def test_hard_goes_upstream_and_falls_back(self):
        s1, local, _ = fake_model("tiny")
        s2, up, _ = fake_model("big")
        try:
            v = V.Vault.create("rt", "router-pass")
            eng = Engine(v, Router(Backend(local), Backend(up)))
            self.assertEqual(eng.ask("hi").route, "local")
            self.assertEqual(eng.ask("explain how a vault works").route, "upstream")
            s2.shutdown(); s2.server_close()
            r = eng.ask("explain it again")  # big node is off: small device answers
            self.assertEqual(r.route, "local")
        finally:
            s1.shutdown()

    def test_tiers(self):
        self.assertEqual(tiers.recommend(0.5), "relay")
        self.assertEqual(tiers.recommend(2), "nano")
        self.assertEqual(tiers.recommend(4), "small")
        self.assertEqual(tiers.recommend(16), "default")
        self.assertEqual(tiers.recommend(64), "big")


class ServerTests(unittest.TestCase):
    def test_openai_compatible_with_wave(self):
        from frozen_ai.server import serve
        srv, url, _ = fake_model("tiny")
        httpd = serve(Router(Backend(url)), "127.0.0.1", 0)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{httpd.server_address[1]}"
        try:
            def post(body, pw="server-pass"):
                req = urllib.request.Request(base + "/v1/chat/completions", data=json.dumps(body).encode(),
                                             headers={"Content-Type": "application/json", "X-Frozen-User": "srv",
                                                      "X-Frozen-Passphrase": pw})
                return json.loads(urllib.request.urlopen(req).read())
            post({"messages": [{"role": "user", "content": "remember: I like pancakes"}]})
            out = post({"messages": [{"role": "user", "content": "hey"}], "frozen_wave": "data"})
            text = out["choices"][0]["message"]["content"]
            self.assertIn("pancakes", text)
            wav = base64.b64decode(out["frozen"]["wave_wav_b64"])
            dec = urllib.request.Request(base + "/v1/wave/decode", data=wav)
            self.assertEqual(json.loads(urllib.request.urlopen(dec).read())["text"], text)
            # sealed tones through the API
            from frozen_ai import seal as S
            v = V.Vault.open("srv", "server-pass")
            key, kx = S.join(S.public_key_bytes(V.Vault.create("srvpeer", "peer-pass-1").identity()))
            v.add_channel("peer", key)
            sealed = post({"messages": [{"role": "user", "content": "hey"}], "frozen_wave": "sealed",
                           "frozen_channel": "peer"})
            wav = base64.b64decode(sealed["frozen"]["wave_wav_b64"])
            self.assertTrue(S.is_sealed(W.decode_bytes(W.read_wav(io.BytesIO(wav))[0])))
            dec = urllib.request.Request(base + "/v1/wave/decode", data=wav,
                                         headers={"X-Frozen-User": "srv", "X-Frozen-Passphrase": "server-pass"})
            got = json.loads(urllib.request.urlopen(dec).read())
            self.assertTrue(got["sealed"])
            self.assertEqual(got["text"], sealed["choices"][0]["message"]["content"])
            with self.assertRaises(urllib.error.HTTPError) as e:
                post({"messages": [{"role": "user", "content": "hey"}]}, pw="not-the-pass")
            self.assertEqual(e.exception.code, 403)
        finally:
            httpd.shutdown(); srv.shutdown()


if __name__ == "__main__":
    unittest.main()

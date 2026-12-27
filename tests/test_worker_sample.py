"""Actual loopback HTTP backend/worker integration, using synthetic fixtures only."""
from __future__ import annotations
import hashlib
import http.client
import json
import os
import subprocess
import socket
import sys
import tempfile
import threading
import time
import unittest
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from frozen_ai.backend import Backend
from frozen_ai.router import Router
from frozen_ai.server import serve
from frozen_ai.worker import WorkerIdentity, verify_manifest, verify_receipt
from frozen_ai import worker_sample as WS

NONCE = "0123456789abcdef0123456789abcdef"
MODEL = "fixture-public-model"
DIGEST = "a" * 64
PROMPT = "Repeat exactly the following string, without quotes or spaces:\n" + NONCE
BODY = json.dumps({"nonce": NONCE}).encode()


@contextmanager
def running(httpd):
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield httpd.server_address[1]
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=3)


class ModelFixture(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        obj = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.calls.append((self.path, obj, dict(self.headers)))
        self.server.started.set()
        mode = self.server.mode
        self.send_response(200 if mode != "redirect" else 302)
        if mode == "redirect":
            self.send_header("Location", "/should-not-follow")
        else:
            self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        if mode == "redirect":
            return
        try:
            if mode == "slow":
                # Trickling below idle timeout should still meet wall deadline.
                for _ in range(40):
                    self.wfile.write(b": keepalive\n")
                    self.wfile.flush()
                    time.sleep(.03)
                return
            code = obj["messages"][0]["content"].rsplit("\n", 1)[-1]
            chunks = [code[:16], code[16:]] if mode == "exact" else ["wrong"] if mode == "mismatch" else [code]
            for piece in chunks:
                packet = {"choices": [{"index": 0, "delta": {"content": piece}, "finish_reason": None}]}
                self.wfile.write(b"data: "+json.dumps(packet).encode()+b"\n\n")
            if mode == "oversized":
                self.wfile.write(b"data: " + b"x" * 5000 + b"\n\n")
            elif mode != "nodone":
                self.wfile.write(b"data: [DONE]\n\n")
        except (OSError, BrokenPipeError):
            pass

    def do_GET(self):
        self.server.calls.append((self.path, {}, dict(self.headers)))
        self.send_error(500)


def make_backend_fixture(mode="exact"):
    model = ThreadingHTTPServer(("127.0.0.1", 0), ModelFixture)
    model.calls = []
    model.mode = mode
    model.started = threading.Event()
    return model


def request(port, body=None, path=WS.SAMPLE_PATH, headers=None, method="POST"):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
    try:
        conn.request(method, path, body=body, headers=headers if headers is not None else {
            "Content-Type": "application/json"
        })
        with conn.getresponse() as response:
            return response.status, json.loads(response.read())
    finally:
        conn.close()


class WorkerSampleTests(unittest.TestCase):
    @contextmanager
    def setup_worker(self, mode="exact"):
        fixture = make_backend_fixture(mode)
        with running(fixture) as model_port, tempfile.TemporaryDirectory() as td, patch.dict(os.environ, {"FROZEN_HOME": td}):
            backend = Backend(f"http://127.0.0.1:{model_port}/v1", model=MODEL)
            router = Router(backend)
            w = WorkerIdentity.generate()
            # No construction of the vault cache and no chat/memory path.
            with patch("frozen_ai.server.VaultCache", side_effect=AssertionError("vault cache not allowed")), \
                 patch("frozen_ai.server.Engine", side_effect=AssertionError("private engine not allowed")), \
                 patch("frozen_ai.vault.Vault.open_or_create", side_effect=AssertionError("vault not allowed")):
                httpd = serve(router, port=0, model_name=MODEL, worker=w,
                              model_sha256=DIGEST, worker_sample=True)
                with running(httpd) as worker_port:
                    yield worker_port, fixture, w
            self.assertEqual(list(Path(td).iterdir()), [], "sample did not persist to vault or disk")

    def test_exact_request_end_to_end_and_no_private_paths(self):
        with self.setup_worker() as (port, fixture, worker), patch.dict(os.environ, {"http_proxy":"http://127.0.0.1:1", "no_proxy":""}):
            status, result = request(port, BODY)
            self.assertEqual(status, 200)
            self.assertEqual(set(result), {"receipt"})
            receipt = result["receipt"]
            self.assertTrue(verify_receipt(receipt, expected_pubkey=worker.pubkey_hex))
            self.assertEqual(receipt["request_id"], NONCE)
            self.assertEqual(receipt["prompt_sha256"], hashlib.sha256(PROMPT.encode()).hexdigest())
            self.assertEqual(receipt["output_sha256"], hashlib.sha256(NONCE.encode()).hexdigest())
            self.assertEqual(receipt["output_tokens"], 2)
            self.assertEqual(receipt["model_name"], MODEL)
            self.assertEqual(receipt["model_sha256"], DIGEST)
            self.assertEqual(receipt["proof_level"], "self_attested")
            self.assertNotIn(PROMPT, json.dumps(result))
            self.assertEqual(len(fixture.calls), 1)
            path, obj, headers = fixture.calls[0]
            self.assertEqual(path, "/v1/chat/completions")
            self.assertEqual(obj, {"model":MODEL, "messages":[{"role":"user","content":PROMPT}],
                                   "stream":True, "temperature":0, "max_tokens":64})
            self.assertNotIn("X-Frozen-User", headers)
            for private_route in ["/v1/chat/completions", "/v1/wave/decode"]:
                self.assertEqual(request(port, BODY, path=private_route)[0], 404)
            self.assertEqual(request(port, BODY, headers={"Content-Type":"application/json", "X-Frozen-Passphrase":"fixture-password"})[0],400)
            # Gateway is solely responsible for challenge TTL and one-time use:
            # worker remains stateless and re-sampling gives a separate receipt.
            status, result2 = request(port, BODY)
            self.assertEqual(status, 200)
            self.assertEqual(result2["receipt"]["request_id"], NONCE)
            self.assertNotEqual(receipt["receipt_id"], result2["receipt"]["receipt_id"])
            self.assertEqual(len(fixture.calls), 2)

    def test_manifest_key_model_match(self):
        with self.setup_worker() as (port, fixture, worker):
            status, manifest = request(port, method="GET", path="/v1/worker/manifest")
            self.assertEqual(status, 200)
            self.assertTrue(verify_manifest(manifest, expected_pubkey=worker.pubkey_hex))
            self.assertEqual(manifest["endpoint"], f"http://127.0.0.1:{port}")
            self.assertEqual(manifest["model_sha256"], DIGEST)
            self.assertFalse(fixture.calls)

    def test_exact_challenge_schema(self):
        with self.setup_worker() as (port, fixture, _):
            invalid = [b"{}", b"null", b"[]", b"bad json", b"\xff", b'{"nonce":1}',
                       json.dumps({"nonce":NONCE, "prompt":"arbitrary"}).encode(),
                       json.dumps({"nonce":NONCE.upper()}).encode(),
                       json.dumps({"nonce":NONCE[:-1]}).encode(),
                       json.dumps({"nonce":NONCE+"\n"}).encode(),
                       ('{"nonce":"%s","nonce":"%s"}'%(NONCE,NONCE)).encode()]
            for raw in invalid:
                with self.subTest(raw=raw):
                    status, body = request(port, raw)
                    self.assertEqual(status, 400)
                    self.assertNotIn("receipt", body)
            self.assertEqual(request(port, BODY, headers={"Content-Type":"text/plain"})[0],415)
            self.assertEqual(request(port, b" " * 129)[0],413)
            self.assertFalse(fixture.calls)

    def test_refuses_without_both_opt_ins(self):
        backend = Backend("http://127.0.0.1:1/v1", model=MODEL)
        router = Router(backend)
        with running(serve(router, port=0, model_name=MODEL)) as no_worker:
            self.assertEqual(request(no_worker, BODY)[0],404)
        with running(serve(router, port=0, model_name=MODEL, worker=WorkerIdentity.generate(), model_sha256=DIGEST)) as no_sample:
            self.assertEqual(request(no_sample, BODY)[0],404)
        with self.assertRaises(ValueError):
            serve(router, port=0, worker_sample=True)
        with self.assertRaises(ValueError):
            serve(router, host="0.0.0.0", port=0, worker=WorkerIdentity.generate(), model_sha256=DIGEST, worker_sample=True)
        with self.assertRaises(ValueError):
            serve(router, port=0, model_name="different-model", worker=WorkerIdentity.generate(), model_sha256=DIGEST, worker_sample=True)
        with self.assertRaises(ValueError):
            serve(Router(Backend("http://127.0.0.1:1/v1", model=MODEL), upstream=backend), port=0, model_name=MODEL,
                  worker=WorkerIdentity.generate(), model_sha256=DIGEST, worker_sample=True)

    def test_backend_error_never_signed(self):
        for mode, expected in [("mismatch",422), ("nodone",502), ("oversized",502), ("redirect",502)]:
            with self.subTest(mode=mode), self.setup_worker(mode) as (port, fixture, _):
                status, result = request(port, BODY)
                self.assertEqual(status, expected)
                self.assertNotIn("receipt", result)
                self.assertEqual(len(fixture.calls),1)
                self.assertNotIn("wrong", json.dumps(result))

    def test_wall_deadline_even_with_keepalive_and_busy_refused(self):
        with self.setup_worker("slow") as (port, fixture, _), patch.object(WS,"MAX_SAMPLE_SECONDS",.25):
            result = []
            t = threading.Thread(target=lambda: result.append(request(port, BODY)))
            start = time.monotonic()
            t.start()
            self.assertTrue(fixture.started.wait(timeout=1))
            self.assertEqual(request(port, BODY)[0],429)
            t.join(timeout=2)
            self.assertFalse(t.is_alive())
            self.assertEqual(result[0][0],504)
            self.assertLess(time.monotonic()-start,1.5)
            self.assertEqual(len(fixture.calls),1)

    def test_cli_flag_launches_sample_listener_with_pinned_fixture(self):
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            model_file = home / "fixture.gguf"
            model_file.write_bytes(b"disposable fixture for CLI pinning")
            env = {**os.environ,"FROZEN_HOME":td}
            env.pop("FROZEN_UPSTREAM",None)
            cli = [sys.executable,"-m","frozen_ai.cli"]
            subprocess.run(cli+["pin",str(model_file)], env=env, capture_output=True, check=True, timeout=10)
            with socket.socket() as s:
                s.bind(("127.0.0.1",0))
                port=s.getsockname()[1]
            with running(make_backend_fixture()) as model_port:
                args = cli+["serve","--worker-sample","--model-file",str(model_file),"--model-name",MODEL,
                            "--local",f"http://127.0.0.1:{model_port}/v1","--port",str(port)]
                rejected = subprocess.run(args, env=env, capture_output=True, timeout=10)
                self.assertNotEqual(rejected.returncode,0)
                self.assertFalse((home/"worker_key.pem").exists())
                proc = subprocess.Popen(args+["--worker"],env=env,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE)
                try:
                    for _ in range(50):
                        if proc.poll() is not None:
                            self.fail(proc.stderr.read().decode())
                        try:
                            status, result=request(port, BODY)
                            break
                        except OSError:
                            time.sleep(.1)
                    else:
                        self.fail("sample CLI failed to listen")
                    self.assertEqual(status,200)
                    self.assertEqual(result["receipt"]["model_sha256"],hashlib.sha256(model_file.read_bytes()).hexdigest())
                    self.assertTrue(verify_receipt(result["receipt"]))
                    self.assertFalse((home/"vaults").exists())
                finally:
                    proc.terminate()
                    try:
                        proc.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait()
                    proc.stderr.close()


if __name__ == "__main__":
    unittest.main()

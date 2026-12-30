import tempfile
import json
import os
import socket
import subprocess
import sys
import time
import threading
import urllib.request
import urllib.error
from unittest.mock import patch
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import unittest
from pathlib import Path

from frozen_ai.node import NodeError
from frozen_ai.backend import Backend, BackendError
from frozen_ai.router import Router
from frozen_ai.server import serve
from frozen_ai import vault as V
from frozen_ai.worker import (
    WorkerIdentity,
    build_manifest,
    sign_receipt,
    verify_manifest,
    verify_receipt,
)


class WorkerTests(unittest.TestCase):
    def test_identity_persist_and_reload(self):
        with tempfile.TemporaryDirectory() as td:
            key_path = Path(td) / "worker_key.pem"
            w1 = WorkerIdentity.load_or_create(key_path)
            w2 = WorkerIdentity.load_or_create(key_path)
            self.assertEqual(w1.worker_id, w2.worker_id)
            self.assertEqual(w1.pubkey_hex, w2.pubkey_hex)

    def test_manifest_sign_verify_and_tamper(self):
        w = WorkerIdentity.generate()
        m = build_manifest(
            w,
            endpoint="https://node1.finux.tech",
            model_name="Qwen3.5-9B",
            model_sha256="a" * 64,
            tier="public",
            node_tip="deadbeef",
            price_qoin_per_1k_tokens=0.25,
        )
        self.assertTrue(verify_manifest(m))

        tampered = m.to_dict()
        tampered["model_sha256"] = "b" * 64
        self.assertFalse(verify_manifest(tampered))

    def test_manifest_refuses_live_network(self):
        w = WorkerIdentity.generate()
        with self.assertRaises(NodeError):
            build_manifest(
                w,
                endpoint="https://node1.finux.tech",
                model_name="Qwen3.5-9B",
                model_sha256="a" * 64,
                network="QOIN-RC",
            )

    def test_receipt_sign_verify_and_tamper(self):
        w = WorkerIdentity.generate()
        r = sign_receipt(
            w,
            request_id="chatcmpl-1234",
            model_name="Qwen3.5-9B",
            model_sha256="c" * 64,
            prompt_text="secret prompt never stored in receipt",
            output_text="secret reply never stored in receipt",
            input_tokens=12,
            output_tokens=48,
        )
        d = r.to_dict()
        self.assertNotIn("secret prompt", str(d))
        self.assertNotIn("secret reply", str(d))
        self.assertTrue(verify_receipt(d))

        tampered = dict(d)
        tampered["output_tokens"] = 99999
        self.assertFalse(verify_receipt(tampered))

    def test_key_is_private_and_concurrent_first_use_preserves_identity(self):
        with tempfile.TemporaryDirectory() as td:
            key = Path(td) / "worker_key.pem"
            with ThreadPoolExecutor(max_workers=8) as pool:
                ids = list(pool.map(lambda _: WorkerIdentity.load_or_create(key).worker_id, range(32)))
            self.assertEqual(len(set(ids)), 1)
            if os.name == "posix":
                self.assertEqual(key.stat().st_mode & 0o777, 0o600)
                key.chmod(0o644)
                with self.assertRaises(ValueError):
                    WorkerIdentity.load_or_create(key)

    def test_untrusted_malformed_and_cross_domain_signatures_fail(self):
        w = WorkerIdentity.generate()
        m = build_manifest(w, endpoint="http://127.0.0.1:8723", model_name="model",
                           model_sha256="c" * 64).to_dict()
        self.assertFalse(verify_manifest(m, expected_pubkey=WorkerIdentity.generate().pubkey_hex))
        self.assertFalse(verify_receipt(m))
        for bad in [None, {}, {"pubkey_hex": "nothex"}, {**m, "network": ["OM-REHEARSAL"]},
                    {**m, "endpoint": {}}, {**m, "signature": []}, {**m, "pubkey_hex": "nothex"}]:
            self.assertFalse(verify_manifest(bad))
        for field, val in [("network", "QOIN-RC"), ("model_sha256", "short"),
                           ("tier", "confidential_enclave"), ("price_qoin_per_1k_tokens", float("nan"))]:
            body = {**m, field: val}
            body.pop("signature")
            if field == "price_qoin_per_1k_tokens":
                with self.assertRaises(ValueError):
                    w.sign(body)
            else:
                body["signature"] = w.sign(body)
                self.assertFalse(verify_manifest(body))
        with self.assertRaises(NodeError):
            sign_receipt(w, request_id="q", model_name="model", model_sha256="c" * 64,
                         prompt_text="p", output_text="r", input_tokens=1, output_tokens=1,
                         network="QOIN-RC")

    def test_worker_http_api(self):
        w = WorkerIdentity.generate()
        # Stand-in backend is local and yields fixture-only pieces.
        class FixtureBackend(Backend):
            def stream_chat(self, messages, **kw):
                yield "fixture"
                yield " reply"
        router = Router(FixtureBackend("http://127.0.0.1:8080/v1"))
        with tempfile.TemporaryDirectory() as td, patch.dict(os.environ, {"FROZEN_HOME": td}), patch.object(V, "SCRYPT_N", 2**12):
            httpd = serve(router, port=0, model_name="fixture-model", worker=w, model_sha256="a"*64)
            thread = threading.Thread(target=httpd.serve_forever, daemon=True)
            thread.start()
            base = f"http://127.0.0.1:{httpd.server_address[1]}"
            def get(path):
                with urllib.request.urlopen(base + path) as r:
                    return json.load(r)
            def post(opts, pw="fixture-pass"):
                req = urllib.request.Request(base+"/v1/chat/completions",
                    data=json.dumps({"messages":[{"role":"user","content":"fixture prompt"}], **opts}).encode(),
                    headers={"Content-Type":"application/json","X-Frozen-User":"fixture","X-Frozen-Passphrase":pw})
                with urllib.request.urlopen(req) as r:
                    return json.load(r)
            try:
                manifest = get("/v1/worker/manifest")
                self.assertTrue(verify_manifest(manifest, expected_pubkey=w.pubkey_hex))
                self.assertEqual(manifest["endpoint"], base)
                self.assertNotIn("receipt", post({})["frozen"])
                response = post({"frozen_receipt": True})
                receipt = response["frozen"]["receipt"]
                self.assertTrue(verify_receipt(receipt, expected_pubkey=w.pubkey_hex))
                self.assertEqual(receipt["request_id"], response["id"])
                self.assertEqual(receipt["model_sha256"], manifest["model_sha256"])
                self.assertEqual(receipt["output_tokens"], 2)
                self.assertNotIn("fixture prompt", str(receipt))
                self.assertNotIn("fixture reply", str(receipt))
                with self.assertRaises(urllib.error.HTTPError) as e:
                    post({"frozen_receipt":True}, pw="wrong-fixture")
                self.assertEqual(e.exception.code, 403)
            finally:
                httpd.shutdown()
                httpd.server_close()
                thread.join(timeout=3)
        with self.assertRaises(ValueError):
            serve(router, "0.0.0.0", port=0, worker=w, model_sha256="a"*64)
        with self.assertRaises(ValueError):
            serve(Router(FixtureBackend("http://example.invalid/v1")), port=0,
                  worker=w, model_sha256="a"*64)
        with self.assertRaises(ValueError):
            serve(Router(FixtureBackend("http://127.0.0.1/v1"), FixtureBackend("http://127.0.0.1/v1")),
                  port=0, worker=w, model_sha256="a"*64)

    def test_worker_disables_proxy_and_redirect(self):
        seen = []
        class RedirectBackend(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass
            def do_POST(self):
                seen.append(self.path)
                self.send_response(302)
                self.send_header("Location", "/redirect-target")
                self.end_headers()
            def do_GET(self):
                seen.append(self.path)
                self.send_response(200)
                self.end_headers()
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), RedirectBackend)
        worker_thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        worker_thread.start()
        try:
            backend = Backend(f"http://127.0.0.1:{httpd.server_address[1]}/v1")
            backend.restrict_to_loopback()
            with patch.dict(os.environ, {"http_proxy":"http://127.0.0.1:1", "no_proxy":""}):
                with self.assertRaises(BackendError):
                    backend.chat([{"role":"user","content":"disposable fixture"}])
            self.assertEqual(seen, ["/v1/chat/completions"])
        finally:
            httpd.shutdown()
            httpd.server_close()
            worker_thread.join(timeout=3)

    def test_cli_launch_requires_and_verifies_pin(self):
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            model = home / "fixture.gguf"
            model.write_bytes(b"disposable model-file fixture")
            env = {**os.environ, "FROZEN_HOME": td}
            env.pop("FROZEN_UPSTREAM", None)
            cli = [sys.executable, "-m", "frozen_ai.cli"]
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
            serve_cmd = cli + ["serve", "--worker", "--model-file", str(model), "--model-name",
                               "fixture-model", "--local", "http://127.0.0.1:8080/v1", "--port", str(port)]
            rejected = subprocess.run(serve_cmd, env=env, capture_output=True, text=True, timeout=10)
            self.assertNotEqual(rejected.returncode, 0)
            self.assertIn("not pinned", rejected.stderr)
            self.assertFalse((home/"worker_key.pem").exists())
            pinned = subprocess.run(cli + ["pin", str(model)], env=env, capture_output=True, text=True, check=True, timeout=10)
            proc = subprocess.Popen(serve_cmd, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
            try:
                manifest = None
                for _ in range(50):
                    if proc.poll() is not None:
                        self.fail(f"CLI exited: {proc.stderr.read().decode()}")
                    try:
                        with urllib.request.urlopen(f"http://127.0.0.1:{port}/v1/worker/manifest", timeout=.2) as r:
                            manifest = json.load(r)
                        break
                    except (OSError, urllib.error.URLError):
                        time.sleep(.1)
                self.assertIsNotNone(manifest)
                self.assertEqual(manifest["model_sha256"], pinned.stdout.strip())
                self.assertTrue(verify_manifest(manifest))
            finally:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
                proc.stderr.close()
            model.write_bytes(b"changed fixture")
            rejected = subprocess.run(serve_cmd, env=env, capture_output=True, text=True, timeout=10)
            self.assertNotEqual(rejected.returncode, 0)
            self.assertIn("MISMATCH", rejected.stderr)


if __name__ == "__main__":
    unittest.main()

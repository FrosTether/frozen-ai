"""Read-only QDEV status binding and sample-only worker integration."""
from __future__ import annotations

import hashlib
import os
import select
import socket
import socketserver
import struct
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from frozen_ai import worker_node as WN
from frozen_ai.backend import Backend
from frozen_ai.router import Router
from frozen_ai.server import serve
from frozen_ai.worker import WorkerIdentity, verify_manifest, verify_receipt

try:
    from test_worker_sample import BODY, DIGEST, MODEL, NONCE, PROMPT, make_backend_fixture, request, running
except ImportError:
    from tests.test_worker_sample import BODY, DIGEST, MODEL, NONCE, PROMPT, make_backend_fixture, request, running

NETWORK_ID = "51f0fe8daeb58d7b664a95bb287f79a7e9476bb2d11a80ac19f491773a4809ed"
TIP_A = "a" * 64
TIP_B = "b" * 64


def status_line(tip=TIP_A, height="1", issued="13.37013370", work="123", blocks="2",
                network="OM-REHEARSAL", ident=NETWORK_ID):
    return " ".join((network, ident, height, tip, issued, work, blocks)).encode("ascii")


def empty_line():
    return status_line(tip=NETWORK_ID, height="0", issued="0.00000000", work="0", blocks="0")


def recv_exact(sock, n):
    out = b""
    while len(out) < n:
        got = sock.recv(n - len(out))
        if not got:
            raise EOFError
        out += got
    return out


class StatusFixture(socketserver.BaseRequestHandler):
    def handle(self):
        self.request.settimeout(2)
        try:
            header = recv_exact(self.request, 8)
            n = struct.unpack(">I", header[4:])[0]
            if n > 100:
                return
            cmd = recv_exact(self.request, n)
            self.server.requests.append((header, cmd))
            mode = self.server.mode
            if mode == "bad_magic":
                frame = b"NOPE" + struct.pack(">I", len(self.server.raw))
            elif mode == "oversize":
                frame = b"QDEV" + struct.pack(">I", WN.MAX_STATUS_BYTES + 1)
            elif mode == "truncated":
                frame = b"QDEV" + struct.pack(">I", len(self.server.raw)+1)
            elif mode == "empty":
                frame = b"QDEV" + struct.pack(">I", 0)
            else:
                frame = b"QDEV" + struct.pack(">I", len(self.server.raw))
            if mode == "slow":
                # Continuous bytes must not extend the total deadline.
                for byte in frame + self.server.raw:
                    self.request.sendall(bytes([byte]))
                    time.sleep(.04)
            elif mode == "oversize" or mode == "empty":
                self.request.sendall(frame)
            else:
                self.request.sendall(frame + self.server.raw)
        except (OSError, EOFError):
            pass


def make_status_fixture(raw=None, mode="ok"):
    class FixtureServer(socketserver.ThreadingTCPServer):
        daemon_threads = True
    server = FixtureServer(("127.0.0.1", 0), StatusFixture)
    server.requests = []
    server.raw = raw if raw is not None else status_line()
    server.mode = mode
    return server


class WorkerNodeTests(unittest.TestCase):
    def test_network_constant_is_current_rehearsal_v3(self):
        # Independent SHA3 derivation from qoin-primitives source domains,
        # with the actual canonical OM.WAV digest.
        mainnet = hashlib.sha3_256(b"QOIN/mainnet/WAVEnote-v2/1337013370/3300000008241991/596364/758379/1000000/73/300/172800/0101").digest()
        om = hashlib.sha3_256(b"QOIN/OM/anchor/v2/shared-20-80-12" + mainnet +
            bytes.fromhex("a058a5804aa28ecacf61ddd1afbbc66aaaca1721de2dd817eb14c5425dc1c6a1")).digest()
        expected = hashlib.sha3_256(b"QOIN/OM-REHEARSAL/v3-fair-launch/zero-value/sine-window-288" + om).hexdigest()
        self.assertEqual(expected, NETWORK_ID)
        self.assertEqual(WN.OM_REHEARSAL_NETWORK_ID, expected)

    def test_strict_seven_fields_and_coherence(self):
        empty = WN.parse_status(empty_line())
        self.assertEqual((empty.tip, empty.next_height, empty.issued_atoms, empty.chainwork, empty.blocks),
                         (NETWORK_ID, 0, 0, 0, 0))
        got = WN.parse_status(status_line())
        self.assertEqual((got.tip, got.next_height, got.issued_atoms, got.chainwork, got.blocks),
                         (TIP_A, 1, 1337013370, 123, 2))
        bad = [
            b"", b"ERR nope", b"\xff", status_line()+b"\n", status_line()+b" ", b" "+status_line(),
            status_line().replace(b" ", b"\t"), status_line().replace(b" ", b"  ", 1),
            status_line()+b" extra", b"X"*257, status_line(network="QOIN-RC"),
            status_line(network="QTST"), status_line(ident="f"*64), status_line(ident=NETWORK_ID.upper()),
            status_line(tip=""), status_line(tip="A"*64), status_line(tip="g"*64),
            status_line(tip="0"*64), status_line(tip=NETWORK_ID), status_line(tip="a"*63),
            status_line(height="01"), status_line(height="-1"), status_line(height="18446744073709551616"),
            status_line(height="5", blocks="4"), status_line(work="0"), status_line(work="+1"),
            status_line(work="18446744073709551616"), status_line(blocks="1e2"),
            status_line(blocks="18446744073709551616"), status_line(issued="13.3701337"),
            status_line(issued="13.370133700"), status_line(issued="1e2"), status_line(issued="-1.00000000"),
            status_line(issued="00.00000000"), status_line(issued="184467440737.09551616"),
            status_line(height="0"), status_line(height="0", tip=NETWORK_ID, issued="0.00000000", work="1", blocks="0"),
            status_line(height="0", tip=NETWORK_ID, issued="1.00000000", work="0", blocks="0"),
            status_line(height="0", tip=NETWORK_ID, issued="0.00000000", work="0", blocks="1")
        ]
        for raw in bad:
            with self.subTest(raw=raw):
                with self.assertRaises(WN.NodeStatusError):
                    WN.parse_status(raw)

    def test_qdev_loopback_status_request_has_no_mutation(self):
        fixture = make_status_fixture()
        with running(fixture) as port:
            self.assertEqual(WN.observe_status(port).tip, TIP_A)
        self.assertEqual(fixture.requests, [(b"QDEV"+struct.pack(">I",6), b"status")])

    def test_denies_bad_protocol_frames_and_timeout(self):
        for mode in ["bad_magic", "oversize", "truncated", "empty"]:
            fixture = make_status_fixture(mode=mode)
            with self.subTest(mode=mode), running(fixture) as port:
                with self.assertRaises(WN.NodeStatusError):
                    WN.observe_status(port)
        fixture = make_status_fixture(mode="slow")
        with running(fixture) as port, patch.object(WN, "STATUS_TIMEOUT_SECONDS", .16):
            start = time.monotonic()
            with self.assertRaises(WN.NodeStatusError):
                WN.observe_status(port)
            self.assertLess(time.monotonic()-start, .6)
        for port in [0, -1, 65536, True, "35534", None]:
            with self.assertRaises(ValueError):
                WN.observe_status(port)

    @contextmanager
    def worker(self, node_port):
        fixture = make_backend_fixture()
        with running(fixture) as model_port, tempfile.TemporaryDirectory() as td, patch.dict(os.environ, {"FROZEN_HOME":td}):
            router = Router(Backend(f"http://127.0.0.1:{model_port}/v1", model=MODEL))
            key = WorkerIdentity.generate()
            with patch("frozen_ai.server.VaultCache", side_effect=AssertionError("no vault cache")), \
                 patch("frozen_ai.server.Engine", side_effect=AssertionError("no private engine")), \
                 patch("frozen_ai.vault.Vault.open_or_create", side_effect=AssertionError("no vault")):
                http = serve(router, port=0, model_name=MODEL, worker=key, model_sha256=DIGEST,
                             worker_sample=True, worker_node_port=node_port)
                with running(http) as port:
                    yield port, key, fixture
            self.assertEqual(list(Path(td).iterdir()), [])

    def test_manifest_and_receipt_sign_fresh_tip_only(self):
        node = make_status_fixture()
        with running(node) as np, self.worker(np) as (wp, key, model):
            status, manifest = request(wp, method="GET", path="/v1/worker/manifest")
            self.assertEqual(status, 200)
            self.assertTrue(verify_manifest(manifest, expected_pubkey=key.pubkey_hex))
            self.assertEqual(manifest["node_tip"], TIP_A)
            self.assertEqual(manifest["network"], "OM-REHEARSAL")
            self.assertFalse(model.calls)
            node.raw = status_line(tip=TIP_B, height="2", blocks="3")
            status, result = request(wp, BODY)
            self.assertEqual(status, 200)
            receipt = result["receipt"]
            self.assertTrue(verify_receipt(receipt, expected_pubkey=key.pubkey_hex))
            self.assertFalse(verify_receipt({**receipt, "node_tip": TIP_A}, expected_pubkey=key.pubkey_hex))
            self.assertEqual(receipt["node_tip"], TIP_B)
            self.assertEqual(receipt["request_id"], NONCE)
            self.assertEqual(receipt["prompt_sha256"], hashlib.sha256(PROMPT.encode()).hexdigest())
            self.assertEqual(receipt["output_sha256"], hashlib.sha256(NONCE.encode()).hexdigest())
            self.assertEqual(receipt["network"], "OM-REHEARSAL")
            self.assertEqual(len(model.calls), 1)
            self.assertEqual([r[1] for r in node.requests], [b"status", b"status"])
            # A later wrong-network reply cannot reuse cached good status.
            node.raw = status_line(network="QOIN-RC")
            status, bad = request(wp, method="GET", path="/v1/worker/manifest")
            self.assertEqual(status, 503)
            self.assertEqual(set(bad), {"error"})
            status, bad = request(wp, BODY)
            self.assertEqual(status, 503)
            self.assertEqual(set(bad), {"error"})
            self.assertEqual([r[1] for r in node.requests], [b"status"]*4)

    def test_no_node_config_remains_null_and_unavailable_fails_closed(self):
        with self.worker(None) as (wp, key, _):
            status, m = request(wp, method="GET", path="/v1/worker/manifest")
            self.assertEqual(status, 200)
            self.assertIsNone(m["node_tip"])
            status, result = request(wp, BODY)
            self.assertEqual(status, 200)
            self.assertIsNone(result["receipt"]["node_tip"])
            self.assertTrue(verify_receipt(result["receipt"], expected_pubkey=key.pubkey_hex))
        # Reserve then close a local port for a connection-refused fixture.
        with socket.socket() as s:
            s.bind(("127.0.0.1",0))
            port = s.getsockname()[1]
        with self.worker(port) as (wp, _, _):
            self.assertEqual(request(wp, method="GET", path="/v1/worker/manifest")[0],503)
            self.assertEqual(request(wp, BODY)[0],503)

    def test_port_only_allowed_on_sample_listener(self):
        router = Router(Backend("http://127.0.0.1:1/v1",model=MODEL))
        key = WorkerIdentity.generate()
        with self.assertRaises(ValueError):
            serve(router, port=0, worker_node_port=35534)
        with self.assertRaises(ValueError):
            serve(router, port=0, model_name=MODEL, worker=key, model_sha256=DIGEST, worker_node_port=35534)
        for bad in (0,-1,65536):
            with self.assertRaises(ValueError):
                serve(router, port=0, model_name=MODEL, worker=key, model_sha256=DIGEST, worker_sample=True,
                      worker_node_port=bad)
        with tempfile.TemporaryDirectory() as td:
            env={**os.environ, "FROZEN_HOME":td}
            env.pop("FROZEN_UPSTREAM", None)
            cli=[sys.executable, "-m","frozen_ai.cli","serve","--worker-node-port","35534"]
            for flags in ([],["--worker"],["--worker-sample"]):
                got=subprocess.run(cli+flags, env=env, capture_output=True, timeout=10)
                self.assertNotEqual(got.returncode,0)
                self.assertIn(b"requires --worker and --worker-sample",got.stderr)
                self.assertFalse((Path(td)/"worker_key.pem").exists())

    def test_cli_pinned_sample_listener_enables_configured_node_tip(self):
        with tempfile.TemporaryDirectory() as td:
            model_file=Path(td)/"fixture.gguf"
            model_file.write_bytes(b"disposable node-binding model-file fixture")
            env={**os.environ, "FROZEN_HOME":td}
            env.pop("FROZEN_UPSTREAM",None)
            cli=[sys.executable,"-m","frozen_ai.cli"]
            subprocess.run(cli+["pin",str(model_file)],env=env,check=True,capture_output=True,timeout=10)
            with socket.socket() as s:
                s.bind(("127.0.0.1",0))
                port=s.getsockname()[1]
            node = make_status_fixture()
            model = make_backend_fixture()
            with running(node) as np,running(model) as mp:
                proc=subprocess.Popen(cli+["serve","--worker","--worker-sample","--worker-node-port",str(np),
                    "--model-file",str(model_file),"--model-name",MODEL,"--port",str(port),
                    "--local",f"http://127.0.0.1:{mp}/v1"],env=env,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE)
                try:
                    for _ in range(50):
                        if proc.poll() is not None:
                            self.fail(proc.stderr.read().decode())
                        try:
                            status,m=request(port,method="GET",path="/v1/worker/manifest")
                            break
                        except OSError:
                            time.sleep(.1)
                    else:
                        self.fail("node-bound CLI failed to listen")
                    self.assertEqual(status,200)
                    self.assertTrue(verify_manifest(m))
                    self.assertEqual(m["node_tip"],TIP_A)
                    status,result=request(port,BODY)
                    self.assertEqual(status,200)
                    self.assertTrue(verify_receipt(result["receipt"],expected_pubkey=m["pubkey_hex"]))
                    self.assertEqual(result["receipt"]["node_tip"],TIP_A)
                    self.assertEqual([v[1] for v in node.requests],[b"status",b"status"])
                    self.assertEqual(len(model.calls),1)
                    self.assertFalse((Path(td)/"vaults").exists())
                finally:
                    proc.terminate()
                    try:
                        proc.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        proc.kill();proc.wait()
                    proc.stderr.close()

    @unittest.skipUnless(os.name == "posix" and os.environ.get("FROZEN_TEST_QOIN_NODE"),
                         "set FROZEN_TEST_QOIN_NODE to a compiled local qoin-node for read-only rehearsal integration")
    def test_compiled_qoin_node_disposable_empty_rehearsal(self):
        binary = Path(os.environ["FROZEN_TEST_QOIN_NODE"]).resolve()
        self.assertTrue(binary.is_file())
        with tempfile.TemporaryDirectory() as td:
            env={k:v for k,v in os.environ.items() if not k.startswith(("QOIN_","QTST_"))}
            node=subprocess.Popen([str(binary),td,"0","OM-REHEARSAL"],env=env,
                                  stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
            try:
                self.assertTrue(select.select([node.stdout],[],[],5)[0], "node startup timeout")
                line=node.stdout.readline().split()
                self.assertEqual(line[:1],["ready"])
                self.assertEqual(line[2:4],["OM-REHEARSAL",NETWORK_ID])
                port=int(line[1].rsplit(":",1)[-1])
                before=WN.observe_status(port)
                self.assertEqual(before, WN.parse_status(empty_line()))
                paths_before=sorted(p.relative_to(td) for p in Path(td).rglob("*"))
                with self.worker(port) as (wp,key,model):
                    status,m=request(wp, method="GET", path="/v1/worker/manifest")
                    self.assertEqual(status,200)
                    self.assertTrue(verify_manifest(m, expected_pubkey=key.pubkey_hex))
                    self.assertEqual(m["node_tip"],NETWORK_ID)
                    status,result=request(wp,BODY)
                    self.assertEqual(status,200)
                    self.assertEqual(result["receipt"]["node_tip"],NETWORK_ID)
                    self.assertTrue(verify_receipt(result["receipt"],expected_pubkey=key.pubkey_hex))
                    self.assertEqual(len(model.calls),1)
                self.assertEqual(WN.observe_status(port),before)
                self.assertEqual(sorted(p.relative_to(td) for p in Path(td).rglob("*")),paths_before)
            finally:
                node.terminate()
                try:
                    node.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    node.kill(); node.wait()
                node.stdout.close(); node.stderr.close()


if __name__ == "__main__":
    unittest.main()

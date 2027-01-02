"""Local OpenAI-compatible server, so Liberty or any chat front end can use
Frozen AI as one of its models while each user's memory stays in their vault.

Each request names its user with the headers
    X-Frozen-User: <name>
    X-Frozen-Passphrase: <passphrase>
The passphrase unlocks that user's vault in memory only; it is never written
anywhere. Bind to 127.0.0.1 (the default) unless the link is protected
(for example by a VPN or TLS reverse proxy), because the passphrase travels in
the request.
"""
from __future__ import annotations

import base64
import hashlib
import json
import re
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import wave as W
from .backend import BackendError
from .engine import Engine
from .router import Router
from .seal import SealError
from .vault import Vault, VaultError, WrongPassphrase
from .worker import WorkerIdentity, build_manifest, sign_receipt
from . import worker_sample as WS
from . import worker_node as WN

IDLE_LOCK_S = 15 * 60  # an unlocked vault is dropped from memory after 15 idle minutes


class VaultCache:
    def __init__(self):
        self._items: dict[str, tuple[Vault, float, threading.Lock]] = {}
        self._lock = threading.Lock()

    def get(self, user: str, passphrase: str) -> tuple[Vault, threading.Lock]:
        key = hashlib.sha256(f"{user}\0{passphrase}".encode()).hexdigest()
        now = time.time()
        with self._lock:
            for k, (_, t, _) in list(self._items.items()):
                if now - t > IDLE_LOCK_S:
                    del self._items[k]
            if key in self._items:
                v, _, lk = self._items[key]
                if not v.stale():
                    self._items[key] = (v, now, lk)
                    return v, lk
                del self._items[key]  # changed on disk (e.g. paired from the CLI): reload
        v = Vault.open_or_create(user, passphrase)
        lk = threading.Lock()
        with self._lock:
            self._items[key] = (v, now, lk)
        return v, lk


def make_handler(
    router: Router,
    cache: VaultCache | None,
    model_name: str,
    worker: WorkerIdentity | None = None,
    model_sha256: str | None = None,
    worker_endpoint: str = "http://127.0.0.1:8723",
    worker_tier: str = "public",
    worker_sample: bool = False,
    worker_node_port: int | None = None,
):
    if worker_sample and worker is None:
        raise ValueError("sample mode requires worker mode")
    if worker_node_port is not None:
        if not worker_sample or worker is None:
            raise ValueError("worker node port requires sample-only worker mode")
        WN.validate_port(worker_node_port)
    if not worker_sample and cache is None:
        raise ValueError("chat mode requires vault cache")
    sample_slot = threading.BoundedSemaphore(1)
    if worker is not None:
        # Validate configured claims before accepting requests. Restrict worker
        # mode to a local model; an upstream response must not be signed as ours.
        if router.local is None or router.upstream is not None:
            raise ValueError("worker mode requires a local-only model backend")
        router.local.restrict_to_loopback()
        build_manifest(worker, endpoint=worker_endpoint, model_name=model_name,
                       model_sha256=model_sha256, tier=worker_tier)
        if worker_sample:
            WS.validate_sample_backend(router.local, model_name)

    class Handler(BaseHTTPRequestHandler):
        server_version = "FrozenAI/0.1"

        def log_message(self, fmt, *args):  # no request logging: prompts stay private
            pass

        def _send(self, code: int, obj: dict):
            body = json.dumps(obj).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _body(self) -> bytes:
            n = int(self.headers.get("Content-Length") or 0)
            if n > 20 * 1024 * 1024:
                raise ValueError("request too large")
            return self.rfile.read(n)

        def do_GET(self):
            if self.path.rstrip("/") == "/v1/models":
                return self._send(200, {"object": "list", "data": [{"id": model_name, "object": "model", "owned_by": "finux"}]})
            if self.path.rstrip("/") == "/v1/worker/manifest":
                if not worker:
                    return self._send(404, {"error": "worker mode not enabled"})
                try:
                    node_tip = WN.observe_status(worker_node_port).tip if worker_node_port is not None else None
                except WN.NodeStatusError:
                    # Never return a stale tip or unsigned/missing fallback
                    # when local status binding has been explicitly requested.
                    return self._send(503, {"error": "local rehearsal node status unavailable or invalid"})
                m = build_manifest(
                    worker,
                    endpoint=worker_endpoint,
                    model_name=model_name,
                    model_sha256=model_sha256,
                    tier=worker_tier,  # type: ignore[arg-type]
                    node_tip=node_tip,
                )
                return self._send(200, m.to_dict())
            if self.path.rstrip("/") == "/health":
                return self._send(200, {"ok": True})
            self._send(404, {"error": "not found"})

        def _sample(self):
            if not worker_sample or worker is None:
                return self._send(404, {"error": "worker sample mode not enabled"})
            # This is intentionally not an authenticated vault request.
            if any(name in self.headers for name in ("X-Frozen-User", "X-Frozen-Passphrase",
                                                     "X-Frozen-Tone-Passphrase")):
                return self._send(400, {"error": "private headers not permitted"})
            if self.headers.get_all("Transfer-Encoding"):
                return self._send(400, {"error": "invalid sample challenge"})
            lengths = self.headers.get_all("Content-Length") or []
            types = self.headers.get_all("Content-Type") or []
            if (len(types) != 1 or not re.fullmatch(
                    r'application/json(?:\s*;\s*charset\s*=\s*(?:"utf-8"|utf-8))?',
                    types[0].strip(), flags=re.IGNORECASE)):
                return self._send(415, {"error": "application/json required"})
            if len(lengths) != 1 or not re.fullmatch(r"[0-9]{1,3}", lengths[0]):
                return self._send(400, {"error": "invalid sample challenge"})
            length = int(lengths[0])
            if not 1 <= length <= WS.MAX_SAMPLE_REQUEST:
                return self._send(413, {"error": "invalid sample challenge"})
            if not sample_slot.acquire(blocking=False):
                return self._send(429, {"error": "worker sample busy"})
            try:
                result = self._sample_response(length)
            finally:
                sample_slot.release()
            # Release before sending so sequential clients do not receive an
            # erroneous busy response while the previous response flushes.
            if result is not None:
                return self._send(*result)

        def _sample_response(self, length):
            # Cap time spent reading even if the client sends a slow body.
            # A shutdown here terminates a stalled loopback connection.
            timer = threading.Timer(3.0, WS._shutdown, args=(self.connection,))
            timer.daemon = True
            timer.start()
            try:
                raw = self.rfile.read(length)
            except OSError:
                return None
            finally:
                timer.cancel()
            if len(raw) != length:
                return 400, {"error": "invalid sample challenge"}
            try:
                nonce = WS.parse_challenge(raw)
            except ValueError:
                return 400, {"error": "invalid sample challenge"}
            try:
                result = WS.issue_sample(router.local, worker, model_name=model_name,
                                         model_sha256=model_sha256, nonce=nonce,
                                         worker_node_port=worker_node_port)
            except WN.NodeStatusError:
                return 503, {"error": "local rehearsal node status unavailable or invalid"}
            except WS.SampleTimeout:
                return 504, {"error": "local sample timed out"}
            except WS.SampleMismatch:
                return 422, {"error": "local model did not exactly echo nonce"}
            except (WS.SampleError, ValueError):
                return 502, {"error": "local sample backend failed"}
            return 200, result

        def do_POST(self):
            if self.path == WS.SAMPLE_PATH:
                return self._sample()
            if worker_sample:
                # A sample listener must never expose the user's vault/chat to
                # a relay, even if the relay is configured too broadly.
                return self._send(404, {"error": "not found"})
            try:
                if self.path.rstrip("/") == "/v1/wave/decode":
                    import io
                    from . import seal as S
                    pcm, rate = W.read_wav(io.BytesIO(self._body()))
                    chunks = W.decode_chunks(pcm, W.config_for_rate(rate))
                    blob = b"".join(chunks)
                    if S.is_sealed(blob):
                        user, pw = self.headers.get("X-Frozen-User"), self.headers.get("X-Frozen-Passphrase")
                        if blob[3] == S.MODE_PASS:
                            toks = S.open_sealed(blob, passphrase=self.headers.get("X-Frozen-Tone-Passphrase"))
                        elif user and pw:
                            toks = S.open_sealed(blob, channels=cache.get(user, pw)[0].channel_keys())
                        else:
                            return self._send(401, {"error": "sealed tones: send your user headers to unlock"})
                    else:
                        toks = [c.decode("utf-8", errors="replace") for c in chunks]
                    return self._send(200, {"tokens": toks, "text": "".join(toks), "sealed": S.is_sealed(blob)})
                if self.path.rstrip("/") != "/v1/chat/completions":
                    return self._send(404, {"error": "not found"})
                user = self.headers.get("X-Frozen-User")
                pw = self.headers.get("X-Frozen-Passphrase")
                if not user or not pw:
                    return self._send(401, {"error": "send X-Frozen-User and X-Frozen-Passphrase"})
                req = json.loads(self._body() or b"{}")
                msgs = req.get("messages") or []
                prompt = next((m.get("content") for m in reversed(msgs) if m.get("role") == "user"), None)
                if not isinstance(prompt, str) or not prompt.strip():
                    return self._send(400, {"error": "no user message"})
                if req.get("frozen_receipt") is True and worker is None:
                    return self._send(400, {"error": "worker mode not enabled"})
                vault, lk = cache.get(user, pw)
                with lk:
                    rep = Engine(vault, router).ask(prompt, max_tokens=int(req.get("max_tokens") or 512),
                                                    temperature=float(req.get("temperature") or 0.7))
                out = {
                    "id": "chatcmpl-" + uuid.uuid4().hex[:12], "object": "chat.completion",
                    "created": int(time.time()), "model": model_name,
                    "choices": [{"index": 0, "finish_reason": "stop",
                                 "message": {"role": "assistant", "content": rep.text}}],
                    "frozen": {"route": rep.route, "learned": rep.learned, "forgot": rep.forgot,
                               "tokens": len(rep.tokens)},
                }
                if worker and req.get("frozen_receipt") is True:
                    rcpt = sign_receipt(
                        worker,
                        request_id=out["id"],
                        model_name=model_name,
                        model_sha256=model_sha256,
                        prompt_text=prompt,
                        output_text=rep.text,
                        input_tokens=max(1, len(prompt) // 4),
                        output_tokens=len(rep.tokens),
                    )
                    out["frozen"]["receipt"] = rcpt.to_dict()
                mode = req.get("frozen_wave")
                if mode in ("data", "music", "sealed"):
                    if mode == "sealed":
                        from . import seal as S
                        key, kid = vault.channel(str(req.get("frozen_channel") or ""))
                        pcm = W.encode_bytes(S.seal_with_channel(rep.tokens, key, kid))
                    else:
                        pcm = W.encode_tokens(rep.tokens) if mode == "data" else W.music_tokens(rep.tokens)
                    out["frozen"]["wave_wav_b64"] = base64.b64encode(W.wav_bytes(pcm)).decode("ascii")
                return self._send(200, out)
            except WrongPassphrase:
                return self._send(403, {"error": "wrong passphrase"})
            except SealError as e:
                return self._send(400, {"error": str(e)})
            except (VaultError, ValueError) as e:
                return self._send(400, {"error": str(e)})
            except BackendError as e:
                return self._send(502, {"error": str(e)})
            except Exception as e:  # never drop the connection without an answer
                return self._send(500, {"error": f"{type(e).__name__}: {e}"})

    return Handler


def serve(router: Router, host: str = "127.0.0.1", port: int = 8723, model_name: str = "frozen-ai", *,
          worker: WorkerIdentity | None = None, model_sha256: str | None = None,
          worker_sample: bool = False, worker_node_port: int | None = None) -> ThreadingHTTPServer:
    # This feature adds a local, opt-in receipt interface, not public discovery.
    if worker is not None and host not in ("127.0.0.1", "localhost"):
        raise ValueError("worker mode is loopback-only")
    if worker_sample and worker is None:
        raise ValueError("sample mode requires worker mode")
    if worker_node_port is not None:
        if not worker_sample or worker is None:
            raise ValueError("worker node port requires sample-only worker mode")
        WN.validate_port(worker_node_port)
    if worker is None:
        return ThreadingHTTPServer((host, port), make_handler(router, VaultCache(), model_name))
    # Resolve ephemeral ports before constructing the signed manifest.
    httpd = ThreadingHTTPServer(("127.0.0.1", port), BaseHTTPRequestHandler)
    try:
        endpoint = f"http://127.0.0.1:{httpd.server_address[1]}"
        httpd.RequestHandlerClass = make_handler(
            router, None if worker_sample else VaultCache(), model_name, worker,
            model_sha256, endpoint, worker_sample=worker_sample, worker_node_port=worker_node_port)
        return httpd
    except Exception:
        httpd.server_close()
        raise

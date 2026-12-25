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
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import wave as W
from .backend import BackendError
from .engine import Engine
from .router import Router
from .vault import Vault, VaultError, WrongPassphrase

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
                self._items[key] = (v, now, lk)
                return v, lk
        v = Vault.open_or_create(user, passphrase)
        lk = threading.Lock()
        with self._lock:
            self._items[key] = (v, now, lk)
        return v, lk


def make_handler(router: Router, cache: VaultCache, model_name: str):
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
            if self.path.rstrip("/") == "/health":
                return self._send(200, {"ok": True})
            self._send(404, {"error": "not found"})

        def do_POST(self):
            try:
                if self.path.rstrip("/") == "/v1/wave/decode":
                    import io
                    pcm, rate = W.read_wav(io.BytesIO(self._body()))
                    toks = W.decode_tokens(pcm, W.config_for_rate(rate))
                    return self._send(200, {"tokens": toks, "text": "".join(toks)})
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
                mode = req.get("frozen_wave")
                if mode in ("data", "music"):
                    pcm = W.encode_tokens(rep.tokens) if mode == "data" else W.music_tokens(rep.tokens)
                    out["frozen"]["wave_wav_b64"] = base64.b64encode(W.wav_bytes(pcm)).decode("ascii")
                return self._send(200, out)
            except WrongPassphrase:
                return self._send(403, {"error": "wrong passphrase"})
            except (VaultError, ValueError) as e:
                return self._send(400, {"error": str(e)})
            except BackendError as e:
                return self._send(502, {"error": str(e)})
            except Exception as e:  # never drop the connection without an answer
                return self._send(500, {"error": f"{type(e).__name__}: {e}"})

    return Handler


def serve(router: Router, host: str = "127.0.0.1", port: int = 8723, model_name: str = "frozen-ai") -> ThreadingHTTPServer:
    httpd = ThreadingHTTPServer((host, port), make_handler(router, VaultCache(), model_name))
    return httpd

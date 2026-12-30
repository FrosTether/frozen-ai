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
from .seal import SealError
from .vault import Vault, VaultError, WrongPassphrase
from .worker import WorkerIdentity, build_manifest, sign_receipt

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
    cache: VaultCache,
    model_name: str,
    worker: WorkerIdentity | None = None,
    model_sha256: str | None = None,
    worker_endpoint: str = "http://127.0.0.1:8723",
    worker_tier: str = "public",
):
    if worker is not None:
        # Validate configured claims before accepting requests. Restrict worker
        # mode to a local model; an upstream response must not be signed as ours.
        if router.local is None or router.upstream is not None:
            raise ValueError("worker mode requires a local-only model backend")
        router.local.restrict_to_loopback()
        build_manifest(worker, endpoint=worker_endpoint, model_name=model_name,
                       model_sha256=model_sha256, tier=worker_tier)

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
                m = build_manifest(
                    worker,
                    endpoint=worker_endpoint,
                    model_name=model_name,
                    model_sha256=model_sha256,
                    tier=worker_tier,  # type: ignore[arg-type]
                )
                return self._send(200, m.to_dict())
            if self.path.rstrip("/") == "/health":
                return self._send(200, {"ok": True})
            self._send(404, {"error": "not found"})

        def do_POST(self):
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
                if self.path.rstrip("/").startswith("/v1/dino/"):
                    return self._dino(self.path.rstrip("/")[len("/v1/dino/"):])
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
                    rep = Engine(vault, router, act=req.get("frozen_act") is True).ask(prompt, max_tokens=int(req.get("max_tokens") or 512),
                                                    temperature=float(req.get("temperature") or 0.7))
                out = {
                    "id": "chatcmpl-" + uuid.uuid4().hex[:12], "object": "chat.completion",
                    "created": int(time.time()), "model": model_name,
                    "choices": [{"index": 0, "finish_reason": "stop",
                                 "message": {"role": "assistant", "content": rep.text}}],
                    "frozen": {"route": rep.route, "learned": rep.learned, "forgot": rep.forgot,
                               "tokens": len(rep.tokens)},
                }
                if rep.dino or rep.dino_error:
                    from .dino import summary
                    out["frozen"]["dino"] = summary(rep.dino) if rep.dino else None
                    out["frozen"]["dino_error"] = rep.dino_error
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

        def _dino(self, op: str):
            """dido over HTTP, for an app's Approve card. Running a request needs the passphrase typed
            again in the body ("dido_passphrase"), apart from the headers a chat app sends anyway."""
            from .dino import ActError, Dino, summary
            user, pw = self.headers.get("X-Frozen-User"), self.headers.get("X-Frozen-Passphrase")
            if not user or not pw:
                return self._send(401, {"error": "send X-Frozen-User and X-Frozen-Passphrase"})
            req = json.loads(self._body() or b"{}")
            vault, lk = cache.get(user, pw)
            with lk:
                d = Dino(vault)
                try:
                    if op == "pending":
                        return self._send(200, {"pending": [summary(x) for x in d.pending()]})
                    if op == "log":
                        return self._send(200, {"log": d.log()})
                    if op == "deny":
                        d.deny(str(req.get("id") or ""))
                        return self._send(200, {"ok": True})
                    if op == "undo":
                        return self._send(200, d.undo(req.get("run") or None))
                    if op == "run":
                        typed = req.get("dido_passphrase")
                        if not isinstance(typed, str) or not typed:
                            return self._send(401, {"error": "dido: type your passphrase to approve"})
                        only = req.get("only")
                        only = [int(x) for x in only] if isinstance(only, list) else None
                        seen = req.get("hash") if isinstance(req.get("hash"), str) else None
                        run = d.run(str(req.get("id") or ""), typed, only=only, seen=seen)
                        return self._send(200, {"run": run["id"], "done": run["done"], "undo_hours": round(d.window() / 3600, 2)})
                except ActError as e:
                    return self._send(400, {"error": str(e)})
            return self._send(404, {"error": "not found"})

    return Handler


def serve(router: Router, host: str = "127.0.0.1", port: int = 8723, model_name: str = "frozen-ai", *,
          worker: WorkerIdentity | None = None, model_sha256: str | None = None) -> ThreadingHTTPServer:
    # This feature adds a local, opt-in receipt interface, not public discovery.
    if worker is not None and host not in ("127.0.0.1", "localhost"):
        raise ValueError("worker mode is loopback-only")
    if worker is None:
        return ThreadingHTTPServer((host, port), make_handler(router, VaultCache(), model_name))
    # Resolve ephemeral ports before constructing the signed manifest.
    httpd = ThreadingHTTPServer(("127.0.0.1", port), BaseHTTPRequestHandler)
    try:
        endpoint = f"http://127.0.0.1:{httpd.server_address[1]}"
        httpd.RequestHandlerClass = make_handler(router, VaultCache(), model_name, worker, model_sha256, endpoint)
        return httpd
    except Exception:
        httpd.server_close()
        raise

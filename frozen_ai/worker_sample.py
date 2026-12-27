"""Bounded synthetic worker sample, isolated from user memory and chat.

The existing v1 receipt signs an operator's self-reported observation. It is
not computational proof, hardware/model attestation, or an authorization.
"""
from __future__ import annotations

import http.client
import json
import re
import socket
import threading
import time
from urllib.parse import urlsplit

from .backend import Backend
from .worker import WorkerIdentity, sign_receipt
from . import worker_node as WN

SAMPLE_PATH = "/v1/worker/sample"
SAMPLE_PREFIX = "Repeat exactly the following string, without quotes or spaces:\n"
MAX_SAMPLE_REQUEST = 128
MAX_SAMPLE_TOKENS = 64
MAX_SAMPLE_WIRE_BYTES = 64 * 1024
MAX_SAMPLE_LINE_BYTES = 4096
MAX_SAMPLE_SECONDS = 10.0
_NONCE = re.compile(r"[0-9a-f]{32}")


class SampleError(Exception):
    """A sample failed without exposing model output or backend error details."""


class SampleTimeout(SampleError):
    pass


class SampleMismatch(SampleError):
    pass


def parse_challenge(raw: bytes) -> str:
    """Only the exact one-property object, with no duplicate keys."""
    if not 1 <= len(raw) <= MAX_SAMPLE_REQUEST:
        raise ValueError("invalid sample challenge")
    def unique_object(pairs):
        obj = {}
        for key, val in pairs:
            if key in obj:
                raise ValueError("invalid sample challenge")
            obj[key] = val
        return obj
    try:
        obj = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_object)
    except (ValueError, RecursionError):
        raise ValueError("invalid sample challenge") from None
    if (not isinstance(obj, dict) or set(obj) != {"nonce"} or
            not isinstance(obj["nonce"], str) or not _NONCE.fullmatch(obj["nonce"])):
        raise ValueError("invalid sample challenge")
    return obj["nonce"]


def _shutdown(sock: socket.socket) -> None:
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass


def validate_sample_backend(backend: Backend, model_name: str) -> None:
    url = urlsplit(backend.base_url)
    if (url.scheme != "http" or url.hostname not in ("127.0.0.1", "::1") or
            url.username or url.password or url.query or url.fragment):
        raise ValueError("sample mode requires an explicit loopback model backend")
    # Ensure receipts describe the backend model ID actually requested. This
    # does not establish what weights the independent server loaded.
    if backend.model != model_name:
        raise ValueError("sample mode requires matching backend and worker model names")
    _ = url.port  # reject invalid port before listening


def _local_completion(backend: Backend, *, nonce: str, prompt: str) -> tuple[str, int]:
    """Invoke the operator's own loopback backend with a hard deadline.

    A bare HTTPConnection deliberately ignores environment proxies and cannot
    follow redirects. A timer shuts down the captured socket at the deadline,
    even if a server keeps trickling bytes below the idle socket timeout.
    """
    url = urlsplit(backend.base_url)
    start = time.monotonic()
    deadline = start + MAX_SAMPLE_SECONDS
    conn = http.client.HTTPConnection(url.hostname, url.port, timeout=MAX_SAMPLE_SECONDS)
    timer = None
    timed_out = threading.Event()
    response = None
    try:
        conn.connect()
        remaining = deadline - time.monotonic()
        if remaining <= 0 or conn.sock is None:
            raise SampleTimeout("local sample timed out")
        sock = conn.sock

        def expire():
            timed_out.set()
            _shutdown(sock)

        timer = threading.Timer(remaining, expire)
        timer.daemon = True
        timer.start()
        sock.settimeout(remaining)
        body = json.dumps({
            "model": backend.model,
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": MAX_SAMPLE_TOKENS,
            "temperature": 0,
            "stream": True,
        }, separators=(",", ":")).encode("utf-8")
        headers = {"Content-Type": "application/json", "Accept": "text/event-stream",
                   "Accept-Encoding": "identity"}
        if backend.api_key:
            # Only the operator-configured *local* model credential, never an
            # incoming HTTP header or user/vault authentication.
            headers["Authorization"] = f"Bearer {backend.api_key}"
        conn.request("POST", url.path.rstrip("/") + "/chat/completions", body, headers)
        response = conn.getresponse()
        if response.status != 200:
            raise SampleError("local sample backend rejected request")
        content_type = response.headers.get_content_type()
        if content_type != "text/event-stream" or response.headers.get("Content-Encoding", "identity").lower() != "identity":
            raise SampleError("local sample backend did not return SSE")
        output = ""
        pieces = 0
        wire_bytes = 0
        for _ in range(1024):
            if timed_out.is_set() or time.monotonic() >= deadline:
                raise SampleTimeout("local sample timed out")
            line = response.readline(MAX_SAMPLE_LINE_BYTES + 1)
            if not line:
                break
            wire_bytes += len(line)
            if len(line) > MAX_SAMPLE_LINE_BYTES or wire_bytes > MAX_SAMPLE_WIRE_BYTES:
                raise SampleError("local sample response exceeded bound")
            if not line.startswith(b"data:"):
                continue
            payload = line[5:].strip()
            if payload == b"[DONE]":
                if timed_out.is_set() or time.monotonic() >= deadline:
                    raise SampleTimeout("local sample timed out")
                if output != nonce or pieces == 0:
                    raise SampleMismatch("local model did not exactly echo nonce")
                return output, pieces
            try:
                packet = json.loads(payload)
                choices = packet["choices"]
                if not isinstance(choices, list):
                    raise ValueError()
                if not choices:  # usage-only SSE packet
                    continue
                if len(choices) != 1 or choices[0].get("index", 0) != 0:
                    raise ValueError()
                if choices[0].get("finish_reason") not in (None, "stop"):
                    raise SampleError("local sample completion was truncated")
                delta = choices[0]["delta"]
                if delta.get("tool_calls") or delta.get("function_call"):
                    raise ValueError()
                piece = delta.get("content")
                if piece is None or piece == "":
                    continue
                if not isinstance(piece, str):
                    raise ValueError()
            except (KeyError, TypeError, ValueError, AttributeError, RecursionError):
                raise SampleError("local sample backend returned invalid SSE") from None
            pieces += 1
            output += piece
            if pieces > MAX_SAMPLE_TOKENS or len(output) > len(nonce) or not nonce.startswith(output):
                raise SampleMismatch("local model did not exactly echo nonce")
        if timed_out.is_set() or time.monotonic() >= deadline:
            raise SampleTimeout("local sample timed out")
        raise SampleError("local sample stream ended without completion")
    except (OSError, http.client.HTTPException, ValueError) as exc:
        if isinstance(exc, TimeoutError) or timed_out.is_set() or time.monotonic() >= deadline:
            raise SampleTimeout("local sample timed out") from None
        raise SampleError("local sample backend unavailable") from None
    finally:
        if timer is not None:
            timer.cancel()
        if response is not None:
            response.close()
        conn.close()


def issue_sample(backend: Backend, worker: WorkerIdentity, *, model_name: str,
                 model_sha256: str, nonce: str, worker_node_port: int | None = None) -> dict:
    # Validate independently of the web handler, and never route through Engine.
    if not isinstance(nonce, str) or not _NONCE.fullmatch(nonce):
        raise ValueError("invalid sample challenge")
    validate_sample_backend(backend, model_name)
    if worker_node_port is not None:
        WN.validate_port(worker_node_port)
    prompt = SAMPLE_PREFIX + nonce
    output, pieces = _local_completion(backend, nonce=nonce, prompt=prompt)
    # Observe fresh status after successful inference. If the configured node
    # is invalid/unavailable, never sign a receipt with a stale or absent tip.
    node_tip = WN.observe_status(worker_node_port).tip if worker_node_port is not None else None
    receipt = sign_receipt(worker, request_id=nonce, model_name=model_name,
                           model_sha256=model_sha256, prompt_text=prompt,
                           output_text=output, input_tokens=max(1, len(prompt) // 4),
                           output_tokens=pieces, node_tip=node_tip)
    return {"receipt": receipt.to_dict()}

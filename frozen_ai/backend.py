"""Client for any OpenAI-compatible model server (llama.cpp `llama-server`,
Ollama, vLLM, LM Studio). Standard library only."""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Iterator


class BackendError(Exception):
    pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class Backend:
    def __init__(self, base_url: str, model: str = "local", timeout: float = 120.0, api_key: str | None = None):
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout = timeout
        self.api_key = api_key
        self._opener = None

    def restrict_to_loopback(self):
        from urllib.parse import urlsplit
        url = urlsplit(self.base_url)
        if (url.scheme != "http" or url.hostname not in ("127.0.0.1", "::1") or
                url.username or url.password or url.query or url.fragment):
            raise ValueError("worker mode requires an explicit loopback model backend")
        # A local server must not forward the caller's private prompt via
        # environment proxy or an HTTP redirect.
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())

    def _open(self, request, timeout):
        if self._opener is not None:
            return self._opener.open(request, timeout=timeout)
        return urllib.request.urlopen(request, timeout=timeout)

    def _req(self, path: str, body: dict) -> urllib.request.Request:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return urllib.request.Request(self.base_url + path, data=json.dumps(body).encode("utf-8"),
                                      headers=headers, method="POST")

    def alive(self, timeout: float = 2.0) -> bool:
        try:
            with self._open(self.base_url + "/models", timeout) as r:
                return r.status == 200
        except Exception:
            return False

    def stream_chat(self, messages: list[dict], max_tokens: int = 512, temperature: float = 0.7) -> Iterator[str]:
        """Yield text pieces as the model produces them (about one token each)."""
        body = {"model": self.model, "messages": messages, "stream": True,
                "max_tokens": max_tokens, "temperature": temperature}
        try:
            with self._open(self._req("/chat/completions", body), self.timeout) as r:
                for raw in r:
                    line = raw.decode("utf-8", "replace").strip()
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        return
                    try:
                        delta = json.loads(data)["choices"][0].get("delta", {})
                    except (ValueError, KeyError, IndexError):
                        continue
                    piece = delta.get("content")
                    if piece:
                        yield piece
        except (urllib.error.URLError, OSError) as e:
            raise BackendError(f"model server at {self.base_url} not reachable: {e}") from e

    def chat(self, messages: list[dict], **kw) -> str:
        return "".join(self.stream_chat(messages, **kw))

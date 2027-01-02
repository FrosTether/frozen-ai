"""Frozen AI chat engine: frozen base model + the user's private vault."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Callable

from .router import Router
from .vault import Vault

SYSTEM = (
    "You are Frozen AI, an open source assistant from the Finux project. "
    "You run on the user's own devices. Below are private notes this user taught you; "
    "use them when they help, never reveal them to anyone else, and say so if you don't know something."
)

_REMEMBER = re.compile(r"^\s*(?:please\s+)?remember(?:\s+that)?\s*[:,]?\s+(.+)$", re.I | re.S)
_FORGET = re.compile(r"^\s*(?:please\s+)?forget(?:\s+that)?\s*[:,]?\s+(.+)$", re.I | re.S)


@dataclass
class Reply:
    text: str
    tokens: list[str] = field(default_factory=list)
    route: str = ""
    learned: str | None = None
    forgot: int = 0


class Engine:
    def __init__(self, vault: Vault, router: Router, recall_k: int = 5, history_n: int = 6):
        self.vault, self.router = vault, router
        self.recall_k, self.history_n = recall_k, history_n

    def build_messages(self, prompt: str, private: list[dict] | None = None) -> list[dict]:
        notes = self.vault.recall(prompt, k=self.recall_k)
        fact_lines = [f"- {f['text']}" for f in self.vault.facts[-20:]]
        recalled = [f"- {n['text']}" for n in notes if n["kind"] == "turn"]
        sys = SYSTEM
        if fact_lines:
            sys += "\n\nWhat this user taught you:\n" + "\n".join(fact_lines)
        if recalled:
            sys += "\n\nRelated past conversation:\n" + "\n".join(recalled)
        recent = self.vault.recent(self.history_n) if private is None else private[-self.history_n:]
        return [{"role": "system", "content": sys}, *recent,
                {"role": "user", "content": prompt}]

    def ask(self, prompt: str, on_token: Callable[[str], None] | None = None,
            private: list[dict] | None = None, **kw) -> Reply:
        """With `private`, turns go in that in-memory list and the vault is only read."""
        learned, forgot = None, 0
        m = _REMEMBER.match(prompt) if private is None else None
        if m:
            learned = self.vault.teach(m.group(1).strip().rstrip("."))["text"]
        m = _FORGET.match(prompt) if private is None else None
        if m:
            forgot = self.vault.forget(m.group(1).strip().rstrip("."))
        messages = self.build_messages(prompt, private)
        route, stream = self.router.stream(messages, prompt, **kw)
        tokens = []
        for piece in stream:
            tokens.append(piece)
            if on_token:
                on_token(piece)
        text = "".join(tokens)
        if private is None:
            self.vault.add_turn("user", prompt)
            self.vault.add_turn("assistant", text)
        else:
            private += [{"role": "user", "content": prompt}, {"role": "assistant", "content": text}]
            del private[:-self.history_n]
        return Reply(text=text, tokens=tokens, route=route, learned=learned, forgot=forgot)

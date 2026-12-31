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
    dino: dict | None = None        # a dino/act request waiting for dido (never run here)
    dino_error: str | None = None   # why a request in the reply was refused


class Engine:
    def __init__(self, vault: Vault, router: Router, recall_k: int = 5, history_n: int = 6, act: bool = False):
        self.vault, self.router = vault, router
        self.act = act  # let the model ask for dino/act actions (they still wait for dido)
        self.recall_k, self.history_n = recall_k, history_n

    def build_messages(self, prompt: str) -> list[dict]:
        notes = self.vault.recall(prompt, k=self.recall_k)
        fact_lines = [f"- {f['text']}" for f in self.vault.facts[-20:]]
        recalled = [f"- {n['text']}" for n in notes if n["kind"] == "turn"]
        sys = SYSTEM
        if fact_lines:
            sys += "\n\nWhat this user taught you:\n" + "\n".join(fact_lines)
        if recalled:
            sys += "\n\nRelated past conversation:\n" + "\n".join(recalled)
        if self.act:
            from .dino import ACT_PROMPT
            sys += "\n\n" + ACT_PROMPT
        return [{"role": "system", "content": sys}, *self.vault.recent(self.history_n),
                {"role": "user", "content": prompt}]

    def ask(self, prompt: str, on_token: Callable[[str], None] | None = None, **kw) -> Reply:
        learned, forgot = None, 0
        m = _REMEMBER.match(prompt)
        if m:
            learned = self.vault.teach(m.group(1).strip().rstrip("."))["text"]
        m = _FORGET.match(prompt)
        if m:
            forgot = self.vault.forget(m.group(1).strip().rstrip("."))
        messages = self.build_messages(prompt)
        route, stream = self.router.stream(messages, prompt, **kw)
        tokens = []
        for piece in stream:
            tokens.append(piece)
            if on_token:
                on_token(piece)
        text = "".join(tokens)
        self.vault.add_turn("user", prompt)
        self.vault.add_turn("assistant", text)
        rep = Reply(text=text, tokens=tokens, route=route, learned=learned, forgot=forgot)
        if self.act:
            # User mode ends here: a request is only saved for dido. Nothing in it runs.
            from .dino import ActError, Dino, parse_requests
            goal, steps = parse_requests(text)
            if steps:
                try:
                    rep.dino = Dino(self.vault).request(steps, goal=goal or prompt[:120], source="frozen-ai")
                except ActError as e:
                    rep.dino_error = str(e)
        return rep

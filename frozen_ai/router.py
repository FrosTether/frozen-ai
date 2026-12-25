"""Split work across the user's own devices.

A small device (old Android, Pi) keeps the vault and runs a tiny model for
easy turns. Harder turns go to a bigger node the user owns (their PC or
server) on the local network. Only the question and the few recalled notes
that matter are sent; the vault itself never leaves the small device.
If the big node is off, the small device answers on its own.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterator

from .backend import Backend, BackendError

_HARD = re.compile(r"\b(code|program|script|debug|explain|why|plan|design|compare|write|essay|analy[sz]e|math|prove|translate|summari[sz]e)\b", re.I)


def is_hard(prompt: str) -> bool:
    return len(prompt.split()) > 40 or bool(_HARD.search(prompt)) or "```" in prompt


@dataclass
class Route:
    name: str
    backend: Backend


class Router:
    def __init__(self, local: Backend | None, upstream: Backend | None = None, prefer: str = "auto"):
        if not local and not upstream:
            raise ValueError("need at least one model server")
        self.local, self.upstream, self.prefer = local, upstream, prefer

    def pick(self, prompt: str) -> list[Route]:
        """Routes to try, in order."""
        routes = []
        want_up = self.prefer == "upstream" or (self.prefer == "auto" and is_hard(prompt))
        if self.prefer == "local":
            want_up = False
        if want_up and self.upstream:
            routes.append(Route("upstream", self.upstream))
        if self.local:
            routes.append(Route("local", self.local))
        if not want_up and self.upstream:
            routes.append(Route("upstream", self.upstream))
        return routes

    def stream(self, messages: list[dict], prompt: str, **kw) -> tuple[str, Iterator[str]]:
        errors = []
        for route in self.pick(prompt):
            it = route.backend.stream_chat(messages, **kw)
            try:
                first = next(it)
            except StopIteration:
                return route.name, iter(())
            except BackendError as e:
                errors.append(str(e))
                continue

            def chain(first=first, it=it):
                yield first
                yield from it
            return route.name, chain()
        raise BackendError("no model server answered: " + "; ".join(errors))

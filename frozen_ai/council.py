"""FrozenGPT council: several big models advise, the user decides.

The user owns the decision (self-ownership). Each seat on the council is a
branch with its own job:

* gemini - Authority & data: facts, numbers, sources, what is uncertain.
* claude - Reason: weighs the question through Ayn Rand's philosophy
           (reason, individual rights, rational self-interest).
* grok   - Challenger: the strongest case against the obvious answer, and
           what is happening right now if it matters.
* open   - Open source: an open-weights model, by default the user's own
           Frozen AI on this machine (free, private).

All seats are asked at once. Then the user's own local model (the clerk)
writes where they agree, where they differ, and the choices left to the user.
It doesn't decide for them.

Privacy: only the question goes to the cloud seats. Vault notes never do.
Seats and roles live in ~/.frozen-ai/council.json and can be changed freely.
"""
from __future__ import annotations

import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from .backend import Backend, BackendError
from .vault import frozen_home

CONCISE = ("Answer in under 150 words, plain words, no preamble. "
           "The user decides; give them what they need to decide well.")

DEFAULT_SEATS: list[dict] = [
    {
        "seat": "gemini", "branch": "Authority & data", "enabled": True,
        "kind": "openai", "url": "https://generativelanguage.googleapis.com/v1beta/openai",
        "model": "gemini-4-neon", "key_env": "GEMINI_API_KEY", "max_tokens": 4096,
        "role": ("You are the Authority & Data branch of a council that advises one person, who makes "
                 "the final decision. Give the facts, numbers and where they come from. "
                 "Say plainly what is uncertain or disputed."),
    },
    {
        "seat": "claude", "branch": "Reason (Ayn Rand)", "enabled": True,
        "kind": "anthropic", "model": "claude-opus-5-6", "effort": "medium",
        "key_env": "ANTHROPIC_API_KEY", "max_tokens": 16000,
        "role": ("You are the Reason branch of a council that advises one person, who makes the final "
                 "decision. Weigh the question through Ayn Rand's philosophy: reason over feelings or "
                 "authority, individual rights and self-ownership, rational self-interest, voluntary "
                 "trade. Say where that view leads, then give its strongest objection in one line. "
                 "You apply her ideas; you are not Ayn Rand."),
    },
    {
        "seat": "grok", "branch": "Challenger", "enabled": True,
        "kind": "openai", "url": "https://api.x.ai/v1",
        "model": "grok-4.7", "key_env": "XAI_API_KEY", "max_tokens": 4096,
        "role": ("You are the Challenger branch of a council that advises one person, who makes the "
                 "final decision. Test the obvious answer: give the strongest case against it, and add "
                 "what is happening right now if it matters."),
    },
    {
        "seat": "open", "branch": "Open source", "enabled": True,
        "kind": "openai", "url": "http://127.0.0.1:8080/v1",
        "model": "local", "key_env": None, "max_tokens": 1024,
        "role": ("You are the Open-source branch of a council that advises one person, who makes the "
                 "final decision. Give a practical, down-to-earth answer."),
    },
]

CLERK = ("You are Frozen AI, the user's own assistant. Several advisers answered the user's question. "
         "Write three short parts: 'Agree:' what they share, 'Differ:' where they split and who said what, "
         "'Your call:' the choices left to the user. Under 120 words. Don't choose for the user, "
         "and don't add facts the advisers didn't give.")


def config_path() -> Path:
    return frozen_home() / "council.json"


def load_seats(path: Path | None = None) -> list[dict]:
    p = path or config_path()
    if not p.exists():
        return [dict(s) for s in DEFAULT_SEATS]
    data = json.loads(p.read_text("utf-8"))
    seats = data.get("seats") if isinstance(data, dict) else None
    if not isinstance(seats, list) or not all(isinstance(s, dict) and s.get("seat") for s in seats):
        raise ValueError(f"{p}: expected {{\"seats\": [{{\"seat\": ...}}, ...]}}")
    return seats


def write_default(path: Path | None = None, force: bool = False) -> Path:
    p = path or config_path()
    if p.exists() and not force:
        raise FileExistsError(f"{p} already exists (use --force to overwrite)")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"seats": DEFAULT_SEATS}, indent=2) + "\n", "utf-8")
    return p


@dataclass
class Opinion:
    seat: str
    branch: str
    model: str
    text: str = ""
    error: str = ""
    seconds: float = 0.0

    @property
    def ok(self) -> bool:
        return bool(self.text) and not self.error


def _key(seat: dict) -> str | None:
    env = seat.get("key_env")
    return os.environ.get(env) if env else None


def missing_key(seat: dict) -> str | None:
    """Why a seat can't be asked, or None. Claude also signs in with `ant auth login`."""
    env = seat.get("key_env")
    if seat.get("kind") == "anthropic":
        try:
            import anthropic  # noqa: F401
        except ImportError:
            return "needs the Anthropic SDK: .venv/bin/pip install -e '.[council]'"
        return None
    if env and not os.environ.get(env):
        return f"set {env}"
    return None


def _ask_openai(seat: dict, question: str, timeout: float) -> str:
    b = Backend(seat["url"], model=seat.get("model", "local"), timeout=timeout, api_key=_key(seat))
    msgs = [{"role": "system", "content": f"{seat.get('role', '')}\n\n{CONCISE}"},
            {"role": "user", "content": question}]
    return b.chat(msgs, max_tokens=int(seat.get("max_tokens", 4096))).strip()


def _ask_anthropic(seat: dict, question: str, timeout: float) -> str:
    import anthropic
    # Zero-arg client: ANTHROPIC_API_KEY, or a profile from `ant auth login`.
    client = anthropic.Anthropic(timeout=timeout)
    resp = client.beta.messages.create(
        model=seat.get("model", "claude-opus-5-6"),
        max_tokens=int(seat.get("max_tokens", 16000)),
        system=f"{seat.get('role', '')}\n\n{CONCISE}",
        messages=[{"role": "user", "content": question}],
        output_config={"effort": seat.get("effort", "medium")},
        # If a safety check declines, the API retries on a suitable model in the same call.
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
    )
    if resp.stop_reason == "refusal":
        cat = getattr(resp.stop_details, "category", None) if resp.stop_details else None
        raise BackendError(f"declined to answer{f' ({cat})' if cat else ''}")
    text = "".join(b.text for b in resp.content if b.type == "text").strip()
    if not text and resp.stop_reason == "max_tokens":
        raise BackendError("ran out of tokens before answering; raise max_tokens")
    return text


def _explain(e: Exception) -> str:
    msg = str(e)
    if "resolve authentication" in msg or type(e).__name__ == "AuthenticationError":
        return "not signed in: run  ant auth login   (or set ANTHROPIC_API_KEY)"
    return f"{type(e).__name__}: {msg}"


def ask_seat(seat: dict, question: str, timeout: float = 120.0) -> Opinion:
    op = Opinion(seat["seat"], seat.get("branch", seat["seat"]), seat.get("model", ""))
    why = missing_key(seat)
    if why:
        op.error = why
        return op
    t0 = time.monotonic()
    try:
        if seat.get("kind") == "anthropic":
            op.text = _ask_anthropic(seat, question, timeout)
        else:
            op.text = _ask_openai(seat, question, timeout)
        if not op.text:
            op.error = "empty answer"
    except BackendError as e:
        op.error = str(e)
    except Exception as e:  # SDK errors (auth, rate limit, network): report, don't crash the council
        op.error = _explain(e)
    op.seconds = time.monotonic() - t0
    return op


def convene(question: str, seats: list[dict], only: list[str] | None = None,
            timeout: float = 120.0) -> list[Opinion]:
    chosen = [s for s in seats if s.get("enabled", True) and (not only or s["seat"] in only)]
    if not chosen:
        raise ValueError("no council seats chosen (check --seats and council.json)")
    with ThreadPoolExecutor(max_workers=len(chosen)) as pool:
        return list(pool.map(lambda s: ask_seat(s, question, timeout), chosen))


def clerk_summary(question: str, opinions: list[Opinion], local: Backend) -> str:
    """The user's own local model lines the answers up. Runs on this machine."""
    good = [o for o in opinions if o.ok]
    if len(good) < 2:
        return ""
    body = "\n\n".join(f"[{o.branch} - {o.seat}]\n{o.text}" for o in good)
    msgs = [{"role": "system", "content": CLERK},
            {"role": "user", "content": f"Question: {question}\n\n{body}"}]
    return local.chat(msgs, max_tokens=400).strip()


def render(question: str, opinions: list[Opinion], summary: str = "") -> str:
    out = []
    for o in opinions:
        head = f"== {o.branch} ({o.seat}{', ' + o.model if o.model else ''})"
        if o.ok:
            out.append(f"{head}  {o.seconds:.1f}s\n{o.text}")
        else:
            out.append(f"{head}\n  skipped: {o.error}")
    if summary:
        out.append(f"== Your clerk (Frozen AI, on this machine)\n{summary}")
    out.append("== You decide.")
    return "\n\n".join(out)


def check(seats: list[dict], timeout: float = 10.0) -> list[tuple[str, str]]:
    """(seat, status) for each seat: key present, and whether the endpoint answers."""
    rows = []
    for s in seats:
        if not s.get("enabled", True):
            rows.append((s["seat"], "disabled"))
            continue
        why = missing_key(s)
        if why:
            rows.append((s["seat"], why))
            continue
        if s.get("kind") == "anthropic":
            try:
                import anthropic
                m = anthropic.Anthropic(timeout=timeout).models.retrieve(s.get("model", "claude-opus-5-6"))
                rows.append((s["seat"], f"ok: {m.id}"))
            except Exception as e:
                rows.append((s["seat"], _explain(e)))
            continue
        ids = list_models(s, timeout)
        if ids is None:
            rows.append((s["seat"], f"not reachable at {s['url']}"))
        elif s.get("model") in ids or s.get("model") == "local":
            rows.append((s["seat"], f"ok: {s.get('model')}"))
        else:
            near = [i for i in ids if s["seat"] in i.lower()][:6] or ids[:6]
            rows.append((s["seat"], f"model {s.get('model')!r} not listed; try one of: {', '.join(near)}"))
    return rows


def list_models(seat: dict, timeout: float = 10.0) -> list[str] | None:
    import urllib.request
    req = urllib.request.Request(seat["url"].rstrip("/") + "/models")
    key = _key(seat)
    if key:
        req.add_header("Authorization", f"Bearer {key}")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.loads(r.read().decode("utf-8"))
    except Exception:
        return None
    items = data.get("data") or data.get("models") or []
    return [str(i.get("id") or i.get("name", "")).removeprefix("models/") for i in items if isinstance(i, dict)]

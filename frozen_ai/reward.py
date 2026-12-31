"""Node reward: earn test FrostQoins for running Frozen AI.

How one round works:

1. A checker (someone who holds one of the chain's five payout keys) writes a
   round file. It names a recent block, the pinned model file, how many
   questions each runner answers and the pot, in atoms of the held training
   coins.
2. A runner answers that round's questions with their own copy of the model
   (`frozen reward prove`). The questions are made from the block and the
   runner's Qoin.me address, so nobody can answer before the block exists, and
   one person's answers don't fit anybody else's address.
3. After the deadline block, each checker re-asks a few of every runner's
   questions on their own copy of the model (`frozen reward check`). Which
   ones depends on the deadline block, so a runner can't know in advance.
   Answers that don't match, a copied answer set, or a second claim for the
   same address earn nothing.
4. The claims that pass share the pot equally. The checker writes a
   QOIN/AI-REWARDS/1 sheet; each payout key signs the next line with
   `qoinlocker approve-sheet`, and a line pays once three of the five agree.

Privacy: a claim holds only the runner's address and their answers to the
round's public questions. The vault is never opened and no chat, note or
fact leaves the device; the questions are sent to the model with a fixed
system line and nothing else.

Limits, said plainly: this proves someone ran this model on these questions,
not that they help anyone else. Greedy answers can drift a little between
machines, so a match is "close enough" (see MATCH), and very short answers
prove little. One person with many addresses does proportionally more work
for proportionally more pay, the same as mining. The test chain has no value.
"""
from __future__ import annotations

import difflib
import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path

from .backend import Backend

ROUND_KIND = "frozen-reward-round-v1"
CLAIM_KIND = "frozen-reward-claim-v1"
SHEET_FIRST_LINE = "QOIN/AI-REWARDS/1"
MAX_LINES = 64
MATCH = 0.8
MAX_ANSWER = 2000
SYSTEM = "You are Frozen AI. Answer in one or two plain sentences."
_HEX64 = re.compile(r"[0-9a-f]{64}")

# Public, harmless building blocks. Changing them changes every round's questions.
_ASK = (
    "Explain in one sentence how {a} is different from {b}.",
    "Give one practical tip that involves {a} and {b}.",
    "Write one sentence a child could understand about {a}.",
    "Name one thing {a} and {b} have in common, and say why.",
    "In one sentence, why might someone care about {a}?",
    "Describe {a} to someone who has only seen {b}.",
)
_THINGS = (
    "ice", "rain", "a pancake", "a burger", "a bicycle", "a river", "a library",
    "the moon", "a battery", "a spider", "bread dough", "a compass", "snow",
    "a hammer", "a violin", "a lighthouse", "a garden", "a map", "a kettle",
    "a candle", "a train", "an old phone", "a radio", "a tree", "salt",
    "a window", "a bridge", "a magnet", "a cloud", "a drum", "a seed", "a clock",
)


class RewardError(ValueError):
    pass


def canonical(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def _hex64(v, what):
    if not isinstance(v, str) or not _HEX64.fullmatch(v) or v == "0" * 64:
        raise RewardError(f"{what} must be 64 lowercase hex digits")
    return v


def _count(v, what, lo, hi):
    if type(v) is not int or not lo <= v <= hi:
        raise RewardError(f"{what} must be a whole number from {lo} to {hi}")
    return v


def make_round(network, seed_block, height, deadline, model_sha256, pot, start,
               questions=8, checks=3, max_tokens=48) -> dict:
    r = {"kind": ROUND_KIND, "network": network, "seed_block": seed_block, "height": height,
         "deadline": deadline, "model_sha256": model_sha256, "pot": pot, "start": start,
         "questions": questions, "checks": checks, "max_tokens": max_tokens}
    check_round(r)
    return r


def check_round(r: dict) -> str:
    """Validate a round file and return its id."""
    want = {"kind", "network", "seed_block", "height", "deadline", "model_sha256", "pot",
            "start", "questions", "checks", "max_tokens"}
    if not isinstance(r, dict) or set(r) != want or r["kind"] != ROUND_KIND:
        raise RewardError("not a Frozen AI reward round")
    for k in ("network", "seed_block", "model_sha256"):
        _hex64(r[k], k)
    _count(r["height"], "height", 0, 2**62)
    _count(r["deadline"], "deadline", r["height"] + 1, 2**62)
    _count(r["pot"], "pot", 1, 2**63)
    _count(r["start"], "start", 0, 2**62)
    _count(r["questions"], "questions", 1, 32)
    _count(r["checks"], "checks", 1, r["questions"])
    _count(r["max_tokens"], "max_tokens", 8, 256)
    return round_id(r)


def round_id(r: dict) -> str:
    return hashlib.sha256(b"FROZEN/REWARD-ROUND/1" + canonical(r)).hexdigest()


def questions(r: dict, address: str) -> list[str]:
    """This round's questions for one address. Same inputs, same questions, everywhere."""
    rid = check_round(r)
    _hex64(address, "address")
    out = []
    for i in range(r["questions"]):
        h = hashlib.sha256(b"FROZEN/REWARD-ASK/1" + bytes.fromhex(rid) + bytes.fromhex(address)
                           + i.to_bytes(4, "little")).digest()
        a = _THINGS[h[1] % len(_THINGS)]
        b = _THINGS[h[2] % len(_THINGS)]
        if b == a:
            b = _THINGS[(h[2] + 1) % len(_THINGS)]
        out.append(_ASK[h[0] % len(_ASK)].format(a=a, b=b))
    return out


def _answer(backend: Backend, question: str, max_tokens: int) -> str:
    # Greedy and with no vault, history or notes: only the public question goes in.
    return backend.chat([{"role": "system", "content": SYSTEM}, {"role": "user", "content": question}],
                        max_tokens=max_tokens, temperature=0)


def _model_ok(r: dict, model_file: Path) -> None:
    from .integrity import sha256_file
    if sha256_file(Path(model_file)) != r["model_sha256"]:
        raise RewardError("this model file is not the one the round pinned")


def prove(r: dict, address: str, backend: Backend, model_file: Path) -> dict:
    """Answer this round's questions and return the claim to send to the checkers."""
    rid = check_round(r)
    _model_ok(r, model_file)
    answers = [_answer(backend, q, r["max_tokens"])[:MAX_ANSWER] for q in questions(r, address)]
    return {"kind": CLAIM_KIND, "round": rid, "address": address, "answers": answers}


def _norm(s: str) -> str:
    return " ".join(s.lower().split())


def similar(a: str, b: str) -> float:
    a, b = _norm(a), _norm(b)
    if not a or not b:
        return 0.0
    return difflib.SequenceMatcher(None, a, b, autojunk=False).ratio()


def picks(r: dict, claim: dict, deadline_block: str) -> list[int]:
    """Which questions a checker re-asks: set by the deadline block, after claims are in."""
    _hex64(deadline_block, "deadline block")
    seed = hashlib.sha256(b"FROZEN/REWARD-CHECK/1" + bytes.fromhex(deadline_block) + canonical(claim)).digest()
    order = sorted(range(r["questions"]), key=lambda i: hashlib.sha256(seed + i.to_bytes(4, "little")).digest())
    return sorted(order[: r["checks"]])


@dataclass
class Verdict:
    address: str
    ok: bool
    why: str


def _claim_shape(r: dict, rid: str, c) -> str | None:
    if not isinstance(c, dict) or set(c) != {"kind", "round", "address", "answers"} or c["kind"] != CLAIM_KIND:
        return "not a reward claim"
    if c["round"] != rid:
        return "claim is for another round"
    try:
        _hex64(c["address"], "address")
    except RewardError as e:
        return str(e)
    a = c["answers"]
    if not isinstance(a, list) or len(a) != r["questions"] or not all(isinstance(x, str) and len(x) <= MAX_ANSWER for x in a):
        return "wrong number or size of answers"
    if not all(_norm(x) for x in a):
        return "an answer is empty"
    return None


def check(r: dict, claims: list, backend: Backend, model_file: Path, deadline_block: str) -> list[Verdict]:
    """Re-ask a few questions of every claim. Order matters only for a repeat
    address: the first claim that passes keeps it."""
    rid = check_round(r)
    _model_ok(r, model_file)
    out, paid, sets = [], set(), set()
    cache: dict[str, str] = {}
    for c in claims:
        addr = c.get("address", "?") if isinstance(c, dict) else "?"
        why = _claim_shape(r, rid, c)
        if why is None and addr in paid:
            why = "this address already has a passing claim"
        if why is None:
            fingerprint = hashlib.sha256(canonical([_norm(x) for x in c["answers"]])).hexdigest()
            if fingerprint in sets:
                why = "same answers as another claim"
        if why is None:
            qs = questions(r, addr)
            for i in picks(r, c, deadline_block):
                mine = cache.get(qs[i])
                if mine is None:
                    mine = cache[qs[i]] = _answer(backend, qs[i], r["max_tokens"])
                score = similar(c["answers"][i], mine)
                if score < MATCH:
                    why = f"question {i + 1} doesn't match this model ({score:.2f})"
                    break
        if why is None:
            paid.add(addr)
            sets.add(fingerprint)
            out.append(Verdict(addr, True, "passed"))
        else:
            out.append(Verdict(addr, False, why))
    return out


def sheet(r: dict, verdicts: list[Verdict]) -> str:
    """Split the pot equally between passing claims, as a QOIN/AI-REWARDS/1 sheet."""
    rid = check_round(r)
    winners = sorted({v.address for v in verdicts if v.ok})
    if not winners:
        raise RewardError("no claim passed, so there is nothing to pay")
    if len(winners) > MAX_LINES:
        raise RewardError(f"a sheet pays at most {MAX_LINES} addresses; split the round")
    each, left = divmod(r["pot"], len(winners))
    if each == 0:
        raise RewardError("the pot is too small for this many runners")
    lines = [SHEET_FIRST_LINE, f"round={rid}", "part=training", f"start={r['start']}"]
    for n, addr in enumerate(winners):
        lines.append(f"pay={addr} {each + (1 if n < left else 0)}")
    return "\n".join(lines) + "\n"


def load(path) -> dict:
    return json.loads(Path(path).read_text("utf-8"))

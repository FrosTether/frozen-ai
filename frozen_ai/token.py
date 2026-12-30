"""Prototype Frozen AI token (FZT) and the encrypted training set it pays for.

Zero-value test token. It is a signed, hash-chained ledger file kept by one
trainer, and anyone holding a copy can replay it and check every rule. It is
not a blockchain of its own and has no consensus: the FrostQore OM-REHEARSAL
chain is used as its clock and notary.

How somebody earns:

1. They choose exact text to give (nothing is taken from the vault by itself).
   It is encrypted on their device to the trainer's key, X25519 + ML-KEM-768.
2. The ledger records only a hash of the encrypted bytes.
3. The trainer decrypts it, reads it and accepts or rejects it.
4. A settlement splits one fixed pot between the accepted examples, by how much
   of the text was new. More people or more junk never makes the pot bigger.

How the chain limits the trainer: a settlement names a FrostQore block, and the
next one is only valid after the previous one was notarized in a later block.
So tokens can't be minted faster than the chain runs, or backdated. An
icelinker proof does the notarizing: its payout lock is a hash of the ledger, so
the block carrying it commits to the ledger, and nobody can spend that payout.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import time
from dataclasses import dataclass, field
from pathlib import Path

from cryptography.exceptions import InvalidSignature, InvalidTag
from cryptography.hazmat.primitives.asymmetric import mldsa
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from . import seal as S
from .node import ALLOWED_NETWORKS, NodeError, rpc, status

ATOMS = 10 ** 8
CAP = 33_000_000 * ATOMS   # nothing is minted outside settlements: no premine
POT = 1_000 * ATOMS        # split between the accepted examples of one settlement
GAP = 12                   # blocks between a notarized settlement and the next (about an hour)
MAX_SCORE = 200            # one example can't take the pot by being long
MAX_BLOB = 256 * 1024
SIGN_CONTEXT = b"FROZEN-AI/TOKEN/1"
SEALED_MAGIC = b"FZTS1"
KX_LEN = 5 + 32 + 1088
_HEX64 = re.compile(r"[0-9a-f]{64}")


class TokenError(Exception):
    pass


def canonical(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False, ensure_ascii=True).encode()


def digest(domain: bytes, data: bytes) -> str:
    return hashlib.sha3_256(b"FROZEN-AI/" + domain + b"/1\0" + data).hexdigest()


def show(atoms: int) -> str:
    return f"{atoms // ATOMS}.{atoms % ATOMS:08d}"


def parse_amount(text: str) -> int:
    m = re.fullmatch(r"(\d{1,12})(?:\.(\d{1,8}))?", text)
    if not m:
        raise TokenError("write the amount like 12 or 12.5 (up to 8 decimals)")
    atoms = int(m[1]) * ATOMS + int((m[2] or "").ljust(8, "0"))
    if atoms == 0:
        raise TokenError("the amount must be more than zero")
    return atoms


def _is_hash(x) -> bool:
    return isinstance(x, str) and _HEX64.fullmatch(x) is not None


def _is_int(x, low: int = 0) -> bool:
    return type(x) is int and low <= x < 2 ** 63


def _need(ok, why: str) -> None:
    if not ok:
        raise TokenError(why)


# ------------------------------------------------------------ keys (kept in the encrypted vault)
def address_of(pub_hex: str) -> str:
    return digest(b"ADDRESS", bytes.fromhex(pub_hex))


class Wallet:
    """An ML-DSA-65 key. The seed is stored only inside the owner's vault."""

    def __init__(self, seed: bytes):
        self._key = mldsa.MLDSA65PrivateKey.from_seed_bytes(seed)
        self.pub = self._key.public_key().public_bytes_raw().hex()
        self.address = address_of(self.pub)

    @classmethod
    def from_vault(cls, vault) -> "Wallet":
        if "token_seed" not in vault.data:
            vault.data["token_seed"] = S.b64(secrets.token_bytes(32))
            vault.save()
        return cls(S.unb64(vault.data["token_seed"]))

    def sign(self, body: dict) -> dict:
        return {"body": body, "pub": self.pub, "sig": self._key.sign(canonical(body), SIGN_CONTEXT).hex()}

    def seal(self, entry_hash: str) -> str:
        return self._key.sign(bytes.fromhex(entry_hash), SIGN_CONTEXT + b"/SEAL").hex()


def _check_sig(pub: str, message: bytes, sig: str, context: bytes) -> bool:
    try:
        mldsa.MLDSA65PublicKey.from_public_bytes(bytes.fromhex(pub)).verify(bytes.fromhex(sig), message, context)
        return True
    except (InvalidSignature, ValueError, TypeError):
        return False


def _trainer_secret(vault, name: str, make):
    if name not in vault.data:
        vault.data[name] = make()
        vault.save()
    return vault.data[name]


def training_identity(vault) -> dict:
    """The trainer's decryption keys, separate from their device-pairing keys."""
    return _trainer_secret(vault, "training_identity", S.new_identity)


# ------------------------------------------------------------ sealing one example
def seal_example(messages: list[dict], train_pub: bytes, ledger: str) -> bytes:
    key, kx = S.join(train_pub)
    nonce = secrets.token_bytes(12)
    header = SEALED_MAGIC + bytes.fromhex(ledger) + kx + nonce
    blob = header + AESGCM(key).encrypt(nonce, canonical(messages), header)
    _need(len(blob) <= MAX_BLOB, "that example is too long; split it up")
    return blob


def open_example(blob: bytes, identity: dict, ledger: str) -> list[dict]:
    head = len(SEALED_MAGIC) + 32
    end = head + KX_LEN + 12
    if len(blob) < end + 16 or blob[:head] != SEALED_MAGIC + bytes.fromhex(ledger):
        raise TokenError("not a sealed example for this ledger")
    try:
        key = S.accept(identity, blob[head:head + KX_LEN])
        plain = AESGCM(key).decrypt(blob[end - 12:end], blob[end:], blob[:end])
        return check_messages(json.loads(plain))
    except (InvalidTag, S.SealError, ValueError):
        raise TokenError("could not open that example: damaged, or sealed to another trainer") from None


def check_messages(messages) -> list[dict]:
    ok = isinstance(messages, list) and 2 <= len(messages) <= 64 and all(
        isinstance(m, dict) and set(m) == {"role", "content"} and m["role"] in ("system", "user", "assistant")
        and isinstance(m["content"], str) and m["content"].strip() for m in messages)
    _need(ok and messages[-1]["role"] == "assistant",
          'an example is a list of {"role", "content"} messages that ends with the assistant\'s answer')
    return messages


PRIVATE = [
    ("an email address", re.compile(r"[\w.+-]+@[\w-]+\.\w+")),
    ("a phone or card number", re.compile(r"(?<!\d)(?:\d[ .()-]*){10,19}(?!\d)")),
    ("a key or address", re.compile(r"\b(?:[0-9a-fA-F]{40,}|sk-[\w-]{16,}|gh[pousr]_\w{20,}|[1-9A-HJ-NP-Za-km-z]{90,})\b")),
    ("a private key", re.compile(r"PRIVATE KEY")),
]


def private_things(messages: list[dict]) -> list[str]:
    """Obvious private data only. It can't recognise a name or a seed phrase."""
    text = "\n".join(m["content"] for m in messages)
    return [what for what, pattern in PRIVATE if pattern.search(text)]


# ------------------------------------------------------------ rules
def split_pot(pot: int, scores: list[int]) -> list[int]:
    """In proportion to score; leftover atoms go by largest remainder, then order."""
    total = sum(scores)
    shares = [pot * s // total for s in scores]
    rank = sorted(range(len(scores)), key=lambda i: (-(pot * scores[i] % total), i))
    for i in rank[:pot - sum(shares)]:
        shares[i] += 1
    return shares


def anchor_lock(entry_hash: str) -> str:
    """The icelinker payout lock that notarizes a ledger up to this entry. No
    public key hashes to it, so whatever it earns is burned."""
    return digest(b"ANCHOR", bytes.fromhex(entry_hash))


@dataclass
class Example:
    owner: str
    size: int
    state: str = "waiting"   # waiting, accepted, rejected or withdrawn
    paid: int = 0


@dataclass
class State:
    genesis: dict = field(default_factory=dict)
    ledger: str = ""
    issuer: str = ""
    issuer_pub: str = ""
    balances: dict = field(default_factory=dict)
    nonces: dict = field(default_factory=dict)
    examples: dict = field(default_factory=dict)
    issued: int = 0
    hashes: list = field(default_factory=list)
    settled: list = field(default_factory=list)   # (seq, height, block)
    anchors: list = field(default_factory=list)   # (upto, height, block)

    @property
    def tip(self) -> str:
        return self.hashes[-1] if self.hashes else "0" * 64

    def next_settle_height(self) -> int:
        """Lowest block the next settlement may name; raises if it must wait for a notary."""
        if not self.settled:
            return 0
        seq = self.settled[-1][0]
        height = next((h for upto, h, _ in self.anchors if upto >= seq), None)
        _need(height is not None, "notarize the last settlement first: frozen token anchor")
        return height + self.genesis["gap"]

    def add(self, entry: dict) -> None:
        """Check one entry against every rule, then apply it."""
        _need(isinstance(entry, dict) and set(entry) == {"seq", "prev", "rec", "seal"}, "malformed ledger entry")
        rec, seq = entry["rec"], len(self.hashes)
        _need(entry["seq"] == seq and entry["prev"] == self.tip, "ledger entries are missing or out of order")
        self.check_record(rec)
        entry_hash = hash_entry(seq, entry["prev"], rec)
        issuer_pub = self.issuer_pub or rec["pub"]
        _need(_check_sig(issuer_pub, bytes.fromhex(entry_hash), entry["seal"], SIGN_CONTEXT + b"/SEAL"),
              f"entry {seq} is not sealed by the trainer")
        self._apply(rec["body"], rec["pub"], entry_hash)
        self.hashes.append(entry_hash)

    def check_record(self, rec: dict) -> None:
        """Signature, shape and rules, without changing anything."""
        _need(isinstance(rec, dict) and set(rec) == {"body", "pub", "sig"} and isinstance(rec["body"], dict)
              and isinstance(rec["pub"], str) and isinstance(rec["sig"], str), "malformed record")
        body = rec["body"]
        _need(_check_sig(rec["pub"], canonical(body), rec["sig"], SIGN_CONTEXT), "a record has a bad signature")
        kind = body.get("type")
        rule = getattr(self, f"_check_{kind}", None) if kind in FIELDS else None
        _need(rule is not None and set(body) == FIELDS[kind], "unknown or malformed record")
        who = address_of(rec["pub"])
        if kind == "genesis":
            _need(not self.hashes, "a ledger has one genesis")
        else:
            _need(self.hashes and body["ledger"] == self.ledger, "that record is for a different ledger")
            _need(kind not in ISSUER_ONLY or who == self.issuer, "only the trainer can do that")
        rule(body, who)

    def _check_genesis(self, b, who):
        _need(b["name"] == "Frozen AI" and b["symbol"] == "FZT", "not a Frozen AI token ledger")
        _need(b["network"] in ALLOWED_NETWORKS and _is_hash(b["network_id"]), "only the zero-value OM-REHEARSAL chain is allowed")
        _need(b["cap"] == CAP and b["pot"] == POT, "unexpected supply rules")
        _need(_is_int(b["gap"], 1), "bad settlement gap")
        _need(isinstance(b["train_pub"], str), "bad training key")
        try:
            S._parse_pub(S.unb64(b["train_pub"]))
        except (S.SealError, ValueError):
            raise TokenError("bad training key") from None

    def _check_contribute(self, b, who):
        _need(_is_hash(b["blob"]) and _is_int(b["size"], 1) and b["size"] <= MAX_BLOB, "bad contribution")
        _need(b["blob"] not in self.examples, "that example is already in the ledger")

    def _check_withdraw(self, b, who):
        ex = self.examples.get(b["blob"]) if _is_hash(b["blob"]) else None
        _need(ex is not None and ex.owner == who, "only the person who gave an example can withdraw it")
        _need(ex.state != "withdrawn", "that example is already withdrawn")

    def _check_transfer(self, b, who):
        _need(_is_hash(b["to"]) and _is_int(b["amount"], 1), "bad transfer")
        _need(type(b["nonce"]) is int and b["nonce"] == self.nonces.get(who, 0), "that transfer was already used or is out of order")
        _need(self.balances.get(who, 0) >= b["amount"], "not enough FZT")

    def _check_reject(self, b, who):
        _need(_is_hash(b["blob"]) and b["blob"] in self.examples and self.examples[b["blob"]].state == "waiting",
              "that example is not waiting for review")

    def _check_settle(self, b, who):
        rows = b["accepted"]
        _need(isinstance(rows, list) and 1 <= len(rows) <= 4096 and _is_int(b["height"]) and _is_hash(b["block"]), "bad settlement")
        _need(all(isinstance(r, list) and len(r) == 2 and _is_hash(r[0]) and _is_int(r[1], 1) and r[1] <= MAX_SCORE
                  for r in rows), "bad settlement scores")
        ids = [r[0] for r in rows]
        _need(ids == sorted(set(ids)), "settlement examples must be sorted and unique")
        _need(all(i in self.examples and self.examples[i].state == "waiting" for i in ids),
              "a settled example is unknown, withdrawn or already reviewed")
        low = self.next_settle_height()
        _need(b["height"] >= low, f"too early: the next settlement needs block {low} or later")
        _need(self.issued < CAP, "the whole supply is already issued")

    def _check_anchor(self, b, who):
        _need(_is_int(b["upto"]) and b["upto"] < len(self.hashes) and _is_int(b["height"], 1) and _is_hash(b["block"]), "bad anchor")
        last = self.anchors[-1] if self.anchors else (-1, 0, "")
        _need(b["upto"] > last[0] and b["height"] >= last[1], "anchors must move forward")
        covered = [h for seq, h, _ in self.settled if seq <= b["upto"]]
        _need(not covered or b["height"] > covered[-1], "an anchor must come after the block its settlement names")

    def _check_dataset(self, b, who):
        live = self.accepted()
        _need(live and b["count"] == len(live) and b["root"] == dataset_root(live), "that dataset does not match the ledger")

    def accepted(self) -> list[str]:
        return sorted(i for i, e in self.examples.items() if e.state == "accepted")

    def _apply(self, b, pub, entry_hash):
        kind, who = b["type"], address_of(pub)
        if kind == "genesis":
            self.genesis, self.ledger, self.issuer, self.issuer_pub = b, entry_hash, who, pub
        elif kind == "contribute":
            self.examples[b["blob"]] = Example(who, b["size"])
        elif kind == "withdraw":
            self.examples[b["blob"]].state = "withdrawn"
        elif kind == "reject":
            self.examples[b["blob"]].state = "rejected"
        elif kind == "transfer":
            self.nonces[who] = b["nonce"] + 1
            self.balances[who] -= b["amount"]
            self.balances[b["to"]] = self.balances.get(b["to"], 0) + b["amount"]
        elif kind == "settle":
            pot = min(POT, CAP - self.issued)
            for (blob, _), paid in zip(b["accepted"], split_pot(pot, [r[1] for r in b["accepted"]])):
                ex = self.examples[blob]
                ex.state, ex.paid = "accepted", paid
                self.balances[ex.owner] = self.balances.get(ex.owner, 0) + paid
            self.issued += pot
            self.settled.append((len(self.hashes), b["height"], b["block"]))
        elif kind == "anchor":
            self.anchors.append((b["upto"], b["height"], b["block"]))


FIELDS = {
    "genesis": {"type", "name", "symbol", "network", "network_id", "cap", "pot", "gap", "train_pub", "created"},
    "contribute": {"type", "ledger", "blob", "size"},
    "withdraw": {"type", "ledger", "blob"},
    "transfer": {"type", "ledger", "to", "amount", "nonce"},
    "reject": {"type", "ledger", "blob"},
    "settle": {"type", "ledger", "height", "block", "accepted"},
    "anchor": {"type", "ledger", "upto", "height", "block"},
    "dataset": {"type", "ledger", "root", "count"},
}
ISSUER_ONLY = {"reject", "settle", "anchor", "dataset"}


def hash_entry(seq: int, prev: str, rec: dict) -> str:
    return digest(b"ENTRY", canonical([seq, prev, rec]))


def blob_id(blob: bytes) -> str:
    return digest(b"BLOB", blob)


def dataset_root(blobs: list[str]) -> str:
    return digest(b"DATASET", canonical(blobs))


# ------------------------------------------------------------ the chain
def tip_block(port: int) -> tuple[str, int, str]:
    st = status(port)
    if st["network"] not in ALLOWED_NETWORKS:
        raise NodeError(f"that node runs {st['network']}; only OM-REHEARSAL is allowed")
    _need(st["next_height"] > 0, "the chain has no block yet; wait for the first one")
    return st["network_id"], st["next_height"] - 1, st["tip"]


def get_block(port: int, height: int) -> tuple[str, bytes]:
    """A block's id and bytes. The local node has already checked its contents."""
    raw = bytes.fromhex(rpc(port, f"get {height}"))
    _need(len(raw) > 104 and int.from_bytes(raw[8:16], "little") == height, "the node sent the wrong block")
    return hashlib.sha3_256(b"WAVENOTE_TAPE_A_HDR_V2" + raw[:104]).hexdigest(), raw


# ------------------------------------------------------------ the ledger folder
class Ledger:
    """ledger.jsonl plus blobs/, the still-encrypted examples."""

    def __init__(self, folder: Path):
        self.dir = Path(folder)
        self.file = self.dir / "ledger.jsonl"
        self.state = State()
        if not self.file.exists():
            raise TokenError(f"no token ledger in {self.dir}")
        for n, line in enumerate(self.file.read_text("utf-8").splitlines()):
            try:
                self.state.add(json.loads(line))
            except (TokenError, ValueError, KeyError, TypeError) as e:
                raise TokenError(f"ledger entry {n}: {e}") from None
        _need(self.state.hashes, "the ledger is empty")

    @classmethod
    def create(cls, folder: Path, vault, port: int, gap: int = GAP) -> "Ledger":
        folder = Path(folder)
        _need(not (folder / "ledger.jsonl").exists(), f"{folder} already has a token ledger")
        st = status(port)
        if st["network"] not in ALLOWED_NETWORKS:
            raise NodeError(f"that node runs {st['network']}; only OM-REHEARSAL is allowed")
        wallet = Wallet.from_vault(vault)
        rec = wallet.sign({
            "type": "genesis", "name": "Frozen AI", "symbol": "FZT", "network": st["network"],
            "network_id": st["network_id"], "cap": CAP, "pot": POT, "gap": gap,
            "train_pub": S.b64(S.public_key_bytes(training_identity(vault))), "created": int(time.time())})
        state, entry = State(), _entry(State(), rec, wallet)
        state.add(entry)
        (folder / "blobs").mkdir(parents=True, exist_ok=True)
        _write(folder / "ledger.jsonl", canonical(entry) + b"\n")
        return cls(folder)

    def append(self, rec: dict, wallet: Wallet) -> None:
        _need(wallet.address == self.state.issuer, "only the trainer's vault can add to this ledger")
        entry = _entry(self.state, rec, wallet)
        self.state.add(entry)
        with self.file.open("ab") as f:
            f.write(canonical(entry) + b"\n")
            f.flush()
            os.fsync(f.fileno())

    def blob_path(self, blob: str) -> Path:
        return self.dir / "blobs" / f"{blob}.fzts"

    def invite(self) -> dict:
        """What a contributor needs: the signed first entry, with the trainer's keys."""
        return json.loads(self.file.read_text("utf-8").splitlines()[0])

    # ---- trainer
    def receive(self, bundle: dict, vault) -> str:
        """Add a contribution, withdrawal or transfer that somebody sent."""
        _need(isinstance(bundle, dict) and bundle.get("kind") == "frozen-token-records-v1"
              and isinstance(bundle.get("records"), list), "not a Frozen AI token file")
        wallet, done, skipped = Wallet.from_vault(vault), 0, []
        for item in bundle["records"]:
            try:
                rec = item["rec"]
                self.state.check_record(rec)
                body = rec["body"]
                _need(body["type"] in ("contribute", "withdraw", "transfer"), "that kind of record can't be sent in")
                if body["type"] == "contribute":
                    blob = S.unb64(item["blob"])
                    _need(blob_id(blob) == body["blob"] and len(blob) == body["size"], "an example does not match its signed hash")
                    open_example(blob, training_identity(vault), self.state.ledger)
                    _write(self.blob_path(body["blob"]), blob)
                self.append(rec, wallet)
                if body["type"] == "withdraw":
                    self.blob_path(body["blob"]).unlink(missing_ok=True)
                done += 1
            except (TokenError, KeyError, TypeError, ValueError) as e:
                skipped.append(str(e))
        return f"Added {done} record(s)." + "".join(f"\nSkipped one: {why}" for why in skipped)

    def read(self, blob: str, vault) -> list[dict]:
        path = self.blob_path(blob)
        _need(path.exists(), f"the encrypted example {blob[:12]} is missing from this folder")
        raw = path.read_bytes()
        _need(blob_id(raw) == blob, f"the encrypted example {blob[:12]} was changed on disk")
        return open_example(raw, training_identity(vault), self.state.ledger)

    def waiting(self) -> list[str]:
        return [i for i, e in self.state.examples.items() if e.state == "waiting"]

    def _find(self, prefix: str) -> str:
        hits = [i for i in self.waiting() if i.startswith(prefix.lower())]
        _need(len(hits) == 1 and len(prefix) >= 6, f"{prefix!r} doesn't name one waiting example")
        return hits[0]

    def scores(self, blobs: list[str], vault) -> dict[str, int]:
        """New three-word phrases, up to MAX_SCORE. Copies of earlier text score 0.
        It measures novelty, not truth or quality: that is what the review is for."""
        seen = _seen(vault)
        out = {}
        for blob in blobs:
            fresh = _phrases(self.read(blob, vault), vault) - seen
            out[blob] = min(len(fresh), MAX_SCORE)
            seen |= fresh
        return out

    def settle(self, accept: list[str], vault, port: int) -> dict[str, int]:
        network_id, height, block = tip_block(port)
        _need(network_id == self.state.genesis["network_id"], "that node is on a different chain")
        low = self.state.next_settle_height()
        _need(height >= low, f"too early: the next settlement needs block {low}; the chain is at {height}")
        ids = list(dict.fromkeys(self._find(a) for a in accept))
        scores = self.scores(ids, vault)
        wallet, ledger = Wallet.from_vault(vault), self.state.ledger
        good = sorted((i, s) for i, s in scores.items() if s)
        _need(good, "nothing new in those examples, so there is nothing to pay for; reject them instead")
        # The phrases are kept as keyed fingerprints, so withdrawn text can't be sold twice.
        # Saved first: a crash after this can only underpay, never pay twice.
        texts = {i: _phrases(self.read(i, vault), vault) for i, _ in good}
        rec = wallet.sign({"type": "settle", "ledger": ledger, "height": height, "block": block,
                           "accepted": [[i, s] for i, s in good]})
        self.state.check_record(rec)
        vault.data["token_seen"] = sorted(_seen(vault).union(*texts.values()))
        vault.save()
        self.append(rec, wallet)
        for blob, score in scores.items():
            if not score:
                self.append(wallet.sign({"type": "reject", "ledger": ledger, "blob": blob}), wallet)
                self.blob_path(blob).unlink(missing_ok=True)
        return {i: self.state.examples[i].paid for i in scores}

    def reject(self, prefixes: list[str], vault) -> int:
        wallet = Wallet.from_vault(vault)
        for blob in [self._find(p) for p in prefixes]:
            self.append(wallet.sign({"type": "reject", "ledger": self.state.ledger, "blob": blob}), wallet)
            self.blob_path(blob).unlink(missing_ok=True)
        return len(prefixes)

    def find_anchor(self, port: int) -> dict | None:
        """The newest ledger entry already notarized on the chain, if not recorded yet."""
        network_id, top, _ = tip_block(port)
        _need(network_id == self.state.genesis["network_id"], "that node is on a different chain")
        done = self.state.anchors[-1] if self.state.anchors else (-1, 0, "")
        locks = [(seq, bytes.fromhex(anchor_lock(h))) for seq, h in enumerate(self.state.hashes) if seq > done[0]]
        low = max([done[1], 1] + [h + 1 for _, h, _ in self.state.settled[-1:]])
        for height in range(low, top + 1):
            block, raw = get_block(port, height)
            hits = [seq for seq, lock in locks if lock in raw]
            if hits:
                return {"type": "anchor", "ledger": self.state.ledger, "upto": max(hits), "height": height, "block": block}
        return None

    def export(self, out: Path, vault) -> int:
        """Decrypt the accepted examples for training and record which ones were used."""
        blobs = self.state.accepted()
        _need(blobs, "no accepted examples yet")
        rows = [json.dumps({"messages": self.read(b, vault)}, ensure_ascii=False) + "\n" for b in blobs]
        _write(Path(out), "".join(rows).encode("utf-8"))
        wallet = Wallet.from_vault(vault)
        self.append(wallet.sign({"type": "dataset", "ledger": self.state.ledger, "root": dataset_root(blobs),
                                 "count": len(blobs)}), wallet)
        return len(blobs)

    # ---- anyone
    def check_chain(self, port: int) -> int:
        """Check every block this ledger names against the reader's own node."""
        network_id, top, _ = tip_block(port)
        st = self.state
        _need(network_id == st.genesis["network_id"], "that node is on a different chain")
        named = [(h, b, None) for _, h, b in st.settled] + [(h, b, st.hashes[upto]) for upto, h, b in st.anchors]
        for height, block, entry_hash in named:
            _need(height <= top, f"the ledger names block {height}, which this node doesn't have yet")
            found, raw = get_block(port, height)
            _need(found == block, f"block {height} on this node is not the one the ledger names")
            _need(entry_hash is None or bytes.fromhex(anchor_lock(entry_hash)) in raw,
                  f"block {height} does not notarize this ledger")
        return len(named)


def _entry(state: State, rec: dict, wallet: Wallet) -> dict:
    seq, prev = len(state.hashes), state.tip
    return {"seq": seq, "prev": prev, "rec": rec, "seal": wallet.seal(hash_entry(seq, prev, rec))}


def _write(path: Path, data: bytes) -> None:
    """Private file, replaced in one step."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _seen(vault) -> set[str]:
    return set(vault.data.get("token_seen", []))


def _phrases(messages: list[dict], vault) -> set[str]:
    key = S.unb64(_trainer_secret(vault, "token_phrase_key", lambda: S.b64(secrets.token_bytes(32))))
    out = set()
    for m in messages:
        words = re.findall(r"\w+", m["content"].lower())
        for i in range(max(1, len(words) - 2) if words else 0):
            out.add(hmac.new(key, " ".join(words[i:i + 3]).encode(), hashlib.sha256).hexdigest()[:16])
    return out


# ------------------------------------------------------------ contributor side
def read_invite(entry: dict) -> State:
    """Check a trainer's invite. The caller still has to compare the code with the trainer."""
    st = State()
    st.add(entry)
    return st


def invite_code(st: State) -> str:
    return "-".join(st.ledger[i:i + 4] for i in range(0, 16, 4))


def bundle(records: list[dict]) -> dict:
    return {"kind": "frozen-token-records-v1", "records": records}


def contribute(examples: list[list[dict]], invite: State, vault) -> dict:
    wallet, items, mine = Wallet.from_vault(vault), [], []
    for messages in examples:
        blob = seal_example(check_messages(messages), S.unb64(invite.genesis["train_pub"]), invite.ledger)
        body = {"type": "contribute", "ledger": invite.ledger, "blob": blob_id(blob), "size": len(blob)}
        items.append({"rec": wallet.sign(body), "blob": S.b64(blob)})
        mine.append({"blob": body["blob"], "ledger": invite.ledger, "text": messages[-1]["content"][:80], "ts": time.time()})
    vault.data.setdefault("token_given", []).extend(mine)
    vault.save()
    return bundle(items)


def withdraw(prefix: str, vault) -> dict:
    hits = [g for g in vault.data.get("token_given", []) if g["blob"].startswith(prefix.lower())]
    _need(len(hits) == 1 and len(prefix) >= 6, f"{prefix!r} doesn't name one example you gave")
    return bundle([{"rec": Wallet.from_vault(vault).sign(
        {"type": "withdraw", "ledger": hits[0]["ledger"], "blob": hits[0]["blob"]})}])


def transfer(to: str, amount: int, state: State, vault) -> dict:
    wallet = Wallet.from_vault(vault)
    body = {"type": "transfer", "ledger": state.ledger, "to": to, "amount": amount, "nonce": state.nonces.get(wallet.address, 0)}
    rec = wallet.sign(body)
    state.check_record(rec)
    return bundle([{"rec": rec}])

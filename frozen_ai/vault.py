"""Per-user encrypted memory vault.

Everything a user teaches Frozen AI lives here, on their own device, encrypted
with a key derived from their passphrase (scrypt -> AES-256-GCM). The base
model never changes; this vault is the "learning". Nothing is pooled with
other users unless the owner exports it, or gives an example, on purpose.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

from .recall import BM25

VAULT_VERSION = 1
# scrypt cost. 2**15 is fine on a PC; old phones can pass light=True (2**14).
SCRYPT_N = 2 ** 15
SCRYPT_N_LIGHT = 2 ** 14
MAX_HISTORY = 400  # turns kept for recall; older turns are dropped


class VaultError(Exception):
    pass


class WrongPassphrase(VaultError):
    pass


def frozen_home() -> Path:
    return Path(os.environ.get("FROZEN_HOME", Path.home() / ".frozen-ai"))


def vault_path(user: str) -> Path:
    # The file name is a hash, so the user name is not visible on disk.
    digest = hashlib.sha256(user.encode("utf-8")).hexdigest()[:16]
    return frozen_home() / "vaults" / f"{digest}.vault"


def _b64(b: bytes) -> str:
    return base64.b64encode(b).decode("ascii")


def _unb64(s: str) -> bytes:
    return base64.b64decode(s.encode("ascii"))


def _derive(passphrase: str, salt: bytes, n: int) -> bytes:
    return Scrypt(salt=salt, length=32, n=n, r=8, p=1).derive(passphrase.encode("utf-8"))


@dataclass
class Vault:
    user: str
    path: Path
    _key: bytes
    _salt: bytes
    _n: int
    data: dict = field(default_factory=dict)
    _mtime: float = 0.0

    # ---------- open / create ----------
    @classmethod
    def create(cls, user: str, passphrase: str, light: bool = False, path: Path | None = None) -> "Vault":
        path = path or vault_path(user)
        if path.exists():
            raise VaultError(f"a vault for {user!r} already exists")
        if len(passphrase) < 8:
            raise VaultError("use a passphrase of at least 8 characters")
        n = SCRYPT_N_LIGHT if light else SCRYPT_N
        salt = secrets.token_bytes(16)
        v = cls(user=user, path=path, _key=_derive(passphrase, salt, n), _salt=salt, _n=n,
                data={"user": user, "facts": [], "history": [], "settings": {"share": False, "learn": True},
                      "created": time.time()})
        v.save()
        return v

    @classmethod
    def open(cls, user: str, passphrase: str, path: Path | None = None) -> "Vault":
        path = path or vault_path(user)
        if not path.exists():
            raise VaultError(f"no vault for {user!r}; run `frozen init` first")
        env = json.loads(path.read_text("utf-8"))
        if env.get("v") != VAULT_VERSION:
            raise VaultError("unsupported vault version")
        salt, n = _unb64(env["salt"]), int(env["n"])
        key = _derive(passphrase, salt, n)
        try:
            plain = AESGCM(key).decrypt(_unb64(env["nonce"]), _unb64(env["ct"]), b"frozen-ai-vault")
        except InvalidTag:
            raise WrongPassphrase("wrong passphrase (or the vault was tampered with)") from None
        data = json.loads(plain.decode("utf-8"))
        if data.get("user") != user:
            raise VaultError("vault belongs to a different user")
        return cls(user=user, path=path, _key=key, _salt=salt, _n=n, data=data, _mtime=path.stat().st_mtime_ns)

    @classmethod
    def open_or_create(cls, user: str, passphrase: str, **kw) -> "Vault":
        p = kw.get("path") or vault_path(user)
        return cls.open(user, passphrase, path=p) if p.exists() else cls.create(user, passphrase, **kw)

    def save(self) -> None:
        nonce = secrets.token_bytes(12)
        ct = AESGCM(self._key).encrypt(nonce, json.dumps(self.data).encode("utf-8"), b"frozen-ai-vault")
        env = {"v": VAULT_VERSION, "kdf": "scrypt", "n": self._n, "r": 8, "p": 1,
               "salt": _b64(self._salt), "nonce": _b64(nonce), "ct": _b64(ct)}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # atomic write so a crash never leaves a half-written vault
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".vault-")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(env, f)
        os.chmod(tmp, 0o600)
        os.replace(tmp, self.path)
        self._mtime = self.path.stat().st_mtime_ns

    def stale(self) -> bool:
        """True if another program (say the CLI) changed the vault file since we read it."""
        try:
            return self.path.stat().st_mtime_ns != self._mtime
        except OSError:
            return True

    # ---------- learning ----------
    @property
    def facts(self) -> list[dict]:
        return self.data["facts"]

    def teach(self, text: str, source: str = "user") -> dict:
        text = " ".join(text.split())
        if not text:
            raise VaultError("nothing to remember")
        for f in self.facts:  # no duplicates
            if f["text"].lower() == text.lower():
                return f
        fact = {"id": secrets.token_hex(4), "text": text, "source": source, "ts": time.time()}
        self.facts.append(fact)
        self.save()
        return fact

    def forget(self, ident_or_text: str) -> int:
        before = len(self.facts)
        key = ident_or_text.strip().lower()
        self.data["facts"] = [f for f in self.facts if f["id"] != key and key not in f["text"].lower()]
        removed = before - len(self.facts)
        if removed:
            self.save()
        return removed

    def add_turn(self, role: str, content: str) -> None:
        if not self.data["settings"].get("learn", True):
            return
        self.data["history"].append({"role": role, "content": content, "ts": time.time()})
        self.data["history"] = self.data["history"][-MAX_HISTORY:]
        self.save()

    def recall(self, query: str, k: int = 5) -> list[dict]:
        """Return the facts and past turns most related to the query."""
        items = [("fact", f["text"]) for f in self.facts]
        items += [("turn", f'{t["role"]}: {t["content"]}') for t in self.data["history"]]
        if not items:
            return []
        index = BM25([t for _, t in items])
        hits = index.search(query, k=k)
        return [{"kind": items[i][0], "text": items[i][1], "score": round(s, 3)} for i, s in hits]

    def recent(self, n: int = 6) -> list[dict]:
        return [{"role": t["role"], "content": t["content"]} for t in self.data["history"][-n:]]

    def wipe(self) -> None:
        self.data["facts"], self.data["history"] = [], []
        self.save()

    # ---------- encrypted tones: identity and paired channels ----------
    def identity(self) -> dict:
        from .seal import new_identity
        if "identity" not in self.data:
            self.data["identity"] = new_identity()
            self.save()
        return self.data["identity"]

    def add_channel(self, name: str, key: bytes) -> dict:
        from .seal import b64, channel_code, key_id
        ch = {"key": b64(key), "id": key_id(key).hex(), "code": channel_code(key), "ts": time.time()}
        self.data.setdefault("channels", {})[name] = ch
        self.save()
        return ch

    def channel(self, name: str) -> tuple[bytes, bytes]:
        from .seal import unb64
        ch = self.data.get("channels", {}).get(name)
        if not ch:
            raise VaultError(f"no paired channel named {name!r}")
        return unb64(ch["key"]), bytes.fromhex(ch["id"])

    def channel_keys(self) -> dict[bytes, bytes]:
        from .seal import unb64
        return {bytes.fromhex(c["id"]): unb64(c["key"]) for c in self.data.get("channels", {}).values()}

    # ---------- export (only ever on the owner's command) ----------
    def export_training(self, out: Path) -> int:
        """Write the owner's own data as chat-format JSONL for an optional
        personal LoRA adapter. The file is plain text: keep it on your device."""
        rows = []
        for f in self.facts:
            rows.append({"messages": [
                {"role": "user", "content": "What do you know about me?"},
                {"role": "assistant", "content": f["text"]}]})
        hist = self.data["history"]
        for a, b in zip(hist, hist[1:]):
            if a["role"] == "user" and b["role"] == "assistant":
                rows.append({"messages": [{"role": "user", "content": a["content"]},
                                          {"role": "assistant", "content": b["content"]}]})
        out.parent.mkdir(parents=True, exist_ok=True)
        with out.open("w", encoding="utf-8") as fh:
            for r in rows:
                fh.write(json.dumps(r, ensure_ascii=False) + "\n")
        os.chmod(out, 0o600)
        return len(rows)

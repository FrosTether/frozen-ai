"""Keep the base model frozen: pin a model file's SHA-256 and refuse to run a
file that has been swapped or modified. This is what stops someone from
quietly replacing the brain; learning happens only in each user's vault."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from .vault import frozen_home


def pins_path() -> Path:
    return frozen_home() / "pins.json"


def sha256_file(path: Path, chunk: int = 4 * 1024 * 1024) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(chunk)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def _load() -> dict:
    p = pins_path()
    return json.loads(p.read_text()) if p.exists() else {}


def pin(path: Path) -> str:
    digest = sha256_file(path)
    pins = _load()
    pins[path.name] = digest
    pins_path().parent.mkdir(parents=True, exist_ok=True)
    pins_path().write_text(json.dumps(pins, indent=2))
    return digest


def verify(path: Path) -> tuple[bool, str]:
    pins = _load()
    want = pins.get(path.name)
    if not want:
        return False, f"{path.name} is not pinned yet; run `frozen pin {path}` once on a copy you trust"
    got = sha256_file(path)
    return (got == want), (f"OK {got}" if got == want else f"MISMATCH: expected {want}, got {got}")

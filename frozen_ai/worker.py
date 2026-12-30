"""Validator-worker registration manifests and Ed25519-signed inference receipts.

Keeps LLM inference strictly off-chain while giving FrostAIGPT and FrostQore a
way to verify a worker signature over operator-declared model metadata and
observed inference metadata. A signature is not proof of model execution,
validator membership, token counts, or enclave attestation. Receipts are private.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import stat
import tempfile
import time
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519

from .node import ALLOWED_NETWORKS, NodeError
from .vault import frozen_home

Tier = Literal["public"]
_HEX64 = re.compile(r"[0-9a-f]{64}")
_MANIFEST_KIND = "frozen-worker-manifest-v1"
_RECEIPT_KIND = "frozen-inference-receipt-v1"


def _validate_model(network: str, model_name: str, model_sha256: str) -> None:
    if not isinstance(network, str) or network not in ALLOWED_NETWORKS:
        raise NodeError("only zero-value OM-REHEARSAL is enabled")
    if not isinstance(model_name, str) or not model_name.strip():
        raise ValueError("model name is required")
    if not isinstance(model_sha256, str) or not _HEX64.fullmatch(model_sha256):
        raise ValueError("model SHA-256 must be 64 lowercase hexadecimal digits")


def _validate_manifest(network, model_name, model_sha256, endpoint, tier, price):
    _validate_model(network, model_name, model_sha256)
    if tier != "public":
        raise ValueError("confidential enclave tier requires attestation and is not enabled")
    if not isinstance(endpoint, str):
        raise ValueError("invalid worker endpoint")
    url = urlsplit(endpoint)
    if url.scheme not in ("http", "https") or not url.hostname or url.username or url.password or url.query or url.fragment:
        raise ValueError("invalid worker endpoint")
    if type(price) not in (int, float) or not math.isfinite(price) or price < 0:
        raise ValueError("invalid non-binding rehearsal price")


def _validate_counts(input_tokens, output_tokens):
    if any(type(n) is not int or n < 0 for n in (input_tokens, output_tokens)):
        raise ValueError("token counts must be non-negative integers")


def _canonical(obj: dict) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


class WorkerIdentity:
    """Persistent Ed25519 identity for a Frozen AI validator worker."""

    def __init__(self, private_key: ed25519.Ed25519PrivateKey):
        self._priv = private_key
        pub = private_key.public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
        self.pubkey_hex: str = pub.hex()
        self.worker_id: str = hashlib.sha256(pub).hexdigest()[:24]

    @classmethod
    def generate(cls) -> "WorkerIdentity":
        return cls(ed25519.Ed25519PrivateKey.generate())

    @classmethod
    def load_or_create(cls, path: Path | None = None) -> "WorkerIdentity":
        p = path or (frozen_home() / "worker_key.pem")
        def load():
            fd = os.open(p, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
            with os.fdopen(fd, "rb") as f:
                meta = os.fstat(f.fileno())
                if not stat.S_ISREG(meta.st_mode) or (os.name == "posix" and
                        (meta.st_uid != os.getuid() or meta.st_mode & 0o077)):
                    raise ValueError("worker key must be a private regular file owned by this user (0600)")
                key = serialization.load_pem_private_key(f.read(4096), password=None)
            if not isinstance(key, ed25519.Ed25519PrivateKey):
                raise ValueError("worker_key.pem is not an Ed25519 key")
            return cls(key)

        try:
            return load()
        except FileNotFoundError:
            pass
        ident = cls.generate()
        p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        pem = ident._priv.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )
        # Publish an already-written 0600 key atomically, never replace another
        # process's identity. A failure leaves no partially written key.
        fd, name = tempfile.mkstemp(prefix=".worker-key-", dir=p.parent)
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(pem)
                f.flush()
                os.fsync(f.fileno())
            try:
                os.link(name, p)
            except FileExistsError:
                return load()
            return ident
        finally:
            os.unlink(name)

    def sign(self, payload: dict) -> str:
        return self._priv.sign(_canonical(payload)).hex()


def verify_signature(pubkey_hex: str, payload: dict, sig_hex: str) -> bool:
    try:
        pub = ed25519.Ed25519PublicKey.from_public_bytes(bytes.fromhex(pubkey_hex))
        pub.verify(bytes.fromhex(sig_hex), _canonical(payload))
        return True
    except (TypeError, ValueError, InvalidSignature, OverflowError):
        return False


@dataclass
class WorkerManifest:
    worker_id: str
    pubkey_hex: str
    endpoint: str
    tier: Tier
    model_name: str
    model_sha256: str
    network: str = "OM-REHEARSAL"
    node_tip: str | None = None
    price_qoin_per_1k_tokens: float = 0.0
    issued_at: int = 0
    signature: str = ""
    kind: str = _MANIFEST_KIND
    proof_level: str = "self_attested"

    def unsigned_body(self) -> dict:
        d = asdict(self)
        d.pop("signature", None)
        return d

    def to_dict(self) -> dict:
        return asdict(self)


def build_manifest(
    ident: WorkerIdentity,
    *,
    endpoint: str,
    model_name: str,
    model_sha256: str,
    tier: Tier = "public",
    network: str = "OM-REHEARSAL",
    node_tip: str | None = None,
    price_qoin_per_1k_tokens: float = 0.0,
) -> WorkerManifest:
    _validate_manifest(network, model_name, model_sha256, endpoint, tier, price_qoin_per_1k_tokens)
    m = WorkerManifest(
        worker_id=ident.worker_id,
        pubkey_hex=ident.pubkey_hex,
        endpoint=endpoint,
        tier=tier,
        model_name=model_name,
        model_sha256=model_sha256,
        network=network,
        node_tip=node_tip,
        price_qoin_per_1k_tokens=price_qoin_per_1k_tokens,
        issued_at=int(time.time()),
    )
    m.signature = ident.sign(m.unsigned_body())
    return m


def _verify_body(d: dict, expected_pubkey: str | None) -> bool:
    sig = d.pop("signature", "")
    pub = d.get("pubkey_hex", "")
    if not isinstance(pub, str) or not _HEX64.fullmatch(pub):
        return False
    if expected_pubkey is not None and pub != expected_pubkey:
        return False
    if d.get("worker_id") != hashlib.sha256(bytes.fromhex(pub)).hexdigest()[:24]:
        return False
    return verify_signature(pub, d, sig)


def verify_manifest(manifest: dict | WorkerManifest, *, expected_pubkey: str | None = None) -> bool:
    """Check the signed schema; supply a separately trusted key for identity."""
    try:
        d = manifest.to_dict() if isinstance(manifest, WorkerManifest) else dict(manifest)
        if set(d) != set(WorkerManifest.__dataclass_fields__) or d["kind"] != _MANIFEST_KIND or d["proof_level"] != "self_attested":
            return False
        _validate_manifest(d["network"], d["model_name"], d["model_sha256"], d["endpoint"], d["tier"], d["price_qoin_per_1k_tokens"])
        if type(d["issued_at"]) is not int or d["issued_at"] <= 0:
            return False
        return _verify_body(d, expected_pubkey)
    except (TypeError, ValueError, NodeError, OverflowError):
        return False


@dataclass
class InferenceReceipt:
    receipt_id: str
    worker_id: str
    pubkey_hex: str
    request_id: str
    model_name: str
    model_sha256: str
    input_tokens: int
    output_tokens: int
    prompt_sha256: str
    output_sha256: str
    network: str = "OM-REHEARSAL"
    node_tip: str | None = None
    timestamp: int = 0
    signature: str = ""
    kind: str = _RECEIPT_KIND
    proof_level: str = "self_attested"
    count_method: str = "estimated_input_chars_and_output_stream_pieces"

    def unsigned_body(self) -> dict:
        d = asdict(self)
        d.pop("signature", None)
        return d

    def to_dict(self) -> dict:
        return asdict(self)


def sign_receipt(
    ident: WorkerIdentity,
    *,
    request_id: str,
    model_name: str,
    model_sha256: str,
    prompt_text: str,
    output_text: str,
    input_tokens: int,
    output_tokens: int,
    network: str = "OM-REHEARSAL",
    node_tip: str | None = None,
) -> InferenceReceipt:
    _validate_model(network, model_name, model_sha256)
    _validate_counts(input_tokens, output_tokens)
    if not isinstance(request_id, str) or not request_id:
        raise ValueError("request ID is required")
    r = InferenceReceipt(
        receipt_id="rcpt-" + uuid.uuid4().hex[:16],
        worker_id=ident.worker_id,
        pubkey_hex=ident.pubkey_hex,
        request_id=request_id,
        model_name=model_name,
        model_sha256=model_sha256,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        prompt_sha256=hashlib.sha256(prompt_text.encode("utf-8")).hexdigest(),
        output_sha256=hashlib.sha256(output_text.encode("utf-8")).hexdigest(),
        network=network,
        node_tip=node_tip,
        timestamp=int(time.time()),
    )
    r.signature = ident.sign(r.unsigned_body())
    return r


def verify_receipt(receipt: dict | InferenceReceipt, *, expected_pubkey: str | None = None) -> bool:
    """Validate a private signed receipt, not proof of inference or settlement."""
    try:
        d = receipt.to_dict() if isinstance(receipt, InferenceReceipt) else dict(receipt)
        if set(d) != set(InferenceReceipt.__dataclass_fields__) or d["kind"] != _RECEIPT_KIND or d["proof_level"] != "self_attested":
            return False
        if d["count_method"] != "estimated_input_chars_and_output_stream_pieces":
            return False
        _validate_model(d["network"], d["model_name"], d["model_sha256"])
        _validate_counts(d["input_tokens"], d["output_tokens"])
        if not all(isinstance(d[k], str) and _HEX64.fullmatch(d[k]) for k in ("prompt_sha256", "output_sha256")):
            return False
        if (type(d["timestamp"]) is not int or d["timestamp"] <= 0 or
                not isinstance(d["request_id"], str) or not d["request_id"] or
                not isinstance(d["receipt_id"], str) or not re.fullmatch(r"rcpt-[0-9a-f]{16}", d["receipt_id"])):
            return False
        return _verify_body(d, expected_pubkey)
    except (TypeError, ValueError, NodeError, OverflowError):
        return False

"""Encrypted tones.

The tones themselves are only an encoding (like Morse code): anyone with the
decoder can read plain tones. Sealing encrypts the answer first, so the sound
only carries locked bytes.

Two ways to share a key:

* passphrase - both devices know the same passphrase (scrypt -> AES-256-GCM).
* channel    - two devices pair once with a hybrid post-quantum key exchange
               (X25519 + ML-KEM-768, the NIST standard, combined with HKDF).
               Each sealed answer then costs only 36 extra bytes of sound, so
               it stays short enough for a speaker and a mic.

AES-256-GCM is authenticated: a changed or forged tone stream fails to open
instead of producing wrong text. ML-KEM's big ciphertext (1088 bytes) is only
sent once, at pairing, because at ~12 bytes a second of sound it would add
about 90 seconds to every message.
"""
from __future__ import annotations

import base64
import hashlib
import secrets
import struct

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import mlkem, x25519
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

MAGIC = b"FZ1"
MODE_PASS = 1
MODE_CHANNEL = 2
PUB_MAGIC = b"FZPK1"
KX_MAGIC = b"FZKX1"
PASS_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"  # no look-alikes


class SealError(Exception):
    pass


# ------------------------------------------------------------ token packing
def pack_tokens(tokens: list[str]) -> bytes:
    out = bytearray()
    for t in tokens:
        b = t.encode("utf-8")
        n = len(b)
        while True:  # varint length prefix keeps token boundaries
            byte = n & 0x7F
            n >>= 7
            out.append(byte | (0x80 if n else 0))
            if not n:
                break
        out += b
    return bytes(out)


def unpack_tokens(data: bytes) -> list[str]:
    toks, i = [], 0
    while i < len(data):
        n = shift = 0
        while True:
            byte = data[i]
            i += 1
            n |= (byte & 0x7F) << shift
            shift += 7
            if not byte & 0x80:
                break
        toks.append(data[i:i + n].decode("utf-8"))
        i += n
    return toks


def is_sealed(blob: bytes) -> bool:
    return blob[:3] == MAGIC and len(blob) > 4 and blob[3] in (MODE_PASS, MODE_CHANNEL)


# ------------------------------------------------------------ sealing
def check_new_passphrase(passphrase: str) -> None:
    """A saved file can be guessed at offline forever, so new ones need more than
    a short password. Opening older files isn't affected."""
    if not isinstance(passphrase, str) or len(passphrase) < 16 or len(set(passphrase)) < 8:
        raise SealError("Use a tone passphrase of at least 16 characters, with at least 8 different ones.")


def new_passphrase() -> str:
    """28 random characters, about 138 bits."""
    return "-".join("".join(secrets.choice(PASS_ALPHABET) for _ in range(4)) for _ in range(7))


def seal_with_passphrase(tokens: list[str], passphrase: str, n_log2: int = 14) -> bytes:
    check_new_passphrase(passphrase)
    salt, nonce = secrets.token_bytes(16), secrets.token_bytes(12)
    key = Scrypt(salt=salt, length=32, n=2 ** n_log2, r=8, p=1).derive(passphrase.encode("utf-8"))
    header = MAGIC + bytes([MODE_PASS, n_log2]) + salt + nonce
    return header + AESGCM(key).encrypt(nonce, pack_tokens(tokens), header)


def seal_with_channel(tokens: list[str], key: bytes, key_id: bytes) -> bytes:
    nonce = secrets.token_bytes(12)
    header = MAGIC + bytes([MODE_CHANNEL]) + key_id + nonce
    return header + AESGCM(key).encrypt(nonce, pack_tokens(tokens), header)


def open_sealed(blob: bytes, passphrase: str | None = None, channels: dict[bytes, bytes] | None = None) -> list[str]:
    if not is_sealed(blob):
        raise SealError("not a sealed Frozen AI message")
    mode = blob[3]
    try:
        if mode == MODE_PASS:
            if passphrase is None:
                raise SealError("this message is locked with a passphrase")
            n_log2, salt, nonce = blob[4], blob[5:21], blob[21:33]
            if not 10 <= n_log2 <= 20:
                raise SealError("bad header")
            key = Scrypt(salt=salt, length=32, n=2 ** n_log2, r=8, p=1).derive(passphrase.encode("utf-8"))
            return unpack_tokens(AESGCM(key).decrypt(nonce, blob[33:], blob[:33]))
        key_id, nonce = blob[4:8], blob[8:20]
        key = (channels or {}).get(key_id)
        if key is None:
            raise SealError("this message is for a channel this vault isn't paired with")
        return unpack_tokens(AESGCM(key).decrypt(nonce, blob[20:], blob[:20]))
    except InvalidTag:
        raise SealError("could not unlock: wrong key, or the sound was changed or damaged") from None


# ------------------------------------------------------------ pairing (hybrid post-quantum)
def new_identity() -> dict:
    return {"x25519": base64.b64encode(x25519.X25519PrivateKey.generate().private_bytes_raw()).decode(),
            "mlkem768": base64.b64encode(mlkem.MLKEM768PrivateKey.generate().private_bytes_raw()).decode()}


def _ident_keys(ident: dict):
    x = x25519.X25519PrivateKey.from_private_bytes(base64.b64decode(ident["x25519"]))
    k = mlkem.MLKEM768PrivateKey.from_seed_bytes(base64.b64decode(ident["mlkem768"]))
    return x, k


def public_key_bytes(ident: dict) -> bytes:
    x, k = _ident_keys(ident)
    return PUB_MAGIC + x.public_key().public_bytes_raw() + k.public_key().public_bytes_raw()


def _parse_pub(pub: bytes):
    if pub[:5] != PUB_MAGIC or len(pub) != 5 + 32 + 1184:
        raise SealError("that isn't a Frozen AI public key")
    return (x25519.X25519PublicKey.from_public_bytes(pub[5:37]),
            mlkem.MLKEM768PublicKey.from_public_bytes(pub[37:]))


def _derive_channel(ss_x: bytes, ss_k: bytes, responder_pub: bytes, kx: bytes) -> bytes:
    info = b"frozen-ai channel v1" + hashlib.sha256(responder_pub + kx).digest()
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=info).derive(ss_x + ss_k)


def join(their_pub: bytes) -> tuple[bytes, bytes]:
    """Start a pairing. Returns (channel key, handshake bytes to send them)."""
    their_x, their_k = _parse_pub(their_pub)
    eph = x25519.X25519PrivateKey.generate()
    ss_x = eph.exchange(their_x)
    ss_k, ct = their_k.encapsulate()
    kx = KX_MAGIC + eph.public_key().public_bytes_raw() + ct
    return _derive_channel(ss_x, ss_k, their_pub, kx), kx


def accept(ident: dict, kx: bytes) -> bytes:
    """Finish a pairing from their handshake. Returns the same channel key."""
    if kx[:5] != KX_MAGIC or len(kx) != 5 + 32 + 1088:
        raise SealError("that isn't a Frozen AI handshake")
    x, k = _ident_keys(ident)
    ss_x = x.exchange(x25519.X25519PublicKey.from_public_bytes(kx[5:37]))
    ss_k = k.decapsulate(kx[37:])
    return _derive_channel(ss_x, ss_k, public_key_bytes(ident), kx)


def key_id(key: bytes) -> bytes:
    return hashlib.sha256(b"frozen-ai key id" + key).digest()[:4]


def channel_code(key: bytes) -> str:
    """Short code both devices should show. If they differ, someone is in the middle."""
    h = hashlib.sha256(b"frozen-ai check" + key).hexdigest()[:12]
    return "-".join(h[i:i + 4] for i in range(0, 12, 4))


def b64(b: bytes) -> str:
    return base64.b64encode(b).decode()


def unb64(s: str) -> bytes:
    return base64.b64decode(s)


_ = struct  # reserved for future header fields

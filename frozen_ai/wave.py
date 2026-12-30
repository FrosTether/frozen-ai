"""Token-to-wave output.

Two modes:

* "data"  - lossless. Every token the model streams is turned into sine tones
            (16-tone MFSK: each UTF-8 byte becomes two tones, one per 4-bit
            nibble, and a separator tone marks the end of each token). The WAV
            can be decoded back to the exact text and token boundaries, so it
            works as a sound channel between devices (phone speaker -> mic,
            an ESP32 buzzer, a radio).
* "music" - for listening only. Each token picks a note on a pentatonic scale.
            Not decodable.

Plain Python (math/wave/struct) so it runs on old Androids (Termux) and small
Linux boards. numpy is used for speed when it is installed.

Note: this is a classical audio waveform, not a quantum wave function. A
regular computer can't produce a real quantum state; the model still picks
one token at a time and we render that token as sound afterwards.
"""
from __future__ import annotations

import hashlib
import math
import struct
import wave as _wavemod
import zlib
from dataclasses import dataclass
from typing import Iterable

try:  # optional speed-up
    import numpy as _np
except Exception:  # pragma: no cover
    _np = None


@dataclass(frozen=True)
class WaveConfig:
    rate: int = 16000          # Hz; low enough for IoT boards and phone mics
    symbol_s: float = 0.04     # 40 ms per tone -> 25 tones/s -> ~12 bytes/s
    base_hz: float = 1000.0    # nibble 0
    step_hz: float = 125.0     # spacing (multiple of 1/symbol_s keeps tones orthogonal)
    amp: float = 0.6
    ramp_s: float = 0.003      # soft edges so tones don't click

    @property
    def n(self) -> int:
        return int(round(self.rate * self.symbol_s))

    def nibble_hz(self, i: int) -> float:
        return self.base_hz + self.step_hz * i

    @property
    def sep_hz(self) -> float:
        return self.base_hz + self.step_hz * 18     # 3250 Hz by default

    @property
    def start_hz(self) -> float:
        return self.base_hz + self.step_hz * 20     # 3500 Hz

    @property
    def end_hz(self) -> float:
        return self.base_hz + self.step_hz * 22     # 3750 Hz

    def alphabet(self) -> list[float]:
        return [self.nibble_hz(i) for i in range(16)] + [self.sep_hz, self.start_hz, self.end_hz]


DEFAULT = WaveConfig()
FAST = WaveConfig(symbol_s=0.02, step_hz=150.0)  # 50 tones/s, wants a clean channel


# ---------------------------------------------------------------- synthesis
def _tone(freq: float, n: int, cfg: WaveConfig) -> list[float]:
    ramp = max(1, int(cfg.rate * cfg.ramp_s))
    out = []
    w = 2 * math.pi * freq / cfg.rate
    for k in range(n):
        env = 1.0
        if k < ramp:
            env = 0.5 - 0.5 * math.cos(math.pi * k / ramp)
        elif k >= n - ramp:
            env = 0.5 - 0.5 * math.cos(math.pi * (n - 1 - k) / ramp)
        out.append(cfg.amp * env * math.sin(w * k))
    return out


def token_symbols(token: str) -> list[int]:
    """Symbol indexes for one token: nibbles 0-15, then 16 (separator)."""
    syms = []
    for byte in token.encode("utf-8"):
        syms += [byte >> 4, byte & 0x0F]
    syms.append(16)
    return syms


def encode_tokens(tokens: Iterable[str], cfg: WaveConfig = DEFAULT) -> list[float]:
    """Lossless: tokens -> PCM samples in [-1, 1]."""
    alpha = cfg.alphabet()
    cache: dict[int, list[float]] = {}

    def sym(i: int) -> list[float]:
        if i not in cache:
            cache[i] = _tone(alpha[i], cfg.n, cfg)
        return cache[i]

    pcm = [0.0] * cfg.n                  # a little silence first
    pcm += sym(17) + sym(17)             # start marker
    for t in tokens:
        for s in token_symbols(t):
            pcm += sym(s)
    pcm += sym(18) + sym(18)             # end marker
    pcm += [0.0] * cfg.n
    return pcm


def encode_bytes(data: bytes, cfg: WaveConfig = DEFAULT) -> list[float]:
    """Raw bytes (for example a sealed, encrypted answer) -> tones."""
    alpha = cfg.alphabet()
    cache: dict[int, list[float]] = {}

    def sym(i: int) -> list[float]:
        if i not in cache:
            cache[i] = _tone(alpha[i], cfg.n, cfg)
        return cache[i]

    pcm = [0.0] * cfg.n + sym(17) + sym(17)
    for byte in data:
        pcm += sym(byte >> 4) + sym(byte & 0x0F)
    pcm += sym(16) + sym(18) + sym(18) + [0.0] * cfg.n
    return pcm


# ---------------------------------------------------------------- compact
# "compact" mode: the fewest tones for a text answer. The text is deflated
# with a preset dictionary of common words (both sides ship the same one, so
# short answers shrink too), and token separators are dropped. Every byte is
# still 2 tones, so fewer bytes means fewer tones and a shorter sound.
COMPACT_MAGIC = b"FZC"
_COMPACT_RAW, _COMPACT_DEFLATE = 0, 1
# Version 1 of the shared dictionary. Never edit it: old WAVs need it to decode.
# Add a new version (and a new mode byte) instead.
_ZDICT_V1 = (
    " the of and to a in is it you that he was for on are with as I his they be at one have this from or had by"
    " not but what all were we when your can said there use an each which she do how their if will up other about"
    " out many then them these so some her would make like him into time has look two more write go see number no"
    " way could people my than first water been call who oil its now find long down day did get come made may part"
    " because answer question model Frozen AI Gemini Claude Grok GTA crew Frost user private vault device token"
    " should would could think know need want also just only very really here there where why how what when\n. , ? !"
).encode("utf-8")


def pack_compact(text: str) -> bytes:
    raw = text.encode("utf-8")
    c = zlib.compressobj(9, zlib.DEFLATED, -15, zdict=_ZDICT_V1)
    packed = c.compress(raw) + c.flush()
    if len(packed) < len(raw):
        return COMPACT_MAGIC + bytes([_COMPACT_DEFLATE]) + packed
    return COMPACT_MAGIC + bytes([_COMPACT_RAW]) + raw


def is_compact(blob: bytes) -> bool:
    return blob[:3] == COMPACT_MAGIC and len(blob) >= 4 and blob[3] in (_COMPACT_RAW, _COMPACT_DEFLATE)


def unpack_compact(blob: bytes) -> str:
    if not is_compact(blob):
        raise ValueError("not a compact Frozen AI wave")
    body = blob[4:]
    if blob[3] == _COMPACT_DEFLATE:
        d = zlib.decompressobj(-15, zdict=_ZDICT_V1)
        try:
            body = d.decompress(body) + d.flush()
        except zlib.error as e:
            raise ValueError(f"compact wave is damaged: {e}") from e
    return body.decode("utf-8", errors="replace")


def encode_compact(text: str, cfg: "WaveConfig" = None) -> list[float]:
    """Fewest tones for a text: deflate + preset dictionary, no token separators."""
    return encode_bytes(pack_compact(text), cfg or DEFAULT)


_PENTA = [0, 2, 4, 7, 9]  # major pentatonic


def music_tokens(tokens: Iterable[str], rate: int = 16000, note_s: float = 0.12) -> list[float]:
    """For listening only: each token becomes a note picked from its hash."""
    cfg = WaveConfig(rate=rate, ramp_s=0.01, amp=0.5)
    n = int(rate * note_s)
    pcm: list[float] = []
    for t in tokens:
        h = hashlib.sha256(t.encode("utf-8")).digest()[0]
        semis = _PENTA[h % 5] + 12 * ((h // 5) % 2)
        freq = 220.0 * 2 ** (semis / 12)
        pcm += _tone(freq, n, cfg)
    return pcm


# ---------------------------------------------------------------- analysis
def _energies(block, freqs, rate):
    """Goertzel energy of each frequency in one block of samples."""
    if _np is not None:
        x = _np.asarray(block, dtype=float)
        k = _np.arange(len(x))
        res = []
        for f in freqs:
            w = 2 * math.pi * f / rate
            c = float(_np.dot(x, _np.cos(w * k)))
            s = float(_np.dot(x, _np.sin(w * k)))
            res.append(c * c + s * s)
        return res
    res = []
    for f in freqs:
        coeff = 2 * math.cos(2 * math.pi * f / rate)
        s1 = s2 = 0.0
        for v in block:
            s0 = v + coeff * s1 - s2
            s2, s1 = s1, s0
        res.append(s1 * s1 + s2 * s2 - coeff * s1 * s2)
    return res


def _classify(block, alpha, rate) -> tuple[int, float]:
    e = _energies(block, alpha, rate)
    best = max(range(len(e)), key=e.__getitem__)
    total = sum(e) or 1.0
    return best, e[best] / total


def decode_chunks(pcm: list[float], cfg: WaveConfig = DEFAULT) -> list[bytes]:
    """Decode tones into the byte chunks between separator tones (also after
    some noise, a gain change or a shifted start)."""
    alpha = cfg.alphabet()
    n = cfg.n
    step = max(1, n // 16)
    # 1) find the start marker: best-aligned window where tone 17 dominates
    start, best_q = None, 0.0
    limit = len(pcm) - 2 * n
    pos = 0
    while pos < limit:
        idx, q = _classify(pcm[pos:pos + n], alpha, cfg.rate)
        if idx == 17 and q > 0.5:
            for off in range(pos, min(pos + n, limit), step):
                i2, q2 = _classify(pcm[off:off + n], alpha, cfg.rate)
                if i2 == 17 and q2 > best_q:
                    start, best_q = off, q2
            break
        pos += step
    if start is None:
        raise ValueError("no Frozen AI start tone found")
    pos = start
    while pos + n <= len(pcm) and _classify(pcm[pos:pos + n], alpha, cfg.rate)[0] == 17:
        pos += n
    # 2) read symbols until the end marker
    chunks: list[bytes] = []
    buf = bytearray()
    nib: list[int] = []
    while pos + n <= len(pcm):
        idx, _q = _classify(pcm[pos:pos + n], alpha, cfg.rate)
        pos += n
        if idx == 18:
            break
        if idx == 17:
            continue
        if idx == 16:
            chunks.append(bytes(buf))
            buf.clear()
            nib.clear()
            continue
        nib.append(idx)
        if len(nib) == 2:
            buf.append((nib[0] << 4) | nib[1])
            nib.clear()
    return chunks


def decode_tokens(pcm: list[float], cfg: WaveConfig = DEFAULT) -> list[str]:
    """Lossless decode of `encode_tokens` output."""
    return [c.decode("utf-8", errors="replace") for c in decode_chunks(pcm, cfg)]


def decode_bytes(pcm: list[float], cfg: WaveConfig = DEFAULT) -> bytes:
    """Decode `encode_bytes` output."""
    return b"".join(decode_chunks(pcm, cfg))


# ---------------------------------------------------------------- WAV files
def _p(path):
    return path if hasattr(path, "read") or hasattr(path, "write") else str(path)


def write_wav(path, pcm: list[float], rate: int = 16000) -> None:
    with _wavemod.open(_p(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"".join(struct.pack("<h", int(max(-1.0, min(1.0, v)) * 32767)) for v in pcm))


def wav_bytes(pcm: list[float], rate: int = 16000) -> bytes:
    import io
    bio = io.BytesIO()
    write_wav(bio, pcm, rate)
    return bio.getvalue()


def read_wav(path) -> tuple[list[float], int]:
    with _wavemod.open(_p(path), "rb") as w:
        rate, ch, width = w.getframerate(), w.getnchannels(), w.getsampwidth()
        frames = w.readframes(w.getnframes())
    if width != 2:
        raise ValueError("expected 16-bit WAV")
    vals = struct.unpack("<%dh" % (len(frames) // 2), frames)
    if ch > 1:  # mix to mono
        vals = [sum(vals[i:i + ch]) / ch for i in range(0, len(vals), ch)]
    return [v / 32768.0 for v in vals], rate


def config_for_rate(rate: int, fast: bool = False) -> WaveConfig:
    base = FAST if fast else DEFAULT
    return WaveConfig(rate=rate, symbol_s=base.symbol_s, base_hz=base.base_hz, step_hz=base.step_hz,
                      amp=base.amp, ramp_s=base.ramp_s)

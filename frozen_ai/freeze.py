"""Opt-in pre-send hold for local, user-initiated chats."""
from __future__ import annotations

import os
import tempfile
import time
from pathlib import Path

from . import seal, wave

HOLD_SECONDS = 8
# The tone codec expands every byte into 1,280 samples in memory.
MAX_PROMPT_BYTES = 1024
FORMATS = {"wav": wave.wav_bytes, "opus": wave.opus_bytes}


def freeze_prompt(prompt: str, passphrase: str, directory: Path, fmt: str = "wav") -> Path:
    """Publish only an encrypted sound file that round-trips to the exact prompt."""
    if fmt not in FORMATS:
        raise ValueError("Choose wav or opus.")
    if not prompt.strip() or len(prompt.encode("utf-8")) > MAX_PROMPT_BYTES:
        raise ValueError(f"Use a nonempty prompt of at most {MAX_PROMPT_BYTES} UTF-8 bytes.")

    deadline = time.monotonic() + HOLD_SECONDS
    payload = seal.seal_with_passphrase([prompt], passphrase)
    audio = FORMATS[fmt](wave.encode_bytes(payload))
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    stream = tempfile.NamedTemporaryFile(dir=directory, prefix="prompt-", suffix=".part",
                                         delete=False)
    temp = Path(stream.name)
    try:
        with stream:
            stream.write(audio)
            stream.flush()
            os.fsync(stream.fileno())
        time.sleep(max(0, deadline - time.monotonic()))
        pcm, rate = wave.read_audio(temp)
        decoded = wave.decode_bytes(pcm, wave.config_for_rate(rate))
        if decoded != payload or seal.open_sealed(decoded, passphrase=passphrase) != [prompt]:
            raise ValueError("Prompt file verification failed.")
        return temp.replace(temp.with_suffix("." + fmt))
    finally:
        temp.unlink(missing_ok=True)

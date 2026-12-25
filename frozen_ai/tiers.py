"""Model tiers and what each kind of device can realistically run.

All base models are Apache 2.0 open weights from the Qwen family (checked on
the Hugging Face Hub, Dec 25 2026). Sizes are the Q4_K_M GGUF files.
"""
from __future__ import annotations

import os
import platform

TIERS = {
    "relay": {
        "model": None, "ram_gb": 0.0,
        "runs_on": "ESP32, Arduino-class boards, very old phones (< 1.5 GB RAM)",
        "does": "no model; plays or decodes wave tones and forwards requests to your own node (an old phone can still keep your vault)",
    },
    "nano": {
        "model": "Qwen3.5-0.8B", "hf_repo": "unsloth/Qwen3.5-0.8B-GGUF",
        "file": "Qwen3.5-0.8B-Q4_K_M.gguf", "file_gb": 0.53, "ram_gb": 1.5,
        "runs_on": "old Androids with 2-3 GB RAM (Termux), Raspberry Pi 3/4, Pi Zero 2 W (slowly)",
        "does": "short replies, commands, yes/no, recall of your own notes; weak at reasoning",
    },
    "small": {
        "model": "Qwen3.5-2B", "hf_repo": "unsloth/Qwen3.5-2B-GGUF",
        "file": "Qwen3.5-2B-Q4_K_M.gguf", "file_gb": 1.28, "ram_gb": 3.0,
        "runs_on": "Androids with 4 GB+ RAM, Raspberry Pi 5 (4-8 GB), old laptops",
        "does": "everyday chat and summaries; still drops facts on long tasks",
    },
    "default": {
        "model": "Qwen3.5-9B", "hf_repo": "unsloth/Qwen3.5-9B-GGUF",
        "file": "Qwen3.5-9B-Q4_K_M.gguf", "file_gb": 5.68, "ram_gb": 8.0,
        "runs_on": "PC with 16 GB RAM or an 8 GB GPU, a cheap VPS with 16 GB",
        "does": "the main Frozen AI brain: good chat, code, planning",
    },
    "big": {
        "model": "Qwen4-35B-A3B", "hf_repo": "unsloth/Qwen4-35B-A3B-GGUF",
        "file": "UD-Q4_K_M/Qwen4-35B-A3B-UD-Q4_K_M-00001-of-00002.gguf", "file_gb": 35.2, "ram_gb": 48.0,
        "runs_on": "PC or server with 48 GB+ RAM (only 3B parameters are active, so CPU speed is OK)",
        "does": "newest Qwen (Dec 2026), strongest open model that still runs on one box",
    },
}

ORDER = ["relay", "nano", "small", "default", "big"]


def total_ram_gb() -> float:
    try:
        with open("/proc/meminfo") as f:  # Linux and Android (Termux)
            for line in f:
                if line.startswith("MemTotal:"):
                    return int(line.split()[1]) / 1024 / 1024
    except OSError:
        pass
    try:
        return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 1024 ** 3
    except (ValueError, OSError, AttributeError):
        return 0.0


def is_android() -> bool:
    return "ANDROID_ROOT" in os.environ or "com.termux" in os.environ.get("PREFIX", "")


def recommend(ram_gb: float | None = None) -> str:
    """Largest tier whose RAM need fits this device."""
    ram = total_ram_gb() if ram_gb is None else ram_gb
    best = "relay"
    for name in ORDER[1:]:
        if TIERS[name]["ram_gb"] <= ram:
            best = name
    return best


def describe() -> str:
    ram = total_ram_gb()
    lines = [f"This device: {platform.machine()} {'Android' if is_android() else platform.system()}, "
             f"{ram:.1f} GB RAM -> recommended tier: {recommend(ram)}", ""]
    for name in ORDER:
        t = TIERS[name]
        size = f"{t['file_gb']} GB file, needs ~{t['ram_gb']} GB RAM" if t.get("model") else "no model"
        lines.append(f"{name:8} {t.get('model') or '-':15} {size}")
        lines.append(f"         runs on: {t['runs_on']}")
        lines.append(f"         good for: {t['does']}")
    return "\n".join(lines)

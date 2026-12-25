# Frozen AI

An open source assistant for the Finux project that **learns each user without
sharing what it learns**. The base model stays frozen (pinned by SHA-256, never
retrained by anyone else); everything a user teaches it lives in that user's
own encrypted vault on their own device.

- **Base model:** Qwen open weights, Apache 2.0 (picked Dec 25 2026).
  `Qwen3.5-9B` is the default brain; `Qwen4-35B-A3B` (newest, Dec 2026) for a
  48 GB box; `Qwen3.5-0.8B` / `2B` for phones and small boards.
- **Private learning:** per-user vault, scrypt + AES-256-GCM, one file per user
  with a hashed name. Teach it with `remember: ...`, remove with `forget: ...`.
  Recall is plain BM25 search, so it works on a phone with no extra model.
  Nothing is pooled; `frozen export` writes your own data for an optional
  personal LoRA adapter only when you run it.
- **Runs on your devices, in pieces:** an old Android or Pi keeps the vault and
  answers easy turns with a tiny model; hard turns go to your own PC on the
  LAN; if the PC is off, the small device answers alone. See
  [docs/devices.md](docs/devices.md).
- **Wave output:** every streamed token can be rendered as sine tones (lossless
  16-tone MFSK that decodes back to the exact text and token boundaries) or as
  music. It's a sound channel between devices, not a speed-up: the model still
  computes each token first. It is a classical audio wave, not a quantum wave
  function.
- **Encrypted tones:** plain tones are only an encoding (anyone with the
  decoder can read them), so answers can be sealed first. Two devices pair once
  with a hybrid post-quantum key exchange (X25519 + ML-KEM-768, combined with
  HKDF); after that each answer is AES-256-GCM encrypted and then turned into
  tones, costing about 3 extra seconds of sound. Changed or forged tones fail to
  open. Both devices show a check code at pairing; if the codes differ, someone
  is in the middle. A shared passphrase also works for quick tests.
- **Dual use:** the same machine can run a FrostQore verifying node and the
  IceLynx viewer at low priority next to the model (`frozen node run`), on the
  zero-value test network only for now. See [docs/dual-use.md](docs/dual-use.md).
- **OpenAI-compatible server** (`frozen serve`) so Liberty or any chat front end
  can use Frozen AI as one of its models.

## Quick start (PC, Pi or Termux)

```bash
bash scripts/install.sh
```

It installs Frozen AI into a `.venv` folder inside the repo, never system-wide,
so Debian/Ubuntu's "externally-managed-environment" rule doesn't get in the way.
If Python can't make that folder, it tells you the one package to install
(`sudo apt install python3-venv`). Then:

```bash
source .venv/bin/activate && frozen init && frozen chat
```

## Commands

| Command | What it does |
|---|---|
| `frozen tiers` | what this device can run |
| `frozen init [--light]` | create your encrypted vault (`--light` unlocks faster on old phones) |
| `frozen teach TEXT` / `facts` / `recall QUERY` / `forget TEXT` / `forget --all` | manage what it knows about you |
| `frozen chat [--upstream URL] [--wave data\|music]` | chat; saves each reply as a WAV with `--wave` |
| `frozen serve [--port 8723]` | local OpenAI-compatible API with per-user memory |
| `frozen wave encode --text "..."` / `frozen wave decode file.wav` | tones to and from text |
| `frozen key mine` / `key join NAME their.fzpk` / `key accept NAME hello.fzkx` / `key list` | pair two devices for encrypted tones |
| `frozen wave encode --text "..." --seal-channel NAME` (or `--seal-pass`) | encrypt, then turn into tones |
| `frozen wave encode --send-file their.fzpk --fast` / `wave decode x.wav --raw-out f` | send a key or handshake by sound (about 50 s) |
| `frozen chat --wave sealed --channel NAME` | every reply saved as encrypted tones |
| `frozen node run --bin-dir DIR` / `frozen node status` | run a FrostQore node + IceLynx next to the AI (test network) |
| `frozen pin MODEL` / `frozen verify MODEL` | freeze a model file and check it later |
| `frozen export out.jsonl` | your own data, for `scripts/train_lora.py` |

### API

```
POST /v1/chat/completions
X-Frozen-User: jacob
X-Frozen-Passphrase: ...
{"messages":[{"role":"user","content":"hi"}], "frozen_wave":"data"}
```

The reply is a normal chat completion plus `frozen.route` (local or upstream),
`frozen.learned`, and, if asked, `frozen.wave_wav_b64`.
Use `"frozen_wave":"sealed", "frozen_channel":"NAME"` for encrypted tones.
`POST /v1/wave/decode` with a WAV body returns the decoded tokens (send the
user headers to open sealed tones).
Keep it on `127.0.0.1` unless it sits behind a VPN or TLS, because the
passphrase travels in the request.

## What is and isn't private

- Vault files are encrypted; without the passphrase they are unreadable, and a
  lost passphrase can't be recovered.
- The server keeps an unlocked vault in memory for 15 idle minutes and logs no
  prompts.
- When a small device hands a question to your bigger node, that node sees the
  question and the notes recalled for it. Use only nodes you own.
- `frozen export` output is plain text. Keep it on your device.

## Tests

```bash
python3 -m unittest -v tests/test_frozen.py
```

## License

Apache 2.0. Model weights are downloaded separately and keep their own Apache
2.0 license from Qwen.

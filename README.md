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
  Nothing is pooled unless you give a specific example yourself (see
  [the test token](docs/token.md)); `frozen export` writes your own data for an optional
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
- **Encrypted training set and test token (prototype):** choose an example to
  give, and it's encrypted to one trainer. Accepted examples earn FZT, a test
  token with no value, notarized by a FrostQore icelinker. See
  [docs/token.md](docs/token.md).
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

The model, and llama.cpp if it has to be built, go under `~/.frozen-ai`.
llama.cpp is built from source when `llama-server` isn't installed. That build needs
`git cmake build-essential` and takes about 3–10 minutes the first time; the
script tells you the exact `apt`/`dnf`/`pacman`/`pkg` command if anything is
missing. A broken download continues where it stopped when you run the
script again. The model starts with thinking turned off, because on CPU
Qwen3.5 can spend the whole reply on thinking and print nothing;
`THINK=1 bash scripts/install.sh` keeps it on. `NO_START=1` sets up without
starting the model.

## FrozenGPT council: the big models advise, you decide

`frozen council ask "your question"` asks several models at once, each with its
own job, and your own local model lines their answers up. The decision stays
yours:

| Seat | Branch | Default model | Key |
|---|---|---|---|
| gemini | Authority & data: facts, numbers, sources | `gemini-4-neon` | `GEMINI_API_KEY` |
| claude | Reason: weighs it through Ayn Rand's philosophy | `claude-opus-5-6` | `ant auth login` or `ANTHROPIC_API_KEY` |
| grok | Challenger: the case against the obvious answer | `grok-4.7` | `XAI_API_KEY` |
| open | Open source: your own Frozen AI (or any open model) | `local` | none |

```bash
frozen council init     # writes ~/.frozen-ai/council.json: seats, models, roles
frozen council check    # which seats have keys, and whether each model name exists
frozen council ask "Should I ...?" --wave answer.wav   # also saves compact tones
```

- Only your question goes to the cloud seats. Your vault notes never do.
- A seat with no key is skipped; the others still answer.
- Point any seat at another OpenAI-compatible server (OpenRouter, Ollama, vLLM)
  to swap in other models, open-weights ones included.
- `--seats gemini,claude` asks just those. `--no-clerk` skips the local summary.
- Claude requests use the Anthropic SDK with `fallbacks: "default"`, so if a
  safety check declines, the API retries on a suitable model in the same call.
  `claude-opus-5-6` needs an org with 30-day data retention; set
  `"model": "claude-opus-5-5"` in council.json under zero data retention.
- Model names change often; `frozen council check` lists what each provider
  actually offers when a name is wrong.

`--wave compact` (also for `frozen chat` and `frozen wave encode --mode compact`)
deflates the text with a shared word dictionary and drops token separators:
about 49% fewer tones on a long answer and 20–40% fewer on short ones, and it
still decodes to the exact text.

More: [docs/frozengpt-plan.md](docs/frozengpt-plan.md) (routing, fewer sine
tones, Twitch data, compute rewards).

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
| `frozen token give` / `review` / `accept` / `check` | the encrypted training set and FZT test token ([docs/token.md](docs/token.md)) |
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
python3 -m unittest discover -s tests -v
```

## License

Apache 2.0. Model weights are downloaded separately and keep their own Apache
2.0 license from Qwen.

### Optional local validator-worker receipts (OM-REHEARSAL)

Worker mode is disabled by default. It is a local-only integration interface,
not a validator registry, proof of inference, payment system, or mainnet node.
Start your own local model server with a model artifact you trust, then run:

```bash
frozen pin /path/to/model.gguf
frozen serve --worker --model-file /path/to/model.gguf --model-name your-backend-model-id
```

The server checks the model file against the saved pin before starting and uses
the supplied model name with the local backend. It cannot attest that another
process actually loaded that file. Worker mode refuses upstream routes and
non-loopback listeners; confidential-enclave claims are disabled. The separate
worker key is stored at `$FROZEN_HOME/worker_key.pem` (default
`~/.frozen-ai/worker_key.pem`), created privately with mode 0600 on POSIX. This
is a classical Ed25519 signature key, not a post-quantum wallet or spend key.
Keep it private and don't commit it.

- `GET /v1/worker/manifest` returns signed, self-attested worker metadata only
  when enabled. Verify against a separately trusted public key.
- Add `"frozen_receipt": true` to an authenticated chat completion to obtain
  a signed receipt in `frozen.receipt`. Otherwise no receipt is emitted.
  Prompt/output digests are checks over plaintext known by the recipient, not
  encryption or anonymity: short predictable text can be guessed against
  hashes. Keep receipts private and off-chain. Counts are estimates of input
  characters divided by four and output stream pieces, **not billable model
  tokens**. A valid signature does not establish that a model ran, a validator
  is authorized, a node tip is current, or a claim is fresh.
- `verify_manifest(..., expected_pubkey=...)` and
  `verify_receipt(..., expected_pubkey=...)` check the signed formats and a
  caller-pinned worker key. Consumers must additionally check request linkage
  and freshness/replay rules before relying on a receipt. No money or chain
  state is changed.

Run all tests with `python3 -m unittest discover -s tests -v`.

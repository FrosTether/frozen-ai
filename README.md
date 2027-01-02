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
- **Node reward (test chain):** answer a round's public questions with your
  own model and earn test FrostQoins from the AI-trainer share. Nothing from
  your vault is sent. See [docs/reward.md](docs/reward.md).
- **OpenAI-compatible server** (`frozen serve`) so Liberty or any chat front end
  can use Frozen AI as one of its models.

## Apps for Windows and Android

No terminal needed: a Windows installer and an Android app with the same bright,
large-print screen. Pick a brain size, open your vault, chat, and play answers as
tones. See [docs/apps.md](docs/apps.md). From source on any PC: `pip install -e . && frozen app`.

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
| `frozen app` | open the app window (same as the Windows app) |
| `frozen tiers` | what this device can run |
| `frozen init [--light]` | create your encrypted vault (`--light` unlocks faster on old phones) |
| `frozen teach TEXT` / `facts` / `recall QUERY` / `forget TEXT` / `forget --all` | manage what it knows about you |
| `frozen chat [--upstream URL] [--wave data\|music]` | chat; saves each reply as a WAV with `--wave` |
| `frozen chat --private` | chat without saving history, notes or prompt files |
| `frozen chat --freeze-prompt [--freeze-format opus] [--wave-dir DIR]` | hold each prompt at least 8 seconds and verify an encrypted sound file before sending |
| `frozen serve [--port 8723]` | local OpenAI-compatible API with per-user memory |
| `frozen wave encode --text "..."` / `frozen wave decode FILE` | tones to and from text |
| `frozen key mine` / `key join NAME their.fzpk` / `key accept NAME hello.fzkx` / `key list` | pair two devices for encrypted tones |
| `frozen wave encode --text "..." --seal-channel NAME` (or `--seal-pass`) | encrypt, then turn into tones |
| `frozen wave encode --send-file their.fzpk --fast` / `wave decode x.wav --raw-out f` | send a key or handshake by sound (about 50 s) |
| `frozen chat --wave sealed --channel NAME` | every reply saved as encrypted tones |
| `frozen node run --bin-dir DIR` / `frozen node status` | run a FrostQore node + IceLynx next to the AI (test network) |
| `frozen token give` / `review` / `accept` / `check` | the encrypted training set and FZT test token ([docs/token.md](docs/token.md)) |
| `frozen pin MODEL` / `frozen verify MODEL` | freeze a model file and check it later |
| `frozen export out.jsonl` | your own data, for `scripts/train_lora.py` |

### Private chat

Check **Private: don't save this chat** in desktop Chat, or run
`frozen chat --private`. Frozen AI keeps the last few turns in memory so you can
ask follow-ups, and drops them when you turn Private off, lock the vault or quit.
It still reads your saved notes to answer, but adds and removes nothing:
`remember:` and `forget:` have no effect. Freezing is off, and a reply is saved
as sound only if you press a save button.

Private covers what Frozen AI saves. The model still sees the question, and a
question routed to another PC crosses your network, unencrypted unless that
address uses HTTPS. Other software can keep its own copies, such as a model
server set to log prompts, a terminal's scrollback or system swap. Android and
the OpenAI-compatible server don't have this mode yet.

### Freeze a prompt before sending

This saves an extra encrypted copy of the prompt, so use Private chat instead if
you want less kept. In desktop Chat, check **Freeze to a locked file first (8s)**,
enter a tone passphrase or press **Make a strong one**, and choose **Freeze &
send**. The page keeps the passphrase until you turn Freeze off or lock the
vault. The CLI asks once per session (leave it blank to have one made); Ctrl-C
during the hold cancels that prompt. Normal chat, Android and the
OpenAI-compatible server don't enable this hold.

New locked tones need a passphrase of at least 16 characters with at least 8
different ones. Files locked under the old 8-character rule still open. The
encryption is AES-256, so a guessable passphrase is the weak point; a generated
one has about 138 random bits. It isn't stored anywhere: lose it and the file
can't be opened.

**Smaller Opus file** (`--freeze-format opus`) is about 14 times smaller than
WAV. It changes the size, not the security. Opus is lossy, so the check below
matters: a file that doesn't decode to the exact prompt stops the send. The
Windows app includes Opus; elsewhere `pip install -e ".[opus]"` adds it.

Only the current question is encoded, not the conversation or recalled notes.
The hold includes encoding time. After at least eight seconds Frozen AI reads
the saved tones back, decrypts them and checks for an exact match before
sending text to your configured model as usual. A failed write or verification
stops the send, including `remember` and `forget` commands. Prompts are limited
to 1,024 UTF-8 bytes in this mode because the audio expands in memory.

Desktop files go in `$FROZEN_HOME/prompt-waves` (default
`~/.frozen-ai/prompt-waves`); the CLI defaults to `./frozen-waves`. Open a
`prompt-*` file with **Read tones** or `frozen wave decode PATH` and the tone
passphrase. These encrypted files are separate from the vault: they remain
even if the model is offline or you clear your history. Delete them separately.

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

### Phase 1 worker orchestration: synthetic sample-only listener

To opt in as an operator on your own machine, use a pinned local model as
above and add `--worker-sample`:

```bash
frozen serve --worker --worker-sample --host 127.0.0.1 --port 8723 \
  --local http://127.0.0.1:8080/v1 --model-file /path/to/model.gguf \
  --model-name your-backend-model-id
```

The process binds IPv4 loopback even when the provided host is `localhost`.
This sample-only listener retains health, models and signed manifest endpoints,
but rejects chat, wave and other POST paths. There is no user vault, Engine,
history, recalled notes or private prompt involved. Do not directly expose
this port publicly. An operator's separately configured authenticated relay,
if used, must expose only the manifest and sample endpoints to its authorized gateway;
the worker never fetches remote endpoints from a manifest.

The gateway sends a fresh challenge via `POST /v1/worker/sample` with
`Content-Type: application/json` and an exact one-property object:

```json
{"nonce":"0123456789abcdef0123456789abcdef"}
```

Use a freshly generated unpredictable nonce in practice. It must be exactly
32 lowercase hexadecimal characters. Additional fields, duplicate properties,
private vault headers and oversized or chunked request bodies are rejected.
The worker calls the explicit loopback model directly with a single public
prompt (no proxy or HTTP redirect):

```text
Repeat exactly the following string, without quotes or spaces:
<nonce>
```

Inference is limited to 64 requested generation tokens and a 10-second
wall-clock deadline, with bounded SSE response bytes and one in-flight sample
per process. Non-completion, timeout, malformed output or anything other than
the exact nonce yields no receipt. Success returns only
`{"receipt": <signed v1 InferenceReceipt>}`. The receipt contains the nonce as
`request_id`, SHA-256 of the exact UTF-8 prompt, SHA-256 of the exact UTF-8
nonce output, the operator-pinned model identifier/digest, selected worker
signature/key and timestamp. Counts are still estimates/stream-piece counts.
No raw generated output is returned.

The worker does not persist challenges or provide replay prevention. The
gateway must consume its own single-use challenges atomically with expiration
and verify the pinned worker key, expected model digest/name, exact request
nonce and prompt/output hashes, timestamps, full signature and rehearsal
network. A repeated local challenge can yield a new signed receipt; only the
gateway may decide whether a receipt is fresh. The signature remains a
self-attestation and is not proof of inference, enclave execution, network
membership, work performed or payment. This route grants no QOIN, modifies no
chain state and is not a mining or billing endpoint.

#### Optional local rehearsal-node status binding

To bind the sample worker's signed metadata to an observed local
**OM-REHEARSAL** node, separately opt in with `--worker-node-port`. It requires
both `--worker` and `--worker-sample`; the ordinary worker/chat interface
cannot enable it.

```bash
frozen serve --worker --worker-sample --host 127.0.0.1 --port 8723 \
  --local http://127.0.0.1:8080/v1 --model-file /path/to/model.gguf \
  --model-name your-backend-model-id --worker-node-port 35534
```

The configured node must already be listening on numeric IPv4 loopback; the
worker does not start, configure or connect it to peers. It opens only the
fixed port, sends only the QDEV-framed read-only `status` command, and checks
seven canonical fields, including the current v3 rehearsal network ID
`51f0fe8daeb58d7b664a95bb287f79a7e9476bb2d11a80ac19f491773a4809ed`.
That ID is pinned in source and cannot be overridden to enable another
network. The frame and each field are bounded, with a two-second total
RPC deadline. A fresh observation is made for each signed manifest and
after each successful synthetic inference before signing its receipt.
The observed tip alone populates the existing signed `node_tip` field.
An empty rehearsal node reports its own network ID as its tip.

If the optional binding is configured but unavailable or invalid, manifest
and sample requests fail with HTTP 503 and **no signed object** (no cached
tip and no silent downgrade). Without the flag, both retain `node_tip: null`
and do not contact a node. Allow up to two additional seconds for the status
RPC after inference. No RPC mutation, wallet, chain files, keys, mining, or
consensus operation is performed.

A signed tip is a worker's claim about a local status response, not an
attestation of synchronization, valid proof of work, validator membership or
even that the peer was an authentic qoin-node process. A gateway may display
the claimed tip, but must use an independently trusted chain reference before
drawing any synchronization or consensus conclusion. No node-tip observation
authorizes any payment or QOIN reward.

The status protocol and integration tests run with a loopback QDEV fixture.
To additionally check a real compiled node using a disposable empty
OM-REHEARSAL data directory (no genesis or mining), use:

```bash
FROZEN_TEST_QOIN_NODE=/path/to/qoin-node python3 -m unittest discover -s tests -v
```

# FrozenGPT plan

FrozenGPT is Frozen AI with one more skill: when your own model isn't the
best one for a question, it knows which big model to ask, asks it the right
way, and sends the answer back to you, as text or as the fewest possible
sine tones.

The pieces are built in this order. Each step works on its own before the
next one starts.

## 1. Ask your own model first (done)

Frozen AI already runs a Qwen model on your own devices, keeps a private,
encrypted vault, and has a router (`frozen_ai/router.py`) that sends hard
questions from a small device to a bigger one you own. `scripts/install.sh`
sets it up. It now uses a private Python venv, builds llama.cpp itself if
it's missing, can resume a download, and waits until the model actually
answers.

## 2. A model directory instead of a hard-coded list

Models change every few weeks, so FrozenGPT shouldn't hard-code names. It
keeps a small file, `~/.frozen-ai/models.toml`, with one entry per model you
can reach:

```toml
[[model]]
name = "claude"            # what you call it
url = "https://api.anthropic.com/v1"   # or any OpenAI-compatible URL
key_env = "ANTHROPIC_API_KEY"          # key comes from an env var, never the file
good_at = ["code", "long writing", "careful reasoning"]
cost = 3                   # 0 = free/local ... 5 = most expensive
private = false            # true only for models on your own devices
```

- Local Frozen AI is always entry 0: free and private.
- OpenRouter (one key, hundreds of models) can fill the list automatically
  from its `/models` endpoint, so new models show up without a code change.
- Claude, GPT, Gemini, Grok, DeepSeek, Mistral and others go in the same way.
  `frozen models refresh` checks which ones answer and what they cost today.

Code: a `providers.py` next to `backend.py`. `Backend` already speaks the
OpenAI chat format and already takes an API key. Anthropic's own API needs a
small adapter for its Messages format.

## 3. Picking the right model ("knowing how to ask")

For each question:

1. **Local model classifies it** (code, math, writing, current events,
   GTA/project talk, personal). This costs nothing and stays on your device.
2. **Easy or personal → answer locally.** Anything that uses your vault
   notes stays local unless you say otherwise.
3. **Hard → pick by `good_at`, then by `cost`.** A budget setting such as
   "never spend more than $1 a day" stops it from always grabbing the most
   expensive model.
4. **Rewrite the prompt for that model.** Each provider gets the format it
   does best with: a clear task, the needed context, the answer format, and
   "be concise" when the answer goes out as tones.
5. **Council mode (optional).** Ask 2–3 models, and have the local model
   merge them or point out where they disagree. It costs more and is slower,
   so it's for questions where being wrong is expensive.
6. **Fallback.** If a model times out or refuses, try the next one. If
   everything is offline, the local model answers alone (the router already
   does this).
7. **Learn which choice was right.** A thumbs up or down on each answer is
   saved in your vault, so routing improves per user without sharing
   anything.

**Privacy rule:** before a question leaves your devices, FrozenGPT strips
vault notes and shows a 🔒/☁️ marker for where it went. That marker is
already there (`frozen.route` in the API).

## 4. Sending it to the user with the fewest sine tones

Today each byte becomes 2 tones, plus 1 separator tone per token, at 25
tones/second. Measured on a 1,200-character answer:

| Method | Tones | Seconds of sound |
|---|---:|---:|
| Today: per token, with separators | 2,622 | 105 s |
| Plain bytes, no token separators | 2,407 | 96 s |
| zlib-compressed bytes | 1,411 | 56 s |

Steps, in order of payoff:

1. **Shorter answers.** Ask the chosen model for a tight answer when the
   output is tones. This is the cheapest win: half the words means half the
   tones.
2. **Compress before encoding.** zlib alone cut tones by 41% above.
   A shared preset dictionary of common words, which both devices ship, helps
   short answers even more.
3. **Drop the per-token separators** when the receiver doesn't need token
   boundaries (8% fewer tones).
4. **Sealed answers cost about 3 s more** (encryption overhead). They're
   still worth it on any channel someone else can hear.
5. **Later: more tones per symbol** (32 or 64 frequencies = 5 or 6 bits per
   tone) on good speakers and mics, keeping 16 for cheap buzzers.

Quality checks: every change must still decode back to the exact text
(`tests/test_frozen.py` already checks this for today's encoding).

## 5. Your Twitch streams as training data

**What's usable:**
- **Your own voice commentary**, transcribed with Whisper. This is the
  valuable part: it teaches FrozenGPT how you talk and what you know about
  GTA, your crew and your projects. 100 hours of streaming is roughly
  1 million words. That's plenty for a personal LoRA adapter
  (`scripts/train_lora.py`), but nowhere near enough to train a model from
  scratch, which takes trillions of words.
- **Your stream titles, descriptions and clips**, as labels.
- You can download your own VODs from the Twitch Creator Dashboard (Video
  Producer).

**What to keep out of a public dataset:**
- **Other people's chat messages.** They're personal data, and Twitch's terms
  limit reuse. Use them privately at most, and never publish them.
- **The GTA footage itself.** It's Rockstar's copyrighted content. It's fine
  to watch on stream; republishing it inside an open dataset is a legal risk.
  Release text transcripts of your own voice, not the video.

## 6. "Train while you play" and FrostQoin rewards

The energy your GPU uses to draw GTA frames can't be reused for training:
drawing frames and training a model are different math, and every watt is
used once. What does work:

- **Donate idle time.** When you're not gaming, or at low priority in the
  background, your machine can serve answers or train for the network. Frozen
  AI's `frozen node run` already runs a FrostQore node this way, at the lowest
  priority on one core.
- **Serving before training.** Volunteers answering other people's questions
  is easy to check (spot-check answers against a trusted node). Volunteer
  *training* is a research problem: people can fake their work, and sending
  updates eats bandwidth. Projects to learn from: Petals and Hivemind
  (shared serving and training), Prime Intellect and Nous Research's DisTrO
  (training spread over the internet), Bittensor (token rewards for model
  work), Folding@home (donated compute).
- **Rewards:** this repo can't pay verifier nodes today. That's a consensus
  change in frost-qore (see [dual-use.md](dual-use.md)). Keep everything on
  the zero-value OM-REHEARSAL network until it's designed. Before FrostQoins
  carry real value for compute, get legal advice, because tokens paid for
  work can count as securities or money transmission in some places.

The "everyone eats" idea is sound when it's honest about what each person
gives: idle compute, their own data, or their answers being rated. Each should
be opt-in, metered, and verifiable.

## Order of work

| Step | What | Size |
|---|---|---|
| 1 | Installer fixes (venv, llama.cpp build, thinking off, health check) | done |
| 2 | `models.toml` + `providers.py` + `frozen models` command | small |
| 3 | Classifier routing, budget, fallback, privacy filter | medium |
| 4a | Concise-for-tones prompts + zlib before tones | small |
| 4b | Preset dictionary, separator-free mode | small |
| 5 | Twitch VOD → Whisper transcript → LoRA pipeline (your voice only) | medium |
| 3b | Council mode + per-user feedback learning | medium |
| 6 | Volunteer serving on the test network, rewards design with frost-qore | large, needs owner and legal sign-off |

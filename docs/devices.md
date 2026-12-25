# Which device runs which part

Frozen AI is split so small devices do what they can and hand the rest to a
bigger device you own. Numbers are for the Q4_K_M model files.

| Device | Tier | Runs | Realistic speed |
|---|---|---|---|
| ESP32 / Arduino-class board | relay | no model; can play or listen for the wave tones and pass requests on | n/a |
| Very old phone (< 1.5 GB RAM) | relay | vault-free relay, wave encode/decode | n/a |
| Pi Zero 2 W (512 MB) | relay, or nano at a crawl | nano barely fits; expect about 1 token a second or less | very slow |
| Old Android, 2-3 GB RAM (Termux) | nano: Qwen3.5-0.8B, 0.53 GB | vault, recall, short replies, commands | a few tokens a second |
| Android 4 GB+, Pi 5 | small: Qwen3.5-2B, 1.28 GB | everyday chat and summaries | a few to several tokens a second |
| PC 16 GB / 8 GB GPU / VPS | default: Qwen3.5-9B, 5.68 GB | the main brain | fast on a GPU, usable on CPU |
| PC or server 48 GB+ | big: Qwen4-35B-A3B, 35.2 GB | newest and strongest | decent on CPU (3B active) |

Speeds are estimates, not measured in this repo yet. Run `frozen tiers` on a
device to see what it should use.

## What small devices can't do

- An ESP32 or Arduino can't run any of these language models; it has
  kilobytes to a few megabytes of RAM. It can be the ears and mouth (wave
  tones) or a button that sends a request.
- The 0.8B model makes mistakes on reasoning, math and long answers. Treat it
  as a fast first responder, not the main brain.
- Training a LoRA adapter needs a GPU PC; phones only run models.

## Splitting work

```
old Android (vault + nano model)  --hard questions-->  your PC (9B or 35B)
         ^                                                   |
         +------------------- answer -----------------------+
```

On the PC: start the model server reachable on your LAN
(`llama-server -m MODEL --host 0.0.0.0 --port 8080`).
On the phone: `frozen chat --upstream http://PC-IP:8080/v1`.

The router sends long or "explain / code / plan" style prompts to the PC and
keeps short ones on the phone. If the PC doesn't answer, the phone does.
`--prefer local` or `--prefer upstream` overrides it. The vault never leaves
the phone; the PC only sees the question and the recalled notes.

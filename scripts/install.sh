#!/usr/bin/env bash
# Frozen AI one-shot setup for Linux PCs, Raspberry Pi and Android (Termux).
# Run from the repo folder:   bash scripts/install.sh            (auto-picks a tier)
#                             TIER=nano bash scripts/install.sh  (force a tier)
#                             TIER=relay bash scripts/install.sh (no model: IoT / very old phone)
set -euo pipefail
cd "$(dirname "$0")/.."

TERMUX=0; [ -n "${PREFIX:-}" ] && [[ "$PREFIX" == *com.termux* ]] && TERMUX=1

echo "== Installing Python parts"
if [ "$TERMUX" = 1 ]; then
  pkg install -y python python-cryptography curl >/dev/null
else
  command -v python3 >/dev/null || { echo "Install python3 first"; exit 1; }
fi
python3 -m pip install --user --quiet -e . 2>/dev/null || python3 -m pip install --quiet -e .

TIER="${TIER:-$(python3 -c 'from frozen_ai.tiers import recommend; print(recommend())')}"
echo "== Tier: $TIER"
python3 -m frozen_ai.cli tiers | head -1

if [ "$TIER" = relay ]; then
  echo "Relay device: no model here. Point it at your own bigger node, for example:"
  echo "  frozen chat --local none --upstream http://YOUR-PC-IP:8080/v1"
  exit 0
fi

read -r REPO FILE < <(python3 -c "from frozen_ai.tiers import TIERS; t=TIERS['$TIER']; print(t['hf_repo'], t['file'])")
MODELS="${FROZEN_HOME:-$HOME/.frozen-ai}/models"; mkdir -p "$MODELS"
DEST="$MODELS/$(basename "$FILE")"

echo "== Getting the model server"
if ! command -v llama-server >/dev/null; then
  if [ "$TERMUX" = 1 ]; then
    pkg install -y llama-cpp >/dev/null || true
  fi
fi
if ! command -v llama-server >/dev/null; then
  echo "llama-server not found; installing llama-cpp-python's server instead (compiles, can take a while)"
  python3 -m pip install --quiet 'llama-cpp-python[server]'
fi

if [ ! -f "$DEST" ]; then
  echo "== Downloading $FILE from huggingface.co/$REPO"
  curl -L --fail -o "$DEST.part" "https://huggingface.co/$REPO/resolve/main/$FILE"
  mv "$DEST.part" "$DEST"
  # Big tier is split in 2 parts; llama.cpp loads part 2 automatically if it sits next to part 1.
  if [[ "$FILE" == *00001-of-00002* ]]; then
    F2="${FILE/00001-of-00002/00002-of-00002}"
    curl -L --fail -o "$MODELS/$(basename "$F2")" "https://huggingface.co/$REPO/resolve/main/$F2"
  fi
  python3 -m frozen_ai.cli pin "$DEST"   # freeze it: later runs refuse a swapped file
fi
python3 -m frozen_ai.cli verify "$DEST"

THREADS="$(nproc 2>/dev/null || echo 4)"
CTX=4096; [ "$TIER" = nano ] && CTX=2048
echo "== Starting the model on port 8080 (log: $MODELS/server.log)"
if command -v llama-server >/dev/null; then
  nohup llama-server -m "$DEST" --port 8080 --host 127.0.0.1 -c "$CTX" -t "$THREADS" >"$MODELS/server.log" 2>&1 &
else
  nohup python3 -m llama_cpp.server --model "$DEST" --port 8080 --host 127.0.0.1 --n_ctx "$CTX" >"$MODELS/server.log" 2>&1 &
fi
echo "Model starting. When it's up, run:  frozen init   then   frozen chat"
echo "To let a small device hand hard questions to this one, start it with --host 0.0.0.0 on a trusted network."

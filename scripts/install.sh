#!/usr/bin/env bash
# Frozen AI one-shot setup for Linux PCs, Raspberry Pi and Android (Termux).
# Run from the repo folder:   bash scripts/install.sh            (auto-picks a tier)
#                             TIER=nano bash scripts/install.sh  (force a tier)
#                             TIER=relay bash scripts/install.sh (no model: IoT / very old phone)
#                             NO_START=1 bash scripts/install.sh (set up, but don't start the model)
#
# Everything goes under ~/.frozen-ai (or $FROZEN_HOME): a private Python venv,
# the model, and llama.cpp if it has to be built. Nothing is installed system-wide.
set -euo pipefail
cd "$(dirname "$0")/.."

FROZEN_HOME="${FROZEN_HOME:-$HOME/.frozen-ai}"
VENV="$FROZEN_HOME/venv"
MODELS="$FROZEN_HOME/models"
BIN="$HOME/.local/bin"
PORT="${PORT:-8080}"
mkdir -p "$FROZEN_HOME" "$MODELS" "$BIN"

TERMUX=0; [[ "${PREFIX:-}" == *com.termux* ]] && TERMUX=1
die() { echo; echo "!! $*" >&2; exit 1; }
need_pkgs() {  # print the right install command for this system, then stop
  if [ "$TERMUX" = 1 ]; then die "Missing tools. Run:  pkg install -y $1   then run this script again."
  elif command -v apt-get >/dev/null; then die "Missing tools. Run:  sudo apt install -y $2   then run this script again."
  elif command -v dnf >/dev/null; then die "Missing tools. Run:  sudo dnf install -y $3   then run this script again."
  elif command -v pacman >/dev/null; then die "Missing tools. Run:  sudo pacman -S --needed $4   then run this script again."
  else die "Missing tools: $2"; fi
}

echo "== 1/4 Python parts (private venv in $VENV)"
if [ "$TERMUX" = 1 ]; then
  pkg install -y python python-cryptography curl >/dev/null
fi
command -v python3 >/dev/null || need_pkgs python python3 python3 python
# Newer Ubuntu/Debian refuse "pip install" outside a venv (PEP 668), so always use one.
if [ ! -x "$VENV/bin/python" ]; then
  # --system-site-packages lets Termux reuse its prebuilt cryptography package.
  python3 -m venv --system-site-packages "$VENV" 2>/dev/null || {
    rm -rf "$VENV"
    need_pkgs python python3-venv python3 python
  }
fi
PY="$VENV/bin/python"
"$PY" -m pip install --quiet --upgrade pip >/dev/null 2>&1 || true
"$PY" -m pip install --quiet -e . || die "pip could not install Frozen AI (see the error above)."
ln -sf "$VENV/bin/frozen" "$BIN/frozen"
echo "   'frozen' command linked at $BIN/frozen"

TIER="${TIER:-$("$PY" -c 'from frozen_ai.tiers import recommend; print(recommend())')}"
echo "== Tier: $TIER"
"$PY" -c 'from frozen_ai.tiers import describe; print(describe().splitlines()[0])'

if [ "$TIER" = relay ]; then
  echo "Relay device: no model here. Point it at your own bigger node, for example:"
  echo "  frozen chat --local none --upstream http://YOUR-PC-IP:$PORT/v1"
  exit 0
fi

read -r REPO FILE < <("$PY" -c "from frozen_ai.tiers import TIERS; t=TIERS['$TIER']; print(t['hf_repo'], t['file'])")
DEST="$MODELS/$(basename "$FILE")"

echo "== 2/4 Model server (llama.cpp)"
LLAMA="$(command -v llama-server || true)"
[ -z "$LLAMA" ] && [ -x "$FROZEN_HOME/llama.cpp/build/bin/llama-server" ] && LLAMA="$FROZEN_HOME/llama.cpp/build/bin/llama-server"
if [ -z "$LLAMA" ] && [ "$TERMUX" = 1 ]; then
  pkg install -y llama-cpp >/dev/null 2>&1 || true
  LLAMA="$(command -v llama-server || true)"
fi
if [ -z "$LLAMA" ] && command -v brew >/dev/null; then
  brew install llama.cpp && LLAMA="$(command -v llama-server || true)"
fi
if [ -z "$LLAMA" ]; then
  echo "   llama-server not found: building it from source (about 3-10 minutes, once)"
  for t in git cmake; do command -v "$t" >/dev/null || need_pkgs "git cmake clang" "git cmake build-essential" "git cmake gcc-c++" "git cmake base-devel"; done
  command -v c++ >/dev/null || command -v g++ >/dev/null || command -v clang++ >/dev/null \
    || need_pkgs "clang" "build-essential" "gcc-c++" "base-devel"
  SRC="$FROZEN_HOME/llama.cpp"
  [ -d "$SRC/.git" ] || git clone --depth 1 https://github.com/ggml-org/llama.cpp "$SRC"
  RAM_GB="$("$PY" -c 'from frozen_ai.tiers import total_ram_gb; print(int(total_ram_gb()))')"
  JOBS="$(nproc 2>/dev/null || echo 2)"; [ "$RAM_GB" -lt 4 ] && JOBS=1   # small boards run out of RAM compiling
  cmake -S "$SRC" -B "$SRC/build" -DCMAKE_BUILD_TYPE=Release -DLLAMA_CURL=OFF -DBUILD_SHARED_LIBS=OFF >"$FROZEN_HOME/llama-build.log" 2>&1 \
    && cmake --build "$SRC/build" --config Release -j "$JOBS" --target llama-server >>"$FROZEN_HOME/llama-build.log" 2>&1 \
    || { tail -20 "$FROZEN_HOME/llama-build.log"; die "Building llama.cpp failed. Full log: $FROZEN_HOME/llama-build.log"; }
  LLAMA="$SRC/build/bin/llama-server"
fi
echo "   using $LLAMA"

echo "== 3/4 Model: $FILE"
fetch() {  # resumable download: re-running the script continues a broken download
  curl -L --fail --retry 3 -C - -o "$2.part" "https://huggingface.co/$REPO/resolve/main/$1" \
    || die "Download failed. Check your internet and run this script again; it will continue where it stopped."
  mv "$2.part" "$2"
}
if [ ! -f "$DEST" ]; then
  fetch "$FILE" "$DEST"
  "$PY" -m frozen_ai.cli pin "$DEST"   # freeze it: later runs refuse a swapped file
fi
# Big tier is split in 2 parts; llama.cpp loads part 2 automatically if it sits next to part 1.
if [[ "$FILE" == *00001-of-00002* ]]; then
  F2="${FILE/00001-of-00002/00002-of-00002}"
  [ -f "$MODELS/$(basename "$F2")" ] || fetch "$F2" "$MODELS/$(basename "$F2")"
fi
"$PY" -m frozen_ai.cli verify "$DEST"

if [ -n "${NO_START:-}" ]; then
  echo "Set up. Start the model with:  $LLAMA -m $DEST --port $PORT --host 127.0.0.1 --chat-template-kwargs '{\"enable_thinking\":false}'"
  exit 0
fi

echo "== 4/4 Starting the model on port $PORT (log: $MODELS/server.log)"
if curl -s --max-time 2 "http://127.0.0.1:$PORT/health" >/dev/null 2>&1; then
  echo "   Something is already answering on port $PORT; leaving it running."
else
  THREADS="$(nproc 2>/dev/null || echo 4)"
  CTX=4096; [ "$TIER" = nano ] && CTX=2048
  # Qwen3.5 "thinks" before answering by default; on CPU that can use the whole reply budget and
  # leave the answer empty. Off by default; THINK=1 bash scripts/install.sh keeps thinking on.
  THINK_ARGS=(--chat-template-kwargs '{"enable_thinking":false}'); [ -n "${THINK:-}" ] && THINK_ARGS=()
  nohup "$LLAMA" -m "$DEST" --port "$PORT" --host 127.0.0.1 -c "$CTX" -t "$THREADS" ${THINK_ARGS[@]+"${THINK_ARGS[@]}"} >"$MODELS/server.log" 2>&1 &
  PID=$!
  printf "   loading"
  for _ in $(seq 1 180); do
    if curl -sf --max-time 2 "http://127.0.0.1:$PORT/health" >/dev/null 2>&1; then echo " ready."; break; fi
    kill -0 "$PID" 2>/dev/null || { echo; tail -20 "$MODELS/server.log"; die "The model server stopped while loading (log above)."; }
    printf "."; sleep 2
  done
  curl -sf --max-time 2 "http://127.0.0.1:$PORT/health" >/dev/null 2>&1 \
    || die "The model server did not get ready in 6 minutes. Log: $MODELS/server.log"
fi

echo
echo "Done. Now run:   frozen init    then   frozen chat"
case ":$PATH:" in *":$BIN:"*) ;; *)
  echo "('frozen' not found? Add this line to ~/.bashrc and open a new terminal:  export PATH=\"\$HOME/.local/bin:\$PATH\")";;
esac
echo "To let a small device hand hard questions to this one, start it with --host 0.0.0.0 on a trusted network."

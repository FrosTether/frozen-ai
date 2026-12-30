#!/usr/bin/env bash
# Frozen AI one-shot setup for Linux PCs, Raspberry Pi and Android (Termux).
# Run from the repo folder:   bash scripts/install.sh            (auto-picks a tier)
#                             TIER=nano bash scripts/install.sh  (force a tier)
#                             TIER=relay bash scripts/install.sh (no model: IoT / very old phone)
#                             NO_START=1 bash scripts/install.sh (set up, but don't start the model)
#                             THINK=1 bash scripts/install.sh    (keep the model's thinking mode on)
#
# Python parts go into .venv in this folder; the model and (if it has to be
# built) llama.cpp go under ~/.frozen-ai (or $FROZEN_HOME). Nothing system-wide.
set -euo pipefail
cd "$(dirname "$0")/.."

FROZEN_HOME="${FROZEN_HOME:-$HOME/.frozen-ai}"
MODELS="$FROZEN_HOME/models"
PORT="${PORT:-8080}"
mkdir -p "$MODELS"

TERMUX=0; [[ "${PREFIX:-}" == *com.termux* ]] && TERMUX=1
die() { echo; echo "!! $*" >&2; exit 1; }
need_pkgs() {  # print the right install command for this system, then stop
  if [ "$TERMUX" = 1 ]; then die "Missing tools. Run:  pkg install -y $1   then run this script again."
  elif command -v apt-get >/dev/null; then die "Missing tools. Run:  sudo apt install -y $2   then run this script again."
  elif command -v dnf >/dev/null; then die "Missing tools. Run:  sudo dnf install -y $3   then run this script again."
  elif command -v pacman >/dev/null; then die "Missing tools. Run:  sudo pacman -S --needed $4   then run this script again."
  else die "Missing tools: $2"; fi
}

echo "== 1/4 Python parts (into .venv in this folder, never system-wide)"
if [ "$TERMUX" = 1 ]; then
  pkg install -y python python-cryptography curl >/dev/null
fi
command -v python3 >/dev/null || need_pkgs python python3 python3 python

VENV=".venv"
PYVER="$(python3 -c 'import sys; print(f"{sys.version_info[0]}.{sys.version_info[1]}")')"
if [ ! -x "$VENV/bin/python" ]; then
  # Debian and Ubuntu split venv/ensurepip into a separate package.
  if ! python3 -c 'import ensurepip, venv' >/dev/null 2>&1; then
    need_pkgs python "python3-venv   (or python${PYVER}-venv)" python3 python
  fi
  VENV_ARGS=()
  # On Termux, reuse the prebuilt cryptography from pkg instead of compiling it.
  [ "$TERMUX" = 1 ] && VENV_ARGS+=(--system-site-packages)
  if ! python3 -m venv ${VENV_ARGS[@]+"${VENV_ARGS[@]}"} "$VENV"; then
    rm -rf "$VENV"
    die "Making the virtual environment failed. Install python${PYVER}-venv (Debian/Ubuntu), then run this again."
  fi
fi
PY="$VENV/bin/python"
"$PY" -m pip install --quiet --upgrade pip >/dev/null 2>&1 || true
if [ "$TERMUX" = 0 ] && [ -z "${NO_COUNCIL:-}" ]; then
  # The council's Claude seat uses the Anthropic SDK; everything else is stdlib.
  "$PY" -m pip install --quiet -e '.[council]' 2>/dev/null \
    || { echo "   (Anthropic SDK didn't install; the council's Claude seat stays off)"; "$PY" -m pip install --quiet -e . \
         || die "pip could not install Frozen AI (see the error above)."; }
else
  "$PY" -m pip install --quiet -e . || die "pip could not install Frozen AI (see the error above)."
fi

TIER="${TIER:-$("$PY" -c 'from frozen_ai.tiers import recommend; print(recommend())')}"
echo "== Tier: $TIER"
# Not "frozen tiers | head -1": head closes the pipe early, Python raises
# BrokenPipeError, and pipefail stopped the whole install here.
"$PY" -c 'from frozen_ai.tiers import describe; print(describe().splitlines()[0])'

if [ "$TIER" = relay ]; then
  echo "Relay device: no model here. Point it at your own bigger node, for example:"
  echo "  source .venv/bin/activate"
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
  # Built from source rather than llama-cpp-python, which lags new model
  # architectures such as Qwen3.5.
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

# Qwen3.5 "thinks" before answering by default; on a CPU that can use the whole
# reply budget and leave the answer empty, so it starts with thinking off.
THINK_ARGS=(--chat-template-kwargs '{"enable_thinking":false}'); [ -n "${THINK:-}" ] && THINK_ARGS=()

if [ -n "${NO_START:-}" ]; then
  echo "Set up. Start the model with:"
  if [ -n "${THINK:-}" ]; then echo "  $LLAMA -m $DEST --port $PORT --host 127.0.0.1"
  else echo "  $LLAMA -m $DEST --port $PORT --host 127.0.0.1 --chat-template-kwargs '{\"enable_thinking\":false}'"; fi
  exit 0
fi

echo "== 4/4 Starting the model on port $PORT (log: $MODELS/server.log)"
if curl -s --max-time 2 "http://127.0.0.1:$PORT/health" >/dev/null 2>&1; then
  echo "   Something is already answering on port $PORT; leaving it running."
else
  THREADS="$(nproc 2>/dev/null || echo 4)"
  CTX=4096; [ "$TIER" = nano ] && CTX=2048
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
echo "Done. Now run:"
echo "  source .venv/bin/activate && frozen init && frozen chat"
echo "To let a small device hand hard questions to this one, start it with --host 0.0.0.0 on a trusted network."

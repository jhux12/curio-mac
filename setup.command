#!/bin/bash
# Curio setup for Mac. Double-click this file (if macOS blocks it: right-click it, choose Open, then Open).
cd "$(dirname "$0")" || exit 1
# Let macOS open Curio's launchers normally from now on (this folder only).
xattr -dr com.apple.quarantine . 2>/dev/null
chmod +x ./*.command 2>/dev/null
clear
echo
echo "  === Curio setup ==="
echo

# ---- Python 3 ----
PY=""
for c in python3 /usr/local/bin/python3 /opt/homebrew/bin/python3; do
  if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' 2>/dev/null; then
    PY="$c"; break
  fi
done
if [ -z "$PY" ]; then
  echo "  Curio needs Python 3 (free). Opening the download page..."
  echo "  Install it, then double-click setup.command again."
  open "https://www.python.org/downloads/macos/"
  read -r -p "  Press Return to close. " _
  exit 1
fi

# ---- Ollama (Curio's memory runs on it) ----
if ! command -v ollama >/dev/null 2>&1; then
  if command -v brew >/dev/null 2>&1; then
    echo "  Installing Ollama with Homebrew..."
    brew install --cask ollama || { echo "  Couldn't install Ollama."; read -r -p "  Press Return to close. " _; exit 1; }
  else
    echo "  Curio needs Ollama (free) for its memory. Opening the download page..."
    echo "  Install it, open it once, then double-click setup.command again."
    open "https://ollama.com/download/mac"
    read -r -p "  Press Return to close. " _
    exit 1
  fi
fi
if ! curl -s -m 3 http://localhost:11434/api/tags >/dev/null; then
  echo "  Starting Ollama..."
  open -a Ollama 2>/dev/null || (ollama serve >/dev/null 2>&1 &)
  for _ in $(seq 1 20); do curl -s -m 2 http://localhost:11434/api/tags >/dev/null && break; sleep 1; done
fi

echo "  [1/4] Installing the Python libraries Curio needs, voice included..."
"$PY" -m pip install --quiet --user --upgrade requests edge-tts pygame 2>/dev/null || \
  "$PY" -m pip install --quiet --user --upgrade --break-system-packages requests edge-tts pygame || {
    echo "  Couldn't install the Python libraries. Check your internet connection and try again."
    read -r -p "  Press Return to close. " _; exit 1; }

echo
echo "  [2/4] Getting Curio's memory model (about 270 MB, first time only)..."
ollama pull nomic-embed-text || { echo "  Couldn't download it. Is Ollama open (llama icon in the menu bar)?"; read -r -p "  Press Return to close. " _; exit 1; }

echo
echo "  [3/4] Curio's brain"
HASKEY=$("$PY" -c 'import json;print("yes" if json.load(open("config.json")).get("anthropic_api_key") else "")' 2>/dev/null)
if [ -z "$HASKEY" ]; then
  echo "  Curio thinks and talks with Claude. Paste the key you were given (it starts with sk-ant-)."
  echo "  It's only saved on this Mac. Leave it empty to use a small brain on this Mac instead."
  read -r -s -p "  Key (hidden as you paste): " KEY; echo
  if [ -n "$KEY" ]; then
    CURIO_KEY="$KEY" "$PY" - <<'PYEOF'
import json, os
try:
    cfg = json.load(open("config.json"))
except (OSError, ValueError):
    cfg = {}
cfg["anthropic_api_key"] = os.environ["CURIO_KEY"].strip()
json.dump(cfg, open("config.json", "w"), indent=2)
print("  Saved.")
PYEOF
    chmod 600 config.json
  fi
else
  echo "  A key is already set."
fi

echo
echo "  [4/4] Backup brain (keeps Curio going if the internet drops or the daily budget runs out)"
read -r -t 20 -p "  Download it now? About 2 GB. [y/N] " ANS; echo
if [ "$ANS" = "y" ] || [ "$ANS" = "Y" ]; then ollama pull qwen2.5:3b; fi

chmod +x ./*.command 2>/dev/null
echo
echo "  All set. Starting Curio's room..."
exec "$PY" room_server.py

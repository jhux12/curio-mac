#!/bin/bash
# Starts Curio's room. Keep this Terminal window open: it IS Curio. Close it to turn Curio off.
cd "$(dirname "$0")" || exit 1
curl -s -m 3 http://localhost:11434/api/tags >/dev/null || { open -a Ollama 2>/dev/null; sleep 4; }
exec python3 room_server.py

#!/bin/bash
# The simple Curio window (the room is the main way to use Curio).
cd "$(dirname "$0")" || exit 1
curl -s -m 3 http://localhost:11434/api/tags >/dev/null || { open -a Ollama 2>/dev/null; sleep 4; }
exec python3 companion.pyw

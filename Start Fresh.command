#!/bin/bash
# Gives Curio a brand-new mind. The old one is moved into "old minds", not deleted.
cd "$(dirname "$0")" || exit 1
if [ ! -d mind ]; then echo; echo "  Curio is already fresh: there are no memories yet."; read -r -p "  Press Return to close. " _; exit 0; fi
if pgrep -f "room_server.py|companion.pyw" >/dev/null 2>&1; then
  echo; echo "  Curio is still running. Close its Terminal window first, then run this again."
  read -r -p "  Press Return to close. " _; exit 1
fi
echo
echo "  This gives Curio a brand-new mind: no memories, no name, no feelings yet."
echo "  The old mind is not deleted. It is moved into the \"old minds\" folder."
read -r -p "  Start Curio fresh? [y/N] " ANS
[ "$ANS" = "y" ] || [ "$ANS" = "Y" ] || exit 0
mkdir -p "old minds" && mv mind "old minds/mind $(date '+%Y-%m-%d %H%M')"
echo; echo "  Done. Double-click \"Start Curio Room.command\" to meet the new Curio."
read -r -p "  Press Return to close. " _

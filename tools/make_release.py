"""Writes version.json: the version, release notes and a checksum for every file the updater may replace."""
import hashlib, json, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
FILES = ["mind.py", "room_server.py", "companion.pyw", "room/room.html", "setup.command", "Start Curio Room.command",
         "Start Companion.command", "START HERE (Mac).txt", "Start Fresh.command"]
version, notes = sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else ""
info = {"version": version, "notes": notes,
        "files": {f: hashlib.sha256((ROOT / f).read_bytes()).hexdigest() for f in FILES}}
(ROOT / "version.json").write_text(json.dumps(info, indent=1) + "\n", encoding="utf-8")
print(json.dumps(info, indent=1))

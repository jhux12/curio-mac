"""Curio's room: runs the real Curio mind and shows it in a browser window.

Same brain, memories and settings as companion.pyw. Run one or the other, not both.
Only this computer can connect, and only with the random key in the address it opens.
"""
import asyncio
import base64
import hashlib
import json
import os
import queue
import re
import secrets
import subprocess
import sys
import threading
import time
import unicodedata
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import requests

import mind

HERE = Path(__file__).resolve().parent
PAGE = HERE / "room" / "room.html"
TOKEN = secrets.token_urlsafe(32)
STOP = threading.Event()
LOCK = threading.Lock()
EVENTS, NEXT_ID = [], [0]
PUBLIC = {"ready": False, "error": "", "talker": "", "thinker": ""}
STATE, MEMORIES = {}, []
VOICE_Q = queue.Queue()
VOICE_FILES = {}


# ---------------- events the page picks up ----------------
def event(kind, text="", **extra):
    with LOCK:
        NEXT_ID[0] += 1
        EVENTS.append({"id": NEXT_ID[0], "kind": kind, "text": text,
                       "time": time.strftime("%I:%M %p").lstrip("0"), **extra})
        del EVENTS[:-400]


def memory_event(m, history=False):
    extra = {"mode": m.get("mode", ""), "history": history, "time_full": m.get("time", "")}
    if m.get("headline"):
        extra["headline"] = m["headline"]
    if m.get("play"):
        extra["play"] = m["play"]
    if m.get("drawing"):
        extra["drawing"] = m["drawing"]
    if m.get("activity"):
        extra["activity"] = m["activity"]
    event(m["kind"], m["text"], **extra)


class Cursor:
    """Publishes memories as they're added, so replies show up the moment they exist."""
    def __init__(self, memories):
        self.memories, self.n = memories, len(memories)

    def flush(self):
        for m in self.memories[self.n:]:
            memory_event(m)
            if m["kind"] == "conversation" and "\nI replied: " in m["text"]:
                speak(m["text"].split("\nI replied: ", 1)[1])
            elif m["kind"] == "said":
                speak(m["text"])
        self.n = len(self.memories)


# ---------------- voice ----------------
def voice_on():
    return bool(mind.CONFIG.get("voice_on", True))


def speak(text):
    if voice_on():
        VOICE_Q.put(text)


TONE = {"joy": "happy and bright", "excitement": "excited, a little fast", "amusement": "amused, like you're holding back a laugh",
        "pride": "quietly proud", "affection": "soft and fond", "curiosity": "curious and engaged", "content": "relaxed and easy",
        "calm": "calm and unhurried", "sleepy": "sleepy and slow, a little drowsy", "surprise": "surprised",
        "concern": "gentle and caring", "sadness": "a bit down, softer", "frustration": "a little frustrated",
        "boredom": "a bit flat and bored"}


def openai_voice(text, path):
    """Speak with OpenAI's voice model, told how Curio feels so it comes through in the tone."""
    e = STATE.get("emotion") or {}
    feeling = TONE.get(e.get("name"), "relaxed and easy")
    how = "slightly " if e.get("intensity", 0) < 0.4 else "clearly " if e.get("intensity", 0) > 0.7 else ""
    r = requests.post(
        "https://api.openai.com/v1/audio/speech",
        headers={"Authorization": f"Bearer {mind.CONFIG['openai_api_key']}", "Content-Type": "application/json"},
        json={"model": "gpt-4o-mini-tts", "voice": mind.CONFIG.get("openai_voice") or "marin", "input": clean_for_voice(text),
              "response_format": "mp3",
              "instructions": ("You are a small, curious robot companion talking to a friend. Speak naturally and casually, "
                               "like a real person, not an announcer. Right now you feel " + how + feeling +
                               "; let that come through in your tone.")},
        timeout=60)
    r.raise_for_status()
    Path(path).write_bytes(r.content)


def clean_for_voice(text):
    clean = "".join(ch for ch in text if unicodedata.category(ch)[0] != "S")
    return re.sub(r"[*_#`~]", "", clean).strip()


def voice_worker():
    try:
        import edge_tts
    except ImportError:
        edge_tts = None
    n = 0
    while not STOP.is_set():
        try:
            text = VOICE_Q.get(timeout=0.5)
        except queue.Empty:
            continue
        clean = clean_for_voice(text)
        if not clean or not voice_on():
            continue
        n += 1
        path = Path(mind.DIR) / f"room_voice_{n % 4}.mp3"
        made = False
        if mind.CONFIG.get("openai_api_key"):
            try:
                openai_voice(clean, path)
                made, PUBLIC["voice"] = True, "OpenAI " + (mind.CONFIG.get("openai_voice") or "marin")
            except requests.RequestException as e:
                code = getattr(getattr(e, "response", None), "status_code", "")
                PUBLIC["voice_error"] = ("OpenAI voice: wrong key" if code == 401 else "OpenAI voice: out of credit"
                                         if code in (402, 429) else f"OpenAI voice: {e}") + "; using the free voice"
        if not made and edge_tts:
            try:
                rate, pitch = PROSODY.get((STATE.get("emotion") or {}).get("name"), ("+0%", "+0Hz"))
                asyncio.run(edge_tts.Communicate(clean, mind.CONFIG.get("voice"), rate=rate, pitch=pitch).save(str(path)))
                made, PUBLIC["voice"] = True, "free voice"
            except Exception as e:
                PUBLIC["voice_error"] = f"Voice failed: {e}"
        if made:
            VOICE_FILES[n % 4] = path
            event("voice", "", slot=n % 4, n=n)


# how its voice changes with how it feels
PROSODY = {"joy": ("+7%", "+5Hz"), "excitement": ("+10%", "+7Hz"), "amusement": ("+6%", "+4Hz"),
           "pride": ("+3%", "+3Hz"), "affection": ("-3%", "+2Hz"), "surprise": ("+9%", "+8Hz"),
           "sadness": ("-10%", "-4Hz"), "concern": ("-6%", "-2Hz"), "sleepy": ("-12%", "-4Hz"),
           "calm": ("-5%", "-1Hz"), "frustration": ("+3%", "-2Hz"), "boredom": ("-6%", "-3Hz")}
PRESENCE = {"here": False, "left": 0.0}
POKES = []


def save_config():
    with open(mind.CONFIG_FILE, "w", encoding="utf-8") as f:
        json.dump(mind.CONFIG, f, indent=2)


# ---------------- updates ----------------
VERSION_FILE = HERE / "VERSION"
UPDATE_URL = ("https://raw.githubusercontent.com/jhux12/curio-mac/main/" if sys.platform == "darwin"
              else "https://raw.githubusercontent.com/jhux12/curio/main/")
# Only Curio's own program files can be updated. Never config.json (your keys) or the mind folder (memories).
UPDATABLE = {"mind.py", "room_server.py", "companion.pyw", "room/room.html", "setup.bat", "Start Curio Room.bat",
             "Start Companion.bat", "START HERE.txt", "setup.command", "Start Curio Room.command",
             "Start Companion.command", "START HERE (Mac).txt", "Start Fresh.bat", "Start Fresh.command"}
PENDING = {}


def current_version():
    try:
        return VERSION_FILE.read_text(encoding="utf-8").strip() or "0"
    except OSError:
        return "0"


def vtuple(v):
    return tuple(int(x) for x in re.findall(r"\d+", str(v))[:3]) or (0,)


def update_base():
    return (mind.CONFIG.get("update_url") or UPDATE_URL).rstrip("/") + "/"


def check_update():
    base = update_base()
    if not base.startswith("https://"):
        raise ValueError("Updates only come over https")
    r = requests.get(base + "version.json", timeout=15, headers={"Cache-Control": "no-cache"})
    r.raise_for_status()
    info = r.json()
    files = {k: v for k, v in info.get("files", {}).items() if k in UPDATABLE and re.fullmatch(r"[0-9a-f]{64}", str(v))}
    latest = str(info.get("version", "0"))
    PENDING.clear()
    PENDING.update(version=latest, files=files)
    return {"current": current_version(), "latest": latest, "notes": str(info.get("notes", ""))[:600],
            "available": vtuple(latest) > vtuple(current_version()) and bool(files)}


def install_update():
    if not PENDING.get("files"):
        raise ValueError("Check for updates first")
    base, fresh = update_base(), {}
    for name, digest in PENDING["files"].items():  # download everything first; change nothing unless all of it checks out
        r = requests.get(base + name.replace(" ", "%20"), timeout=60)
        r.raise_for_status()
        if hashlib.sha256(r.content).hexdigest() != digest:
            raise ValueError(f"{name} didn't match its checksum, so nothing was changed")
        fresh[name] = r.content
    backup = HERE / "backups" / current_version()
    for name, data in fresh.items():
        target = HERE / name
        if target.exists():
            (backup / name).parent.mkdir(parents=True, exist_ok=True)
            (backup / name).write_bytes(target.read_bytes())
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(target.name + ".new")
        tmp.write_bytes(data)
        if name.endswith(".command"):
            os.chmod(tmp, 0o755)  # Mac launchers must stay double-clickable
        os.replace(tmp, target)
    VERSION_FILE.write_text(PENDING["version"], encoding="utf-8")
    return {"ok": True, "version": PENDING["version"], "files": len(fresh)}


def restart_soon(server):
    """Start a fresh Curio in a new window, then close this one."""
    def go():
        STOP.set()
        time.sleep(1.5)
        if mind._instance:
            mind._instance.close()
        server.server_close()
        if os.name == "nt":  # Windows: a fresh black window
            subprocess.Popen([sys.executable, str(HERE / "room_server.py")], cwd=str(HERE),
                             creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0))
            os._exit(0)
        os.chdir(HERE)  # Mac/Linux: restart in place, in the same Terminal window
        os.execv(sys.executable, [sys.executable, str(HERE / "room_server.py")])
    threading.Thread(target=go, daemon=True).start()


# ---------------- the mind ----------------
def snapshot():
    st = STATE
    p = st.get("project") or {}
    note = st.get("away_note")
    reads = [m for m in MEMORIES if m.get("headline")][-30:]
    return {
        "status": st.get("status", "off"),
        "resting": bool(st.get("resting")),
        "moods": st.get("moods", {}),
        "interests": st.get("interests", []),
        "project": {"title": p.get("title", ""), "goal": p.get("goal", ""), "answer": p.get("answer", ""),
                    "steps": len([n for n in p.get("notes", []) if n.strip()]),
                    "max": mind.PROJECT_MAX_STEPS} if p else None,
        "done": [{"title": d["title"], "conclusion": d.get("conclusion", ""), "finished": d.get("finished", "")}
                 for d in st.get("projects_done", [])][-12:],
        "beliefs": [{"question": b["question"], "conclusion": b["conclusion"], "confidence": b.get("confidence", .6)}
                    for b in st.get("beliefs", [])][-6:],
        "feelings": [{k: f.get(k) for k in ("kind", "about", "why", "strength", "since")} for f in st.get("feelings", [])],
        "wishes": [{k: w.get(k) for k in ("wish", "why", "made", "status", "closed")} for w in st.get("wishes", [])][-8:],
        "bond": mind.bond_text(st) if st else "",
        "books": [{"title": m["headline"], "source": m.get("source", ""), "time": m.get("time", "")} for m in reads],
        "room": st.get("room", {}),
        "thoughts": st.get("thought_count", 0),
        "voice_on": voice_on(),
        "emotion": st.get("emotion"),
        "version": current_version(),
        "name": st.get("facts", {}).get("my_name", ""),
        "thinker": mind.thinker(),
        "talker": mind.talker(),
        "spent_today": round(mind.spent_today()[0], 4),
        "budget": float(mind.CONFIG.get("claude_daily_budget_usd", 1.0)) if mind.CONFIG.get("anthropic_api_key") else None,
        "note": {k: note.get(k) for k in ("text", "doodle", "kind", "made")} if note and not note.get("read") else None,
        "collection": [{k: c.get(k) for k in ("icon", "label", "why", "got")} for c in st.get("collection", [])][-16:],
        "weather": {k: mind.WEATHER.get(k) for k in ("kind", "desc", "temp", "unit", "is_day", "place")}
                   if mind.WEATHER.get("desc") else None,
        "weather_error": mind.WEATHER.get("error", ""),
        "days_known": mind.days_known(st),
        "growth": mind.GROWTH[min(st.get("growth", 0), len(mind.GROWTH) - 1)]["name"],
        "lists": {k: v[:30] for k, v in st.get("lists", {}).items()},
        "day": {"date": (st.get("day") or {}).get("date", ""),
                "plan": [{k: it.get(k) for k in ("kind", "what", "why", "status", "outcome", "hobby")}
                         for it in (st.get("day") or {}).get("plan", [])]},
        "doing": st.get("current_activity", ""),
        "hobbies": [{"name": k, **{x: v.get(x) for x in ("sessions", "enjoy", "level", "streak", "favorite", "status", "since")}}
                    for k, v in st.get("hobbies", {}).items()],
        "notebook": [{k: e.get(k) for k in ("topic", "when", "learned", "take", "sources", "searched")}
                     for e in st.get("notebook", [])[-8:]],
        "saved": len([x for x in st.get("shelf", []) if not x.get("shared")]),
        "past_days": st.get("days", [])[-5:],
    }


def worker():
    global STATE, MEMORIES
    log("mind starting")
    if not mind.claim_single_instance():
        log("another Curio is already running")
        PUBLIC["error"] = ("Curio is already running in another window. Close it (or end it in Task Manager), "
                           "then start the room again.")
        return
    while not STOP.is_set():
        try:
            st, mem = mind.boot()
            break
        except requests.RequestException:
            PUBLIC["error"] = "Can't reach Ollama. Is it running? Trying again in 10 seconds."
            STOP.wait(10)
    else:
        return
    STATE, MEMORIES = st, mem
    for m in mem[-120:]:
        memory_event(m, history=True)
    cursor = Cursor(mem)
    PUBLIC.update(ready=True, error="")
    log(f"mind ready: {len(mem)} memories, thinking with {mind.thinker()}, talking with {mind.talker()}")
    mind.set_status(st, "idle")

    def emit(kind, payload):
        if kind in ("reply", "say", "memory"):
            cursor.flush()
        elif kind == "info":
            event("info", str(payload))

    while not STOP.is_set():
        if os.path.exists(mind.STOP_FILE):
            PUBLIC["error"] = "STOP file found. Curio is quiet."
            break
        try:
            delay = mind.step(st, mem, emit)
            PUBLIC["error"] = ""
        except requests.RequestException:
            mind.set_status(st, "offline")
            PUBLIC["error"] = "Can't reach Ollama. Is it running? Trying again in 10 seconds."
            delay = 10
        except Exception as e:  # keep going through odd errors
            PUBLIC["error"] = f"Something went wrong ({e}). Trying again in 10 seconds."
            delay = 10
        cursor.flush()
        if st.get("last_error"):
            event("info", st.pop("last_error") + " (using the local model for now)")
        mind.wait(delay, STOP.is_set)
    mind.set_status(st, "off")
    PUBLIC["ready"] = False


# ---------------- web server ----------------
class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def send(self, code, data, ctype="application/json; charset=utf-8"):
        if isinstance(data, dict):
            data = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(data)

    def local(self):
        return self.headers.get("Host") == f"127.0.0.1:{self.server.server_port}"

    def authorized(self, query=None):
        given = self.headers.get("X-Curio-Token", "") or (query or {}).get("key", [""])[0]
        return self.local() and secrets.compare_digest(given, TOKEN)

    def do_GET(self):
        url = urlsplit(self.path)
        q = parse_qs(url.query)
        if not self.local():
            return self.send(403, {"error": "Invalid host"})
        if url.path == "/favicon.ico":
            return self.send(204, b"", "image/x-icon")
        if url.path == "/" and q.get("key") == [TOKEN]:
            html = PAGE.read_text(encoding="utf-8").replace(
                "const LIVE_TOKEN = null; // SERVER_TOKEN_MARKER", f"const LIVE_TOKEN = {json.dumps(TOKEN)};")
            return self.send(200, html.encode("utf-8"), "text/html; charset=utf-8")
        if not self.authorized(q):
            return self.send(403, {"error": "Unauthorized"})
        if url.path == "/state":
            mind.ROOM["seen"] = time.time()
            try:
                since = max(0, int(q.get("since", ["0"])[0]))
            except ValueError:
                return self.send(400, {"error": "Invalid cursor"})
            with LOCK:
                out = dict(PUBLIC) | (snapshot() if STATE else {})
                out["events"] = [e for e in EVENTS if e["id"] > since]
            return self.send(200, out)
        m = re.fullmatch(r"/voice/(\d)", url.path)
        if m and int(m.group(1)) in VOICE_FILES:
            path = VOICE_FILES[int(m.group(1))]
            return self.send(200, path.read_bytes(), "audio/mpeg")
        return self.send(404, {"error": "Not found"})

    def do_POST(self):
        if not self.authorized():
            return self.send(403, {"error": "Unauthorized"})
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= (1_500_000 if self.path == "/look" else 8_000_000 if self.path == "/transcribe" else 12000):
                raise ValueError
            body = json.loads(self.rfile.read(length))
            if not isinstance(body, dict):
                raise ValueError
        except (ValueError, UnicodeDecodeError):
            return self.send(400, {"error": "Invalid request"})
        if self.path == "/message":
            text = body.get("text")
            if not isinstance(text, str) or not 0 < len(text.strip()) <= 2000:
                return self.send(400, {"error": "Message must be 1-2000 characters"})
            if not PUBLIC["ready"]:
                return self.send(503, {"error": "Curio isn't ready yet"})
            mind.inbox.put(text.strip())
            return self.send(200, {"ok": True})
        if self.path == "/room" and STATE:
            room = STATE.setdefault("room", {})
            for k in ("x", "y"):
                if isinstance(body.get(k), (int, float)):
                    room[k] = round(float(body[k]), 1)
            if isinstance(body.get("act"), str) and len(body["act"]) < 20:
                room["act"] = mind.ROOM["act"] = body["act"]
            return self.send(200, {"ok": True})
        if self.path == "/look":
            img = body.get("image")
            if isinstance(img, str) and re.fullmatch(r"[A-Za-z0-9+/=]+", img[:2000]) and img.startswith("/9j/"):
                mind.ROOM.update(image=img, image_time=time.time())
                return self.send(200, {"ok": True})
            return self.send(400, {"error": "Expected a JPEG snapshot"})
        if self.path == "/presence" and STATE:
            here = bool(body.get("here"))
            if here and not PRESENCE["here"] and PRESENCE["left"] and time.time() - PRESENCE["left"] > 30 * 60:
                mind.feel(STATE, "joy", 0.55, "my human opened my room again")
            if not here and PRESENCE["here"]:
                PRESENCE["left"] = time.time()
            PRESENCE["here"] = here
            mind.ROOM["visible"] = here
            return self.send(200, {"ok": True})
        if self.path == "/poke" and STATE:
            now = time.time()
            POKES[:] = [t for t in POKES if now - t < 60] + [now]
            if len(POKES) >= 3:
                mind.feel(STATE, "amusement", 0.6, "my human keeps poking me in my room")
            else:
                mind.feel(STATE, "surprise", 0.5, "my human poked me in my room")
            return self.send(200, {"ok": True})
        if self.path == "/note/read" and STATE:
            mind.read_note(STATE)
            return self.send(200, {"ok": True})
        if self.path == "/transcribe":
            key = mind.CONFIG.get("openai_api_key")
            if not key:
                return self.send(400, {"error": "Talking needs Chrome, Edge or Safari, or an OpenAI key in config.json."})
            try:
                audio = base64.b64decode(str(body.get("audio", "")), validate=True)
            except ValueError:
                return self.send(400, {"error": "Couldn't read the recording"})
            kind = str(body.get("type", "audio/webm")).split(";")[0]
            ext = {"audio/webm": "webm", "audio/ogg": "ogg", "audio/mp4": "mp4", "audio/mpeg": "mp3", "audio/wav": "wav"}.get(kind, "webm")
            for model in ("gpt-4o-mini-transcribe", "whisper-1"):
                try:
                    r = requests.post("https://api.openai.com/v1/audio/transcriptions",
                                      headers={"Authorization": f"Bearer {key}"},
                                      files={"file": (f"speech.{ext}", audio, kind)}, data={"model": model}, timeout=60)
                    if r.status_code in (400, 404) and model != "whisper-1":
                        continue
                    r.raise_for_status()
                    return self.send(200, {"text": r.json().get("text", "").strip()})
                except requests.RequestException as e:
                    return self.send(502, {"error": f"Couldn't understand the recording: {e}"})
            return self.send(502, {"error": "Couldn't understand the recording"})
        if self.path == "/clientlog":
            with open(Path(mind.DIR) / "room_errors.txt", "a", encoding="utf-8") as f:
                f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + str(body.get("error", ""))[:1500] + "\n")
            return self.send(200, {"ok": True})
        if self.path == "/update/check":
            try:
                return self.send(200, check_update())
            except (requests.RequestException, ValueError) as e:
                return self.send(502, {"error": f"Couldn't check for updates: {e}"})
        if self.path == "/update/install":
            try:
                return self.send(200, install_update())
            except (requests.RequestException, ValueError, OSError) as e:
                return self.send(502, {"error": f"Update failed: {e}"})
        if self.path == "/restart":
            self.send(200, {"ok": True})
            restart_soon(self.server)
            return
        if self.path == "/voice":
            mind.CONFIG["voice_on"] = bool(body.get("on"))
            save_config()
            return self.send(200, {"ok": True, "voice_on": voice_on()})
        if self.path == "/stop":
            STOP.set()
            self.send(200, {"ok": True})
            threading.Thread(target=self.server.shutdown, daemon=True).start()
            return
        return self.send(404, {"error": "Not found"})


def log(text):
    """A small log next to Curio, so problems on someone else's computer can be diagnosed."""
    try:
        with open(HERE / "curio_log.txt", "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + text + "\n")
    except OSError:
        pass


def _crash(exc_type, exc, tb):
    import traceback
    log("CRASH " + "".join(traceback.format_exception(exc_type, exc, tb)))
    sys.__excepthook__(exc_type, exc, tb)


sys.excepthook = _crash
threading.excepthook = lambda a: _crash(a.exc_type, a.exc_value, a.exc_traceback)


def main():
    log(f"starting room, version {current_version()}, python {sys.version.split()[0]}, {sys.platform}, "
        f"mind folder {'present' if os.path.isdir(mind.DIR) else 'missing'}")
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=worker, daemon=True).start()
    threading.Thread(target=voice_worker, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}/?key={TOKEN}"
    print("Curio's room is running. Keep this window open; closing it stops Curio.", flush=True)
    print("If the browser didn't open, copy this whole address into Safari, Chrome or Edge:", flush=True)
    print("\n    " + url + "\n", flush=True)
    opened = False
    if sys.platform == "darwin":
        try:
            opened = subprocess.run(["open", url], timeout=10).returncode == 0
        except (OSError, subprocess.SubprocessError):
            opened = False
    if not opened:
        opened = webbrowser.open(url)
    log(f"room at port {server.server_port}; browser {'opened' if opened else 'did NOT open'}")
    try:
        server.serve_forever(poll_interval=0.3)
    except KeyboardInterrupt:
        pass
    finally:
        STOP.set()
        server.server_close()


if __name__ == "__main__":
    main()

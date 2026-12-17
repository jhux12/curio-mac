#!/usr/bin/env python3
"""
companion.pyw - the always-awake mind, with a face, in its own window.

Put this file in the same folder as mind.py, then double-click it.
On Windows the .pyw ending keeps the black terminal window hidden.
(If double-clicking does nothing, right-click > Open with > Python.)

Needs the same setup as mind.py: Ollama running, the two models pulled,
and `pip install requests`.

Close the window to stop it. Its memories and moods carry over to next time.
Keyboard: Enter sends a message. The speaker button mutes or unmutes its voice.
Voice and the optional Claude brain are set in config.json (created on first run).
"""

import os
import sys
import time
import json
import math
import queue
import random
import re
import threading
import unicodedata
import tkinter as tk
from tkinter import font as tkfont

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import mind  # noqa: E402
import requests  # noqa: E402

BG = "#0f1417"
PANEL = "#151c20"
SCREEN = "#1a2328"
TEXT = "#d7e0e3"
MUTED = "#7f8f95"
CALM = (111, 211, 196)      # teal
CURIOUS = (232, 178, 75)    # amber
RESTLESS = (217, 119, 87)   # coral
SLEEPY = (120, 132, 165)    # dusk blue
OFF = (70, 78, 82)          # grey


def mix(a, b, t):
    t = max(0.0, min(1.0, t))
    return tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3))


def hexc(c):
    return "#%02x%02x%02x" % c


def rrect(c, x1, y1, x2, y2, r, **kw):
    r = max(1, min(r, (x2 - x1) / 2, (y2 - y1) / 2))
    pts = [x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y2 - r, x2, y2,
           x2 - r, y2, x1 + r, y2, x1, y2, x1, y2 - r, x1, y1 + r, x1, y1]
    return c.create_polygon(pts, smooth=True, **kw)


# ---------------- the mind, running in the background ----------------
class MindThread(threading.Thread):
    def __init__(self, ui):
        super().__init__(daemon=True)
        os.makedirs(mind.DIR, exist_ok=True)
        self.state = mind.load_state()  # shown right away; refreshed once the mind boots
        self.memories = []
        self.ui = ui
        self.stop_event = threading.Event()

    def run(self):
        if not mind.claim_single_instance():
            self.ui.put(("info", "Curio is already running in its room. Close that first, then reopen this window."))
            return
        while not self.stop_event.is_set():
            try:
                st, mem = mind.boot()
                break
            except requests.RequestException:
                self.state["status"] = "offline"
                self.ui.put(("info", "Can't reach Ollama. Is it running? Trying again in 10 seconds."))
                self.stop_event.wait(10)
        else:
            return
        self.state, self.memories = st, mem
        self.ui.put(("info", f"Thinking with {mind.thinker()}. Talking with {mind.talker()}."))
        mind.set_status(st, "idle")
        emit = lambda kind, payload: self.ui.put((kind, payload))
        while not self.stop_event.is_set():
            if os.path.exists(mind.STOP_FILE):
                self.ui.put(("info", "STOP file found. Going quiet."))
                break
            try:
                delay = mind.step(st, mem, emit)
            except requests.RequestException:
                mind.set_status(st, "offline")
                self.ui.put(("info", "Can't reach Ollama. Is it running? Trying again in 10 seconds."))
                delay = 10
            except Exception as e:  # keep the companion alive through odd errors
                self.ui.put(("info", f"Something went wrong ({e}). Trying again in 10 seconds."))
                delay = 10
            if st.get("last_error"):
                self.ui.put(("info", st.pop("last_error") + " (using the local model instead for now)"))
            mind.wait(delay, self.stop_event.is_set)
        mind.set_status(st, "off")


# ---------------- the voice ----------------
class Voice:
    """Speaks Curio's words with a natural neural voice (edge-tts), played with pygame."""

    def __init__(self):
        self.q = queue.Queue()
        self.speaking = False
        self.ok = False
        self.error = ""
        try:
            import edge_tts
            import pygame
            pygame.mixer.init()
            self.edge_tts, self.pygame = edge_tts, pygame
            self.ok = True
        except Exception as e:  # missing packages or no audio device
            self.error = str(e)
        threading.Thread(target=self.loop, daemon=True).start()

    def on(self):
        return self.ok and mind.CONFIG.get("voice_on", True)

    def say(self, text):
        if self.on():
            self.q.put(text)

    def loop(self):
        import asyncio
        n = 0
        while True:
            text = self.q.get()
            clean = "".join(ch for ch in text if unicodedata.category(ch)[0] != "S")
            clean = re.sub(r"[*_#`~]", "", clean).strip()
            if not clean or not self.on():
                continue
            path = os.path.join(mind.DIR, f"voice_{n % 2}.mp3")
            n += 1
            try:
                if mind.CONFIG.get("openai_api_key"):
                    try:
                        r = mind.requests.post(
                            "https://api.openai.com/v1/audio/speech",
                            headers={"Authorization": f"Bearer {mind.CONFIG['openai_api_key']}"},
                            json={"model": "gpt-4o-mini-tts", "voice": mind.CONFIG.get("openai_voice") or "marin",
                                  "input": clean, "response_format": "mp3",
                                  "instructions": "You are a small, curious robot companion talking to a friend. "
                                                  "Speak naturally and casually, like a real person."},
                            timeout=60)
                        r.raise_for_status()
                        with open(path, "wb") as f:
                            f.write(r.content)
                    except mind.requests.RequestException:
                        asyncio.run(self.edge_tts.Communicate(clean, mind.CONFIG.get("voice")).save(path))
                else:
                    asyncio.run(self.edge_tts.Communicate(clean, mind.CONFIG.get("voice")).save(path))
                music = self.pygame.mixer.music
                music.load(path)
                self.speaking = True
                music.play()
                while music.get_busy():
                    time.sleep(0.05)
                music.unload()
            except Exception as e:
                self.error = str(e)
            finally:
                self.speaking = False


# ---------------- the window ----------------
class Companion:
    def __init__(self, root):
        self.root = root
        self.ui = queue.Queue()
        self.mt = MindThread(self.ui)
        self.voice = Voice()

        family = tkfont.nametofont("TkDefaultFont").actual()["family"]
        self.f_body = (family, 11)
        self.f_small = (family, 9)
        self.f_head = (family, 10, "bold")

        root.title("Companion")
        root.configure(bg=BG)
        root.geometry("980x560")
        root.minsize(820, 480)
        root.protocol("WM_DELETE_WINDOW", self.on_close)

        # left: face
        self.c = tk.Canvas(root, width=460, height=520, bg=BG, highlightthickness=0)
        self.c.pack(side="left", fill="y", padx=(16, 8), pady=16)

        # right: thoughts + chat
        right = tk.Frame(root, bg=BG)
        right.pack(side="left", fill="both", expand=True, padx=(8, 16), pady=16)

        top = tk.Frame(right, bg=BG)
        top.pack(fill="x")
        tk.Label(top, text="Private thoughts", bg=BG, fg=MUTED, font=self.f_head).pack(side="left")
        self.mute_btn = tk.Button(top, text="", command=self.toggle_voice, bg=BG, fg=MUTED, relief="flat",
                                  activebackground=BG, activeforeground=TEXT, font=self.f_small, bd=0)
        self.mute_btn.pack(side="right", padx=(8, 0))
        self.update_mute_label()
        self.show_thoughts = tk.BooleanVar(value=True)
        tk.Checkbutton(top, text="show", variable=self.show_thoughts, bg=BG, fg=MUTED,
                       selectcolor=PANEL, activebackground=BG, activeforeground=TEXT,
                       font=self.f_small, command=self.toggle_thoughts).pack(side="right")

        self.project_label = tk.Label(right, text="", bg=BG, fg=MUTED, font=self.f_small, anchor="w",
                                      justify="left", wraplength=440)
        self.project_label.pack(fill="x", pady=(4, 0))
        self.thoughts = self.make_text(right, height=11)
        self.thoughts.pack(fill="both", expand=True, pady=(4, 12))

        self.talk_label = tk.Label(right, text="Talk", bg=BG, fg=MUTED, font=self.f_head, anchor="w")
        self.talk_label.pack(fill="x")
        self.chat = self.make_text(right, height=9)
        self.chat.pack(fill="both", expand=True, pady=(4, 8))
        self.chat.tag_configure("you", foreground="#9fb3ff")
        self.chat.tag_configure("it", foreground=hexc(CALM))
        self.chat.tag_configure("info", foreground=MUTED, font=self.f_small)

        row = tk.Frame(right, bg=BG)
        row.pack(fill="x")
        self.entry = tk.Entry(row, bg=PANEL, fg=TEXT, insertbackground=TEXT, relief="flat",
                              font=self.f_body, highlightthickness=0)
        self.entry.pack(side="left", fill="x", expand=True, ipady=7)
        self.entry.bind("<Return>", lambda e: self.send())
        tk.Button(row, text="Send", command=self.send, bg="#24323a", fg=TEXT, relief="flat",
                  activebackground="#2f414b", activeforeground=TEXT, font=self.f_body,
                  padx=14).pack(side="left", padx=(8, 0))
        self.entry.focus_set()

        # face animation state
        self.speak_until = 0.0
        self.blink_start = 0.0
        self.next_blink = time.time() + random.uniform(2, 5)
        self.look = [0.0, 0.0]
        self.look_target = [0.0, 0.0]
        self.next_look = time.time() + 1
        self.color = CALM
        self.warmth = 0.3
        self.bounce_until = 0.0
        self.particles = []

        self.add_chat("info", f"Waking up. {self.mt.state.get('thought_count', 0)} thoughts so far.")
        if not self.voice.ok:
            self.add_chat("info", "Voice is off: run setup.bat once more to install it." +
                          (f" ({self.voice.error})" if self.voice.error else ""))
        self.mt.start()
        self.poll()
        self.animate()

    def make_text(self, parent, height):
        t = tk.Text(parent, height=height, bg=PANEL, fg=TEXT, relief="flat", wrap="word",
                    font=self.f_body, padx=10, pady=8, state="disabled", cursor="arrow",
                    highlightthickness=0, borderwidth=0)
        t.tag_configure("muted", foreground=MUTED, font=self.f_small)
        return t

    def append(self, widget, parts):
        widget.configure(state="normal")
        for text, tag in parts:
            widget.insert("end", text, tag)
        widget.configure(state="disabled")
        widget.see("end")

    def add_chat(self, who, text):
        if who == "you":
            self.append(self.chat, [("You  ", "you"), (text + "\n\n", "")])
        elif who == "it":
            self.append(self.chat, [("It  ", "it"), (text + "\n\n", "")])
        else:
            self.append(self.chat, [(text + "\n\n", "info")])

    def toggle_thoughts(self):
        if self.show_thoughts.get():
            self.thoughts.pack(fill="both", expand=True, pady=(4, 12), before=self.talk_label)
        else:
            self.thoughts.pack_forget()

    def send(self):
        text = self.entry.get().strip()
        if not text:
            return
        self.entry.delete(0, "end")
        self.add_chat("you", text)
        self.react("heart")
        mind.inbox.put(text)

    def update_mute_label(self):
        if not self.voice.ok:
            self.mute_btn.configure(text="voice not installed")
            return
        on = mind.CONFIG.get("voice_on", True)
        self.mute_btn.configure(text="🔊 voice on" if on else "🔇 voice off")

    def toggle_voice(self):
        mind.CONFIG["voice_on"] = not mind.CONFIG.get("voice_on", True)
        try:
            with open(mind.CONFIG_FILE, "w", encoding="utf-8") as f:
                json.dump(mind.CONFIG, f, indent=2)
        except OSError:
            pass
        self.update_mute_label()

    def speak(self, text):
        self.voice.say(text)
        self.speak_until = time.time() + min(6.0, 1.0 + len(text) / 18)

    def poll(self):
        try:
            while True:
                kind, payload = self.ui.get_nowait()
                if kind == "info":
                    self.add_chat("info", payload)
                elif kind == "reply":
                    self.add_chat("it", payload)
                    self.speak(payload)
                elif kind == "say":
                    self.add_chat("it", payload)
                    self.react("exclaim")
                    self.speak(payload)
                elif kind == "memory" and payload:
                    self.show_memory(payload)
        except queue.Empty:
            pass
        p = self.mt.state.get("project")
        text = ""
        if p:
            text = f"Investigating: {p['title']}  ·  step {len(p.get('notes', []))}"
            if p.get("answer"):
                text += f"\nSo far: {p['answer']}"
        if self.project_label.cget("text") != text:
            self.project_label.configure(text=text)
        self.root.after(150, self.poll)

    def show_memory(self, item):
        k = item["kind"]
        if k == "thought":
            head = f"{item['time'][-5:]}  {item.get('mode', '')}"
            if item.get("headline"):
                head += f"  ·  read: {item['headline']} ({item.get('source', '')})"
            elif item.get("project"):
                head += f"  ·  {item['project']}"
            self.append(self.thoughts, [(head + "\n", "muted"), (item["text"] + "\n\n", "")])
        elif k == "project":
            self.append(self.thoughts, [(f"{item['time'][-5:]}  finished investigation\n", "muted"),
                                        (item["text"] + "\n\n", "")])
        elif k == "summary":
            self.append(self.thoughts, [("rest · looking back\n", "muted"), (item["text"] + "\n\n", "")])

    # ---------- drawing the face ----------
    def talking(self, now):
        return self.voice.speaking or (not self.voice.on() and now < self.speak_until)

    def react(self, kind):
        now = time.time()
        self.bounce_until = now + 0.7
        if kind == "heart":
            self.warmth = 1.0
            for i in range(3):
                self.particles.append({"k": "heart", "x": 230 + random.uniform(-70, 70),
                                       "y": 110, "t0": now + i * 0.18, "life": 1.8})
        elif kind == "exclaim":
            self.warmth = max(self.warmth, 0.6)
            self.particles.append({"k": "!", "x": 365, "y": 95, "t0": now, "life": 1.6})

    def animate(self):
        now = time.time()
        st = self.mt.state
        m = st.get("moods", {})
        status = st.get("status", "idle")
        cur, energy = m.get("curiosity", 0.5), m.get("energy", 0.6)
        rest, social = m.get("restlessness", 0.3), m.get("social", 0.4)
        asleep = status in ("sleeping", "off", "offline")

        # colour follows mood
        if status in ("off", "offline"):
            target = OFF
        else:
            target = mix(CALM, CURIOUS, (cur - 0.4) * 1.4)
            target = mix(target, RESTLESS, (rest - 0.45) * 1.6)
            target = mix(target, SLEEPY, (0.45 - energy) * 1.8)
            if status == "sleeping":
                target = mix(target, SLEEPY, 0.7)
        self.color = mix(self.color, target, 0.06)
        self.warmth = max(0.0, self.warmth - 0.004)
        face_rgb = mix(self.color, (255, 255, 255), 0.3)
        face = hexc(face_rgb)
        ink = "#1b2327"
        blush = hexc(mix(face_rgb, (255, 120, 150), 0.35 + 0.35 * self.warmth))

        # body motion: breathing, bouncing, curious head tilt
        breath = math.sin(now * (1.0 + energy)) * (5 if status == "sleeping" else 3)
        bounce = -abs(math.sin((self.bounce_until - now) * 13)) * 16 if now < self.bounce_until else 0
        busy = status in ("thinking", "working", "reading", "playing", "wandering")
        tilt = 9 * math.sin(now * 0.8) if (busy or cur > 0.7) and not asleep else 0
        cx, cy = 230, 238 + breath + bounce

        # where the eyes look
        if now > self.next_look:
            reach = 10 + rest * 22
            if busy:
                self.look_target = [random.uniform(4, reach), random.uniform(-reach, -4)]
            elif status == "listening" or self.talking(now):
                self.look_target = [0, 0]
            else:
                self.look_target = [random.uniform(-reach, reach), random.uniform(-reach / 2, reach / 2)]
            self.next_look = now + random.uniform(0.6, 3.5) * (1.3 - rest)
        for i in range(2):
            self.look[i] += (self.look_target[i] - self.look[i]) * 0.12
        lx, ly = self.look

        # blinking
        if now > self.next_blink:
            self.blink_start = now
            self.next_blink = now + random.uniform(2.0, 6.0) * (0.5 + energy)
        bt = now - self.blink_start
        blink = 1.0 if bt > 0.16 else max(0.08, abs(bt - 0.08) / 0.08)

        c = self.c
        c.delete("all")
        rrect(c, 20, 20, 440, 400, 38, fill=SCREEN, outline="")

        # antenna, swaying more when restless
        sway = math.sin(now * (1.5 + rest * 4)) * (6 + rest * 14)
        c.create_line(cx, cy - 140, cx + sway * 0.4, cy - 168, cx + sway, cy - 188,
                      smooth=True, fill=face, width=5, capstyle="round")
        glow = hexc(mix(self.color, (255, 255, 255), 0.55 + 0.3 * math.sin(now * 3) * busy))
        c.create_oval(cx + sway - 12, cy - 200, cx + sway + 12, cy - 176, fill=glow, outline="")

        # head
        squash = 1 + 0.012 * math.sin(now * (1.0 + energy))
        hw, hh = 158 / squash, 142 * squash
        rrect(c, cx - hw, cy - hh, cx + hw, cy + hh, 120, fill=face, outline="")

        # cheeks
        r = 15 + 7 * self.warmth
        for sx in (-1, 1):
            c.create_oval(cx + sx * 104 - r * 1.4, cy + 38 - r * 0.7,
                          cx + sx * 104 + r * 1.4, cy + 38 + r * 0.7, fill=blush, outline="")

        # eyes
        happy = now < self.bounce_until and not asleep
        for side, ex in ((-1, -62), (1, 62)):
            x = cx + ex + lx * 0.6
            y = cy - 18 + ly * 0.5 - side * tilt * 0.6
            if asleep:
                c.create_line(x - 22, y, x, y + 12, x + 22, y, smooth=True, fill=ink, width=6, capstyle="round")
            elif happy:
                c.create_line(x - 22, y + 8, x, y - 12, x + 22, y + 8, smooth=True, fill=ink, width=7, capstyle="round")
            else:
                ew = 28 * (1 + 0.15 * cur)
                eh = 36 * (0.55 + 0.45 * energy) * (1 + 0.1 * cur) * blink
                c.create_oval(x - ew, y - eh, x + ew, y + eh, fill=ink, outline="")
                if eh > 12:
                    hx, hy, hr = x - ew * 0.3 + lx * 0.25, y - eh * 0.42, ew * 0.34
                    c.create_oval(hx - hr, hy - hr, hx + hr, hy + hr, fill="white", outline="")
                    sx2, sy2, sr = x + ew * 0.38, y + eh * 0.32, ew * 0.14
                    c.create_oval(sx2 - sr, sy2 - sr, sx2 + sr, sy2 + sr, fill="white", outline="")
                if rest > 0.65:  # little worried brows
                    c.create_line(x - 20, y - eh - 14 + side * 4, x + 20, y - eh - 14 - side * 4,
                                  fill=ink, width=4, capstyle="round")

        # mouth
        mx, my = cx + lx * 0.3, cy + 50 + ly * 0.2
        if status in ("off", "offline"):
            c.create_line(mx - 12, my, mx + 12, my, fill=ink, width=4, capstyle="round")
        elif self.talking(now):
            h = 7 + 13 * abs(math.sin(now * 11))
            c.create_oval(mx - 15, my - h / 2, mx + 15, my + h / 2, fill=ink, outline="")
            if h > 12:
                c.create_oval(mx - 8, my + h / 2 - 8, mx + 8, my + h / 2 - 1, fill="#ff8fa3", outline="")
        elif status == "sleeping":
            r = 5 + 2 * math.sin(now * 1.5)
            c.create_oval(mx - r, my - r, mx + r, my + r, outline=ink, width=3)
        else:
            s = max(-0.6, min(1.0, 0.15 + 0.6 * (1 - rest) + 0.5 * (energy - 0.5) + 0.2 * social))
            if s > 0.25:
                d = 4 + 7 * s
                c.create_line(mx - 20, my, mx - 10, my + d, mx, my, mx + 10, my + d, mx + 20, my,
                              smooth=True, fill=ink, width=4, capstyle="round")
            else:
                c.create_line(mx - 14, my + 3, mx - 5, my - 2, mx + 5, my + 2, mx + 14, my - 3,
                              smooth=True, fill=ink, width=4, capstyle="round")

        # thought bubble while thinking, z's while sleeping
        if busy:
            for i, (bx, by, br) in enumerate(((350, 112, 5), (366, 92, 8), (388, 66, 20))):
                a = 0.5 + 0.5 * math.sin(now * 4 - i)
                c.create_oval(bx - br, by - br, bx + br, by + br,
                              fill=hexc(mix((26, 35, 40), face_rgb, 0.4 + 0.5 * a)), outline="")
            c.create_text(388, 66, text="!" if status == "working" else "?" if cur > 0.6 else "…", fill=ink,
                          font=(self.f_body[0], 14, "bold"))
        if status == "sleeping":
            for i in range(3):
                t = (now * 0.5 + i / 3) % 1
                c.create_text(345 + i * 18 + t * 20, 120 - t * 70, text="z",
                              fill=hexc(mix(face_rgb, (26, 35, 40), t)),
                              font=(self.f_body[0], 12 + i * 5, "bold"))

        # little floating reactions
        alive = []
        for p in self.particles:
            t = (now - p["t0"]) / p["life"]
            if t > 1:
                continue
            alive.append(p)
            if t < 0:
                continue
            fade = hexc(mix((255, 120, 150) if p["k"] == "heart" else face_rgb, (26, 35, 40), t ** 2))
            if p["k"] == "heart":
                c.create_text(p["x"] + math.sin(t * 7) * 10, p["y"] - t * 80, text="♥", fill=fade,
                              font=(self.f_body[0], 18 + int(8 * (1 - t)), "bold"))
            else:
                c.create_text(p["x"], p["y"] - t * 20, text="!", fill=fade,
                              font=(self.f_body[0], 26, "bold"))
        self.particles = alive

        # mood readout
        label = {"thinking": "thinking", "listening": "listening", "sleeping": "sleeping",
                 "reading": "reading the news", "working": "working on its investigation",
                 "playing": "playing", "wandering": "letting its mind wander", "idle": "awake", "off": "off", "offline": "can't reach Ollama"}.get(status, status)
        c.create_text(230, 430, text=label, fill=TEXT, font=self.f_body)
        y = 462
        bar = hexc(self.color)
        for i, (name, v) in enumerate([("curious", cur), ("energy", energy),
                                       ("restless", rest), ("social", social)]):
            x0 = 40 + i * 100
            c.create_text(x0, y, text=name, fill=MUTED, font=self.f_small, anchor="w")
            c.create_rectangle(x0, y + 12, x0 + 80, y + 17, fill=PANEL, outline="")
            c.create_rectangle(x0, y + 12, x0 + 80 * v, y + 17, fill=bar, outline="")

        self.root.after(33, self.animate)

    def on_close(self):
        self.mt.stop_event.set()
        mind.set_status(self.mt.state, "off")
        self.root.after(150, self.root.destroy)


if __name__ == "__main__":
    root = tk.Tk()
    Companion(root)
    root.mainloop()

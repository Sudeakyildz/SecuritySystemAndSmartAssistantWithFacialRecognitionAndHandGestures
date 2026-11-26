"""Yüz Tanıma ve El Hareketleriyle Güvenlik Sistemi + Akıllı Asistan (ana uygulama).

Akış: Yüz tanıma (5 sn sabit) -> kişiye özel gizli el hareketi -> sesli/yazılı asistan.
"""
import os
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass
import json
import pickle
import queue
import threading
import time
import warnings
import tkinter as tk
from datetime import datetime
from pathlib import Path
from tkinter import ttk, messagebox

warnings.filterwarnings("ignore")
os.environ.setdefault("TF_CPP_MIN_LOG_LEVEL", "3")

import cv2
import numpy as np
import face_recognition
import mediapipe as mp
from PIL import Image, ImageTk

BASE = Path(__file__).resolve().parent
os.chdir(BASE)  # takvim_db ve veri yolları göreli

from assistant import VoiceAssistant, SUGGESTIONS  # noqa: E402
from speech import Speaker, Listener  # noqa: E402

try:  # Windows'ta keskin yazı
    import ctypes
    ctypes.windll.shcore.SetProcessDpiAwareness(1)
except Exception:
    pass

# ---- Renkler ---------------------------------------------------------
BG, CARD, CARD2 = "#0b1220", "#141c2f", "#1b2640"
TEXT, MUTED = "#e6ecf8", "#8b97b3"
ACCENT, OK, WARN, BAD = "#4cc2ff", "#34d399", "#fbbf24", "#f87171"
FONT = "Segoe UI"

DEFAULT_GESTURES = {  # kişi (küçük harf) -> gizli el hareketi etiketi
    "sude": "victory", "ataturk": "A", "cemyilmaz": "B", "centralcee": "C", "esterexposite": "D",
    "lebronjames": "E", "ricardoquaresma": "F", "stephencurry": "G", "travisscott": "I",
}
IDLE, FACE, HAND, ACTIVE = range(4)


class MainSystem:
    FACE_HOLD_SECONDS = 5.0
    HAND_TIMEOUT = 30.0
    HAND_FRAMES_NEEDED = 4
    HAND_MIN_PROB = 0.55
    FACE_TOLERANCE = 0.5

    def __init__(self):
        self.state = IDLE
        self.running = False
        self.ui_q = queue.Queue()
        self.latest = None
        self.user = None
        self.listening_enabled = True
        self.ready = False

        self.known_encodings, self.known_names = [], []
        self.hand_model = self.scaler = None
        self.gestures = self._load_gestures()
        self.mp_hands = mp.solutions.hands
        self.mp_draw = mp.solutions.drawing_utils
        self.hands = None

        self.speaker = Speaker(on_state=self._speaker_state)
        self.listener = None
        self.assistant = None

        self._build_ui()
        self.root.after(40, self._pump)
        self.root.after(33, self._render)
        threading.Thread(target=self._load_all, daemon=True).start()

    # ------------------------------------------------------------------
    # Veri / model yükleme
    # ------------------------------------------------------------------
    def _load_gestures(self):
        path = BASE / "gestures.json"
        if not path.exists():
            path.write_text(json.dumps(DEFAULT_GESTURES, ensure_ascii=False, indent=2), encoding="utf-8")
        try:
            return {k.lower(): v for k, v in json.loads(path.read_text(encoding="utf-8")).items()}
        except Exception:
            return dict(DEFAULT_GESTURES)

    def _load_all(self):
        self.ui(lambda: self._set_status("Modeller yükleniyor…", WARN))
        faces_dir = BASE / "data" / "faces"
        cache_path = BASE / "models" / "face_cache.pkl"
        (BASE / "models").mkdir(exist_ok=True)
        cache = {}
        try:
            cache = pickle.loads(cache_path.read_bytes())
        except Exception:
            pass
        new_cache = {}
        if faces_dir.exists():
            for person in sorted(p for p in faces_dir.iterdir() if p.is_dir()):
                for img in sorted(person.glob("*"))[:15]:
                    if img.suffix.lower() not in (".jpg", ".jpeg", ".png"):
                        continue
                    key = str(img)
                    mt = img.stat().st_mtime
                    if key in cache and cache[key][0] == mt:
                        enc = cache[key][1]
                    else:
                        try:
                            encs = face_recognition.face_encodings(face_recognition.load_image_file(key))
                            enc = encs[0] if encs else None
                        except Exception as e:
                            print(f"Yüz yüklenemedi {img.name}: {e}")
                            enc = None
                    new_cache[key] = (mt, enc)
                    if enc is not None:
                        self.known_encodings.append(enc)
                        self.known_names.append(person.name)
        try:
            cache_path.write_bytes(pickle.dumps(new_cache))
        except Exception:
            pass
        mp_, sp_ = BASE / "models" / "hand_gesture_model.pkl", BASE / "models" / "hand_scaler.pkl"
        if mp_.exists() and sp_.exists():
            self.hand_model = pickle.loads(mp_.read_bytes())
            self.scaler = pickle.loads(sp_.read_bytes())
        self.hands = self.mp_hands.Hands(static_image_mode=False, max_num_hands=1,
                                         min_detection_confidence=0.7, min_tracking_confidence=0.5)
        people = sorted(set(self.known_names))
        self.ready = True

        def done():
            problems = []
            if not people:
                problems.append("kayıtlı yüz yok (face_data_collection.py)")
            if self.hand_model is None:
                problems.append("el modeli yok (hand_data_collection.py + eğitim)")
            if problems:
                self._set_status("Eksik: " + "; ".join(problems), BAD)
                self.chat("Sistem", "Başlamadan önce eksikler var: " + "; ".join(problems) + ".", "sys")
            else:
                self._set_status("Hazır — 'Sistemi Başlat'a bas", OK)
                self.chat("Sistem", f"{len(people)} kişi, {len(self.known_encodings)} yüz örneği yüklendi.", "sys")
            self.btn_start.config(state=tk.NORMAL)
        self.ui(done)

    # ------------------------------------------------------------------
    # Arayüz
    # ------------------------------------------------------------------
    def _build_ui(self):
        r = self.root = tk.Tk()
        r.title("Güvenlik Sistemi ve Akıllı Asistan")
        r.geometry("1280x820")
        r.minsize(1100, 740)
        r.configure(bg=BG)
        r.protocol("WM_DELETE_WINDOW", self.quit)

        st = ttk.Style()
        st.theme_use("clam")
        st.configure("Face.Horizontal.TProgressbar", troughcolor=CARD2, background=ACCENT,
                     bordercolor=CARD2, lightcolor=ACCENT, darkcolor=ACCENT, thickness=10)

        # Üst çubuk
        top = tk.Frame(r, bg=BG)
        top.pack(fill="x", padx=24, pady=(18, 10))
        tk.Label(top, text="🛡  Güvenlik Sistemi & Akıllı Asistan", bg=BG, fg=TEXT,
                 font=(FONT, 20, "bold")).pack(side="left")
        self.chip = tk.Label(top, text="●  Beklemede", bg=CARD, fg=MUTED, font=(FONT, 11, "bold"),
                             padx=14, pady=6)
        self.chip.pack(side="right")

        body = tk.Frame(r, bg=BG)
        body.pack(fill="both", expand=True, padx=24, pady=(0, 20))
        body.columnconfigure(0, weight=5, uniform="a")
        body.columnconfigure(1, weight=4, uniform="a")
        body.rowconfigure(0, weight=1)

        # ---- Sol: kamera + adımlar ----
        left = tk.Frame(body, bg=CARD)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 12))
        self.cam = tk.Label(left, bg="#05080f", fg=MUTED, font=(FONT, 12),
                            text="Kamera kapalı\n\n'Sistemi Başlat'a basarak doğrulamayı başlat")
        self.cam.pack(fill="both", expand=True, padx=14, pady=(14, 8))

        self.hint = tk.Label(left, text="", bg=CARD, fg=TEXT, font=(FONT, 12), anchor="w")
        self.hint.pack(fill="x", padx=18)
        self.progress = ttk.Progressbar(left, style="Face.Horizontal.TProgressbar", maximum=100)
        self.progress.pack(fill="x", padx=18, pady=(6, 10))

        steps = tk.Frame(left, bg=CARD)
        steps.pack(fill="x", padx=14)
        self.step_lbl = []
        for i, name in enumerate(["1  Yüz Tanıma", "2  El Hareketi", "3  Asistan"]):
            l = tk.Label(steps, text="○  " + name, bg=CARD2, fg=MUTED, font=(FONT, 11, "bold"),
                         padx=12, pady=8, anchor="w")
            l.grid(row=0, column=i, sticky="ew", padx=4)
            steps.columnconfigure(i, weight=1)
            self.step_lbl.append((l, name))

        btns = tk.Frame(left, bg=CARD)
        btns.pack(fill="x", padx=14, pady=14)
        self.btn_start = self._button(btns, "▶  Sistemi Başlat", self.start, ACCENT, state=tk.DISABLED)
        self.btn_start.pack(side="left", padx=4)
        self.btn_stop = self._button(btns, "■  Durdur / Oturumu Kapat", self.stop, CARD2, fg=TEXT, state=tk.DISABLED)
        self.btn_stop.pack(side="left", padx=4)
        self._button(btns, "📅  Takvim", self.open_calendar, CARD2, fg=TEXT).pack(side="right", padx=4)

        # ---- Sağ: asistan ----
        right = tk.Frame(body, bg=CARD)
        right.grid(row=0, column=1, sticky="nsew")
        head = tk.Frame(right, bg=CARD)
        head.pack(fill="x", padx=18, pady=(14, 6))
        tk.Label(head, text="Akıllı Asistan", bg=CARD, fg=TEXT, font=(FONT, 15, "bold")).pack(side="left")
        self.mic_lbl = tk.Label(head, text="● Kapalı", bg=CARD, fg=MUTED, font=(FONT, 10, "bold"))
        self.mic_lbl.pack(side="right")
        self.btn_mic = self._button(head, "🎙 Mikrofon: Açık", self.toggle_mic, CARD2, fg=TEXT, small=True,
                                    state=tk.DISABLED)
        self.btn_mic.pack(side="right", padx=10)

        wrap = tk.Frame(right, bg=CARD2)
        wrap.pack(fill="both", expand=True, padx=14, pady=4)
        self.log = tk.Text(wrap, bg=CARD2, fg=TEXT, bd=0, highlightthickness=0, wrap="word",
                           font=(FONT, 11), padx=12, pady=10, state="disabled", cursor="arrow")
        sb = ttk.Scrollbar(wrap, command=self.log.yview)
        self.log.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.log.pack(fill="both", expand=True)
        self.log.tag_configure("user_name", foreground=ACCENT, font=(FONT, 9, "bold"), justify="right",
                               rmargin=8, spacing1=10)
        self.log.tag_configure("user", foreground="#0b1220", background=ACCENT, justify="right",
                               lmargin1=90, lmargin2=90, rmargin=8, spacing3=4)
        self.log.tag_configure("bot_name", foreground=OK, font=(FONT, 9, "bold"), spacing1=10, lmargin1=8)
        self.log.tag_configure("bot", foreground=TEXT, background="#26345a", lmargin1=8, lmargin2=8,
                               rmargin=90, spacing3=4)
        self.log.tag_configure("sys", foreground=MUTED, font=(FONT, 10, "italic"), justify="center", spacing1=8)

        chips = tk.Frame(right, bg=CARD)
        chips.pack(side="bottom", fill="x", padx=14, pady=(8, 0), before=wrap)
        self.chip_btns = []
        for i, s in enumerate(SUGGESTIONS[:8]):
            b = self._button(chips, s, lambda s=s: self.send(s), CARD2, fg=MUTED, small=True, state=tk.DISABLED)
            b.grid(row=i // 2, column=i % 2, sticky="ew", padx=3, pady=3)
            self.chip_btns.append(b)
        chips.columnconfigure((0, 1), weight=1, uniform="c")

        inp = tk.Frame(right, bg=CARD)
        inp.pack(side="bottom", fill="x", padx=14, pady=14, before=chips)
        self.entry = tk.Entry(inp, bg=CARD2, fg=TEXT, insertbackground=TEXT, bd=0, font=(FONT, 12),
                              disabledbackground=CARD2, disabledforeground=MUTED, state="disabled")
        self.entry.pack(side="left", fill="x", expand=True, ipady=9, padx=(0, 8))
        self.entry.bind("<Return>", lambda e: self.send_entry())
        self.btn_send = self._button(inp, "Gönder", self.send_entry, ACCENT, state=tk.DISABLED)
        self.btn_send.pack(side="right")

        self._refresh_steps()

    def _button(self, parent, text, cmd, bg, fg="#06101f", small=False, state=tk.NORMAL):
        b = tk.Button(parent, text=text, command=cmd, bg=bg, fg=fg, bd=0, relief="flat", cursor="hand2",
                      font=(FONT, 9 if small else 11, "bold"), padx=12 if small else 16,
                      pady=6 if small else 9, activebackground=bg, activeforeground=fg,
                      disabledforeground="#4b5675", state=state)
        base = bg
        b.bind("<Enter>", lambda e: b["state"] == "normal" and b.config(bg=self._shade(base)))
        b.bind("<Leave>", lambda e: b.config(bg=base))
        return b

    @staticmethod
    def _shade(hexc):
        c = [int(hexc[i:i + 2], 16) for i in (1, 3, 5)]
        c = [min(255, int(v * 1.18) + 8) for v in c]
        return "#%02x%02x%02x" % tuple(c)

    # -- UI yardımcıları (her zaman ana thread'de çalışır) -----------------
    def ui(self, fn):
        self.ui_q.put(fn)

    def _pump(self):
        try:
            while True:
                self.ui_q.get_nowait()()
        except queue.Empty:
            pass
        except Exception as e:
            print(f"[UI] {e!r}")
        self.root.after(40, self._pump)

    def _set_status(self, text, color=MUTED):
        self.chip.config(text="●  " + text, fg=color)

    def _refresh_steps(self):
        done = {IDLE: 0, FACE: 0, HAND: 1, ACTIVE: 3}[self.state]
        cur = {IDLE: -1, FACE: 0, HAND: 1, ACTIVE: 2}[self.state]
        for i, (lbl, name) in enumerate(self.step_lbl):
            if i < done or self.state == ACTIVE:
                lbl.config(text="✔  " + name, fg=OK)
            elif i == cur:
                lbl.config(text="◉  " + name, fg=ACCENT)
            else:
                lbl.config(text="○  " + name, fg=MUTED)

    def chat(self, who, text, kind):
        def add():
            self.log.config(state="normal")
            if kind == "sys":
                self.log.insert("end", text + "\n", "sys")
            else:
                stamp = datetime.now().strftime("%H:%M")
                self.log.insert("end", f"{who} · {stamp}\n", f"{kind}_name")
                self.log.insert("end", f" {text} \n", kind)
            self.log.config(state="disabled")
            self.log.see("end")
        self.ui(add)

    def _speaker_state(self, s):
        if self.state == ACTIVE and s == "speaking":
            self.ui(lambda: self.mic_lbl.config(text="● Konuşuyor", fg=WARN))

    def _render(self):
        fr = self.latest
        if fr is not None:
            try:
                w, h = max(self.cam.winfo_width(), 200), max(self.cam.winfo_height(), 150)
                ih, iw = fr.shape[:2]
                s = min(w / iw, h / ih)
                img = cv2.resize(cv2.cvtColor(fr, cv2.COLOR_BGR2RGB), (int(iw * s), int(ih * s)))
                self._photo = ImageTk.PhotoImage(Image.fromarray(img))
                self.cam.config(image=self._photo, text="")
            except Exception:
                pass
        self.root.after(33, self._render)

    # ------------------------------------------------------------------
    # Başlat / durdur
    # ------------------------------------------------------------------
    def start(self):
        if not self.ready:
            return
        if not self.known_encodings:
            messagebox.showwarning("Yüz verisi yok", "Önce 'python face_data_collection.py' ile yüzünü kaydet.")
            return
        if self.hand_model is None:
            messagebox.showwarning("El modeli yok", "Önce el hareketi verisi topla ve modeli eğit.")
            return
        self.stop(silent=True)
        self.user = None
        self.state = FACE
        self.running = True
        self.btn_start.config(state=tk.DISABLED)
        self.btn_stop.config(state=tk.NORMAL)
        self._refresh_steps()
        self._set_status("Yüz aranıyor…", ACCENT)
        threading.Thread(target=self._auth_loop, daemon=True).start()

    def stop(self, silent=False):
        self.running = False
        self.listening_enabled = False
        if self.assistant:
            for _, _, t in self.assistant.timers:
                t.cancel()
        self.speaker.stop()
        time.sleep(0.05)
        self.state = IDLE
        self.latest = None
        self.assistant = None
        if not silent:
            self.cam.config(image="", text="Kamera kapalı\n\n'Sistemi Başlat'a basarak doğrulamayı başlat")
            self._photo = None
            self.progress["value"] = 0
            self.hint.config(text="")
            self._refresh_steps()
            self._set_status("Hazır", OK)
            self.btn_start.config(state=tk.NORMAL)
            self.btn_stop.config(state=tk.DISABLED)
            self._set_assistant_enabled(False)
            self.mic_lbl.config(text="● Kapalı", fg=MUTED)

    def quit(self):
        self.running = False
        self.speaker.stop()
        try:
            self.root.destroy()
        except Exception:
            pass
        os._exit(0)

    def open_calendar(self):
        import subprocess
        subprocess.Popen([sys.executable, str(BASE / "takvim_gui.py")], cwd=str(BASE))

    # ------------------------------------------------------------------
    # Kimlik doğrulama döngüsü (arka plan thread)
    # ------------------------------------------------------------------
    def recognize_face(self, frame):
        small = cv2.resize(frame, (0, 0), fx=0.25, fy=0.25)
        rgb = cv2.cvtColor(small, cv2.COLOR_BGR2RGB)
        locs = face_recognition.face_locations(rgb)
        encs = face_recognition.face_encodings(rgb, locs)
        names = []
        for e in encs:
            d = face_recognition.face_distance(self.known_encodings, e)
            i = int(np.argmin(d))
            names.append(self.known_names[i] if d[i] <= self.FACE_TOLERANCE else "Bilinmeyen")
        return [(t * 4, r * 4, b * 4, l * 4) for t, r, b, l in locs], names

    def predict_gesture(self, lm):
        feats = [v for p in lm.landmark for v in (p.x, p.y, p.z)]
        x = self.scaler.transform([feats])
        proba = self.hand_model.predict_proba(x)[0]
        i = int(np.argmax(proba))
        return self.hand_model.classes_[i], float(proba[i])

    def _auth_loop(self):
        idx = int(os.environ.get("CAMERA_INDEX", 0))
        cap = cv2.VideoCapture(idx, cv2.CAP_DSHOW) if os.name == "nt" else cv2.VideoCapture(idx)
        if not cap.isOpened():
            self.ui(lambda: (messagebox.showerror("Kamera", "Kamera açılamadı. Başka bir uygulama kullanıyor olabilir."),
                             self.stop()))
            return
        faces = ([], [])
        candidate, hold_start, last_seen = None, None, 0
        hand_since, hand_hits = None, 0
        n = 0
        while self.running and self.state in (FACE, HAND):
            ok, frame = cap.read()
            if not ok:
                break
            n += 1
            now = time.time()
            if self.state == FACE:
                if n % 3 == 1:
                    faces = self.recognize_face(frame)
                    locs, names = faces
                    known = [x for x in names if x != "Bilinmeyen"]
                    if known:
                        name = known[0]
                        last_seen = now
                        if name != candidate:
                            candidate, hold_start = name, now
                        frac = min(1.0, (now - hold_start) / self.FACE_HOLD_SECONDS)
                        left = max(0, self.FACE_HOLD_SECONDS - (now - hold_start))
                        self.ui(lambda f=frac, l=left, nm=name: (
                            self.progress.config(value=f * 100),
                            self.hint.config(text=f"Hoş geldin {nm}! Yüzünü sabit tut… {l:.0f} sn", fg=TEXT)))
                        if frac >= 1.0:
                            self.user = candidate
                            self.state = HAND
                            hand_since, hand_hits = now, 0
                            self.ui(lambda: (self._refresh_steps(), self._set_status("El hareketi bekleniyor", WARN),
                                             self.progress.config(value=0)))
                    elif names:
                        candidate = None
                        self.ui(lambda: (self.progress.config(value=0),
                                         self.hint.config(text="Tanınmayan yüz — erişim yok", fg=BAD)))
                    elif now - last_seen > 1.5:
                        candidate = None
                        self.ui(lambda: (self.progress.config(value=0),
                                         self.hint.config(text="Kameraya bak, yüzün aranıyor…", fg=MUTED)))
                for (t, r, b, l), nm in zip(*faces):
                    col = (113, 211, 52) if nm != "Bilinmeyen" else (113, 113, 248)
                    cv2.rectangle(frame, (l, t), (r, b), col, 2)
                    cv2.putText(frame, nm, (l, max(20, t - 8)), cv2.FONT_HERSHEY_SIMPLEX, 0.7, col, 2)
            elif self.state == HAND:
                expected = self.gestures.get(self.user.lower())
                remain = self.HAND_TIMEOUT - (now - hand_since)
                if expected is None:
                    self.ui(lambda: messagebox.showwarning("El hareketi", f"{self.user} için gestures.json'da hareket tanımlı değil."))
                    break
                if remain <= 0:
                    self.state, candidate, hold_start = FACE, None, None
                    self.ui(lambda: (self._refresh_steps(), self._set_status("Süre doldu, yüz aranıyor…", BAD),
                                     self.hint.config(text="El hareketi süresi doldu, tekrar dene", fg=BAD)))
                    continue
                res = self.hands.process(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))
                if res.multi_hand_landmarks:
                    lm = res.multi_hand_landmarks[0]
                    self.mp_draw.draw_landmarks(frame, lm, self.mp_hands.HAND_CONNECTIONS)
                    g, p = self.predict_gesture(lm)
                    if str(g).lower() == str(expected).lower() and p >= self.HAND_MIN_PROB:
                        hand_hits += 1
                    else:
                        hand_hits = 0
                    self.ui(lambda h=hand_hits, r=remain: (
                        self.progress.config(value=min(100, h / self.HAND_FRAMES_NEEDED * 100)),
                        self.hint.config(text=f"Gizli el hareketini göster… ({r:.0f} sn)", fg=TEXT)))
                    if hand_hits >= self.HAND_FRAMES_NEEDED:
                        self.state = ACTIVE
                else:
                    hand_hits = 0
                    self.ui(lambda r=remain: (self.progress.config(value=0),
                                              self.hint.config(text=f"Elini kameraya göster… ({r:.0f} sn)", fg=MUTED)))
            self.latest = frame
        cap.release()
        if self.state == ACTIVE:
            self.ui(self._on_authenticated)
        elif self.running:
            self.ui(self.stop)

    # ------------------------------------------------------------------
    # Asistan
    # ------------------------------------------------------------------
    def _set_assistant_enabled(self, on):
        st = tk.NORMAL if on else tk.DISABLED
        self.entry.config(state="normal" if on else "disabled")
        self.btn_send.config(state=st)
        self.btn_mic.config(state=st)
        for b in self.chip_btns:
            b.config(state=st)

    def _on_authenticated(self):
        self._refresh_steps()
        self.progress.config(value=100)
        self.hint.config(text=f"Giriş başarılı — hoş geldin {self.user}!", fg=OK)
        self._set_status(f"Oturum açık: {self.user}", OK)
        self._set_assistant_enabled(True)
        self.listening_enabled = True
        self.btn_mic.config(text="🎙 Mikrofon: Açık")
        self.assistant = VoiceAssistant(
            user_name=self.user.capitalize(), speaker=self.speaker,
            on_reply=lambda t: self.chat("Asistan", t, "bot"),
            on_exit=lambda: self.ui(self.quit))
        threading.Thread(target=self._assistant_thread, daemon=True).start()

    def _assistant_thread(self):
        a = self.assistant
        a.greet()
        if self.listener is None:
            self.ui(lambda: self.mic_lbl.config(text="● Mikrofon hazırlanıyor…", fg=WARN))
            self.listener = Listener()
        if not self.listener.available:
            self.chat("Sistem", f"Mikrofon kullanılamıyor ({self.listener.error}). Yazarak komut verebilirsin.", "sys")
            self.ui(lambda: (self.mic_lbl.config(text="● Mikrofon yok", fg=BAD),
                             self.btn_mic.config(state=tk.DISABLED)))
            return
        while self.state == ACTIVE and self.assistant is a:
            if not self.listening_enabled:
                self.ui(lambda: self.mic_lbl.config(text="● Duraklatıldı", fg=MUTED))
                time.sleep(0.3)
                continue
            self.speaker.wait_idle()
            if self.speaker.busy:
                continue
            self.ui(lambda: self.mic_lbl.config(text="● Dinliyor", fg=OK))
            text = self.listener.listen(timeout=5, phrase_limit=12)
            if self.state != ACTIVE or self.assistant is not a:
                break
            if text:
                self.ui(lambda: self.mic_lbl.config(text="● İşleniyor", fg=ACCENT))
                self.chat("Sen", text, "user")
                a.process(text)
            elif self.listener.error:
                err, self.listener.error = self.listener.error, None
                self.chat("Sistem", err, "sys")

    def send_entry(self):
        t = self.entry.get().strip()
        if t:
            self.entry.delete(0, "end")
            self.send(t)

    def send(self, text):
        if not self.assistant:
            return
        self.chat("Sen", text, "user")
        threading.Thread(target=self.assistant.process, args=(text,), daemon=True).start()

    def toggle_mic(self):
        self.listening_enabled = not self.listening_enabled
        self.btn_mic.config(text="🎙 Mikrofon: Açık" if self.listening_enabled else "🎙 Mikrofon: Kapalı")

    def run(self):
        self.root.mainloop()


if __name__ == "__main__":
    MainSystem().run()

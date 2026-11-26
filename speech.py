"""Konuşma (TTS) ve dinleme (STT) katmanı.

TTS : edge-tts (tr-TR sinir ağı sesi, internet gerekir) -> olmazsa pyttsx3.
STT : SpeechRecognition + Google (tr-TR).
"""
import ctypes
import os
import queue
import tempfile
import threading
import time
import asyncio

try:
    import edge_tts
except ImportError:  # pragma: no cover
    edge_tts = None
try:
    import pyttsx3
except ImportError:  # pragma: no cover
    pyttsx3 = None
try:
    import speech_recognition as sr
except ImportError:  # pragma: no cover
    sr = None

VOICE = os.environ.get("TTS_VOICE", "tr-TR-EmelNeural")


def _mci(cmd):
    buf = ctypes.create_unicode_buffer(255)
    ctypes.windll.winmm.mciSendStringW(cmd, buf, 254, 0)
    return buf.value


class Speaker:
    """Tek bir arka plan thread'inde sıralı konuşan TTS."""

    def __init__(self, on_state=None):
        self.q = queue.Queue()
        self.on_state = on_state or (lambda s: None)
        self.busy = False
        self._offline = edge_tts is None or os.name != "nt"
        self._pytts = None
        self._stop_flag = False
        threading.Thread(target=self._worker, daemon=True).start()

    def speak(self, text):
        if text:
            self.q.put(text)

    def stop(self):
        """Kuyruğu boşalt ve çalan sesi kes."""
        try:
            while True:
                self.q.get_nowait()
        except queue.Empty:
            pass
        if os.name == "nt":
            _mci("stop tts")

    def wait_idle(self, timeout=60):
        t0 = time.time()
        while (self.busy or not self.q.empty()) and time.time() - t0 < timeout:
            time.sleep(0.05)

    # -- iç --
    def _worker(self):
        while True:
            text = self.q.get()
            self.busy = True
            self.on_state("speaking")
            try:
                if not self._offline:
                    try:
                        self._speak_edge(text)
                    except Exception as e:
                        print(f"[TTS] edge-tts başarısız, yerel sese geçiliyor: {e}")
                        self._offline = True
                        self._speak_local(text)
                else:
                    self._speak_local(text)
            finally:
                if self.q.empty():
                    self.busy = False
                    self.on_state("idle")

    def _speak_edge(self, text):
        fd, path = tempfile.mkstemp(suffix=".mp3")
        os.close(fd)
        try:
            asyncio.run(edge_tts.Communicate(text, VOICE).save(path))
            _mci("close tts")
            _mci(f'open "{path}" type mpegvideo alias tts')
            _mci("play tts wait")
            _mci("close tts")
        finally:
            try:
                os.remove(path)
            except OSError:
                pass

    def _speak_local(self, text):
        if pyttsx3 is None:
            return
        if self._pytts is None:
            self._pytts = pyttsx3.init()
            self._pytts.setProperty("rate", 165)
            for v in self._pytts.getProperty("voices"):
                if "turk" in v.name.lower() or "tr-" in str(v.languages).lower():
                    self._pytts.setProperty("voice", v.id)
                    break
        self._pytts.say(text)
        self._pytts.runAndWait()


class Listener:
    """Mikrofondan Türkçe konuşmayı metne çevirir."""

    def __init__(self):
        self.available = sr is not None
        self.error = None
        if not self.available:
            self.error = "SpeechRecognition kurulu değil"
            return
        self.rec = sr.Recognizer()
        self.rec.pause_threshold = 0.9
        self.rec.dynamic_energy_threshold = True
        self.mic = None
        try:
            self.mic = sr.Microphone()
            with self.mic as src:
                self.rec.adjust_for_ambient_noise(src, duration=1.0)
        except Exception as e:
            self.available = False
            self.error = f"Mikrofon açılamadı: {e}"

    def listen(self, timeout=6, phrase_limit=10):
        """Bir cümle dinle. Metin, None (sessizlik/anlaşılmadı) döndürür."""
        if not self.available:
            return None
        try:
            with self.mic as src:
                audio = self.rec.listen(src, timeout=timeout, phrase_time_limit=phrase_limit)
            return self.rec.recognize_google(audio, language="tr-TR").strip() or None
        except sr.WaitTimeoutError:
            return None
        except sr.UnknownValueError:
            return None
        except sr.RequestError as e:
            self.error = f"Konuşma servisine ulaşılamadı (internet?): {e}"
            time.sleep(2)
            return None
        except Exception as e:
            self.error = str(e)
            time.sleep(1)
            return None

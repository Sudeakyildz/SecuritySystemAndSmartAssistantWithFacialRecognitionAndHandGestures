"""Türkçe sesli asistan çekirdeği.

Arayüzden ve kameradan bağımsızdır: `VoiceAssistant.handle(metin)` bir yanıt üretir.
Konuşma (speech.py) ve arayüz (main_system.py) bunun üstüne bağlanır.
"""
import ast
import ctypes
import json
import os
import random
import re
import subprocess
import sys
import threading
import time
import urllib.parse
import webbrowser
from datetime import datetime, timedelta, date
from pathlib import Path

import requests

import takvim_db

try:
    import psutil
except ImportError:  # pragma: no cover
    psutil = None

BASE_DIR = Path(__file__).resolve().parent
NOTES_FILE = BASE_DIR / "notes.json"
UA = {"User-Agent": "AkilliAsistan/2.0 (egitim projesi)"}

# --------------------------------------------------------------------------
# Türkçe metin yardımcıları (fold: harf sayısını koruyarak aksanları atar)
# --------------------------------------------------------------------------
_FOLD = str.maketrans("çğıöşüâîû", "cgiosuaiu")


def tr_lower(s):
    return s.replace("İ", "i").replace("I", "ı").lower()


def clean(s):
    s = re.sub(r"[’'`\"!?;,()]", " ", s)
    return re.sub(r"\.(?!\d)", " ", s)


def fold(s):
    return tr_lower(s).translate(_FOLD)


UNITS = {"sifir": 0, "bir": 1, "iki": 2, "uc": 3, "dort": 4, "bes": 5, "alti": 6,
         "yedi": 7, "sekiz": 8, "dokuz": 9}
TENS = {"on": 10, "yirmi": 20, "otuz": 30, "kirk": 40, "elli": 50, "altmis": 60,
        "yetmis": 70, "seksen": 80, "doksan": 90}
NUMW = {**UNITS, **TENS, "yuz": 100, "bin": 1000}


def words_to_int(tokens):
    if not tokens:
        return None
    total = cur = 0
    for t in tokens:
        if t not in NUMW:
            return None
        v = NUMW[t]
        if v == 100:
            cur = (cur or 1) * 100
        elif v == 1000:
            total += (cur or 1) * 1000
            cur = 0
        else:
            cur += v
    return total + cur


def numberize(f):
    toks = f.split()
    out, i = [], 0
    while i < len(toks):
        if toks[i] in NUMW:
            j = i
            while j < len(toks) and toks[j] in NUMW:
                j += 1
            out.append(str(words_to_int(toks[i:j])))
            i = j
        else:
            out.append(toks[i])
            i += 1
    return " ".join(out)


def _num_of(tokens):
    if len(tokens) == 1 and tokens[0].isdigit():
        return int(tokens[0])
    return words_to_int(tokens)


def hm_from_tokens(tokens):
    n = len(tokens)
    for i in range(n, 0, -1):
        h = _num_of(tokens[:i])
        if h is None or not 0 <= h <= 23:
            continue
        rest = tokens[i:]
        if not rest:
            return h, 0
        m = _num_of(rest)
        if m is not None and 0 <= m <= 59:
            return h, m
    return None


NUMW_RE = "|".join(sorted(NUMW, key=len, reverse=True))
MONTHS = ["ocak", "subat", "mart", "nisan", "mayis", "haziran", "temmuz", "agustos",
          "eylul", "ekim", "kasim", "aralik"]
MONTH_TR = ["Ocak", "Şubat", "Mart", "Nisan", "Mayıs", "Haziran", "Temmuz", "Ağustos",
            "Eylül", "Ekim", "Kasım", "Aralık"]
DAYS = ["pazartesi", "sali", "carsamba", "persembe", "cuma", "cumartesi", "pazar"]
DAY_TR = ["Pazartesi", "Salı", "Çarşamba", "Perşembe", "Cuma", "Cumartesi", "Pazar"]


def fmt_date(d):
    return f"{d.day} {MONTH_TR[d.month - 1]} {DAY_TR[d.weekday()]}"


def parse_time(f, bare=False):
    """'saat 15:30', "15'te", 'saat on beş otuz', 'beş buçuk' -> (h, m) | None"""
    hm = None
    m = re.search(r"\b(\d{1,2})[:.](\d{2})\b", f)
    if m:
        hm = (int(m.group(1)), int(m.group(2)))
    if hm is None:
        m = re.search(r"\bsaat\s+(\d{1,2})\b(?:\s+(\d{2})\b)?(\s+bucuk)?", f)
        if m:
            hm = (int(m.group(1)), 30 if m.group(3) else int(m.group(2) or 0))
    if hm is None:
        m = re.search(r"\b(\d{1,2})\s*(?:te|ta|de|da)\b", f)
        if m:
            hm = (int(m.group(1)), 0)
    if hm is None:
        m = re.search(rf"\bsaat\s+((?:(?:{NUMW_RE})(?:da|de|ta|te)?\b\s*)+)(bucuk)?", f)
        if m:
            toks_ = [t if t in NUMW else re.sub(r"(da|de|ta|te)$", "", t) for t in m.group(1).split()]
            r = hm_from_tokens(toks_)
            if r:
                hm = (r[0], 30) if m.group(2) else r
    if hm is None and bare:
        toks = f.split()
        buc = "bucuk" in toks
        toks = [t for t in toks if t.isdigit() or t in NUMW]
        if toks:
            r = hm_from_tokens(toks)
            if r:
                hm = (r[0], 30) if buc else r
    if hm is None or not (0 <= hm[0] <= 23 and 0 <= hm[1] <= 59):
        return None
    h, mi = hm
    if h < 12 and re.search(r"\b(aksam|ogleden sonra|ikindi)", f):
        h += 12
    return h, mi


def parse_date(f, today=None):
    today = today or date.today()
    n = numberize(f)
    if re.search(r"\b(obur gun|yarindan sonra)", n):
        return today + timedelta(days=2)
    if re.search(r"\b(yarin|yarina|yarinki)", n):
        return today + timedelta(days=1)
    if re.search(r"\b(bugun|bugunku|bugune)", n):
        return today
    m = re.search(r"\b(\d{1,3})\s+(gun|hafta)\s+sonra", n)
    if m:
        return today + timedelta(days=int(m.group(1)) * (7 if m.group(2) == "hafta" else 1))
    if re.search(r"\b(haftaya|gelecek hafta)", n):
        return today + timedelta(days=7)
    m = re.search(rf"\b(\d{{1,2}})\s+({'|'.join(MONTHS)})\w*(?:\s+(20\d\d))?", n)
    if m:
        day, mon = int(m.group(1)), MONTHS.index(m.group(2)) + 1
        year = int(m.group(3)) if m.group(3) else today.year
        try:
            d = date(year, mon, day)
            if not m.group(3) and d < today:
                d = date(year + 1, mon, day)
            return d
        except ValueError:
            return None
    m = re.search(r"\b(\d{1,2})[./](\d{1,2})(?:[./](\d{2,4}))?\b", n)
    if m and not re.search(r"\d[:]\d", n):
        try:
            y = int(m.group(3)) if m.group(3) else today.year
            y = y + 2000 if y < 100 else y
            return date(y, int(m.group(2)), int(m.group(1)))
        except ValueError:
            pass
    m = re.search(r"\b(pazartesi|sali|carsamba|persembe|cumartesi|cuma|pazar)", n)
    if m:
        delta = (DAYS.index(m.group(1)) - today.weekday()) % 7 or 7
        return today + timedelta(days=delta)
    return None


def parse_duration(f):
    """Saniye cinsinden süre | None"""
    n = numberize(f)
    if re.search(r"\byarim saat", n):
        return 1800
    total, found = 0, False
    for m in re.finditer(r"(\d+)\s*(saniye|sn|dakika|dk|saat)\w*", n):
        v = int(m.group(1))
        unit = m.group(2)
        total += v * {"saniye": 1, "sn": 1, "dakika": 60, "dk": 60, "saat": 3600}[unit]
        found = True
    return total if found else None


PROVINCES = (
    "Adana Adıyaman Afyonkarahisar Ağrı Amasya Ankara Antalya Artvin Aydın Balıkesir Bilecik Bingöl "
    "Bitlis Bolu Burdur Bursa Çanakkale Çankırı Çorum Denizli Diyarbakır Edirne Elazığ Erzincan "
    "Erzurum Eskişehir Gaziantep Giresun Gümüşhane Hakkari Hatay Isparta Mersin İstanbul İzmir Kars "
    "Kastamonu Kayseri Kırklareli Kırşehir Kocaeli Konya Kütahya Malatya Manisa Kahramanmaraş Mardin "
    "Muğla Muş Nevşehir Niğde Ordu Rize Sakarya Samsun Siirt Sinop Sivas Tekirdağ Tokat Trabzon "
    "Tunceli Şanlıurfa Uşak Van Yozgat Zonguldak Aksaray Bayburt Karaman Kırıkkale Batman Şırnak "
    "Bartın Ardahan Iğdır Yalova Karabük Kilis Osmaniye Düzce"
).split()
_CITY_RE = re.compile(
    r"^(" + "|".join(sorted((fold(p) for p in PROVINCES), key=len, reverse=True)) +
    r")(?:da|de|ta|te|daki|deki|taki|teki|nin|nun|un|in|ya|ye|a|e)?$")
_PROV_BY_FOLD = {fold(p): p for p in PROVINCES}

APPS = {  # katlanmış anahtar -> (görünen ad, komut)
    "hesap makines": ("Hesap makinesi", "calc.exe"),
    "not defter": ("Not defteri", "notepad.exe"),
    "paint": ("Paint", "mspaint.exe"),
    "dosya gezgin": ("Dosya gezgini", "explorer.exe"),
    "gorev yoneticisi": ("Görev yöneticisi", "taskmgr.exe"),
    "komut istemi": ("Komut istemi", "cmd.exe"),
    "ayarlar": ("Ayarlar", "ms-settings:"),
    "spotify": ("Spotify", "spotify:"),
    "kamera": ("Kamera", "microsoft.windows.camera:"),
    "word": ("Word", "winword.exe"),
    "excel": ("Excel", "excel.exe"),
}
APP_PROC = {"hesap makines": "CalculatorApp.exe", "not defter": "notepad.exe", "paint": "mspaint.exe"}
SITES = {
    "youtube": "https://www.youtube.com", "google": "https://www.google.com",
    "gmail": "https://mail.google.com", "github": "https://github.com",
    "instagram": "https://www.instagram.com", "twitter": "https://twitter.com",
    "whatsapp": "https://web.whatsapp.com", "netflix": "https://www.netflix.com",
    "linkedin": "https://www.linkedin.com", "haber": "https://www.ntv.com.tr",
    "harita": "https://www.google.com/maps", "cevirmen": "https://translate.google.com",
    "tarayici": "https://www.google.com", "internet": "https://www.google.com",
    "chrome": "https://www.google.com", "edge": "https://www.google.com",
}

TYPES = [  # (katlanmış kök, görünen ad)
    ("toplanti", "toplantı"), ("gorev", "görev"), ("randevu", "randevu"),
    ("etkinlik", "etkinlik"), ("hatirlat", "hatırlatma"), ("sinav", "sınav"),
    ("ders", "ders"), ("proje", "proje"),
]
STOP = set("""ekle kaydet olustur planla yaz bugun yarin obur gun sonra saat bucuk icin bir bana benim
lutfen takvime takvimime takvimimize de da te ta aksam sabah ogleden ogle gece haftaya gelecek hafta
bu su ve ile var mi plan is sil tamamla bitti yaptim son tamamlandi olarak isaretle gorevi gorevini
toplantiyi toplantisini randevuyu cagir gunu gunun gunune gune""".split())

JOKES = [
    "Adamın biri doktora gitmiş: Doktor bey, unutkanlık başladı. Doktor: Ne zamandır? Adam: Ne ne zamandır?",
    "Temel, Dursun'a sormuş: Seni ikiye bölsem ne olursun? Dursun: Eşit olmam, çünkü bir tarafım hep daha uykulu.",
    "Bilgisayar neden doktora gitmiş? Çünkü virüs kapmış!",
    "Programcı markete gitmiş. Karısı: Bir ekmek al, yumurta varsa altı tane al. Adam altı ekmek almış. Çünkü yumurta varmış.",
    "Geçen gün taksi çevirdim, hâlâ dönüyor.",
    "Neden bilgisayarlar asla üşümez? Çünkü hep Windows'ları açıktır.",
    "Kitap okumayı çok severim, özellikle sayfaları çevirirken çıkan o sesi.",
]
QUOTES = [
    "Hayat bir gündür, o da bugündür.",
    "Başarının sırrı, başlangıç yapmaktır.",
    "Düşmeden kalkmayı öğrenemezsin; önemli olan her seferinde yeniden ayağa kalkmaktır.",
    "Yarının en iyi hazırlığı bugünü en iyi şekilde yaşamaktır.",
    "Yapabileceğine inan, yolun yarısını çoktan geçmişsindir.",
    "Küçük adımlar, büyük yolculukların başlangıcıdır.",
]

HELP = ("Saat, tarih ve hava durumunu söyleyebilirim. Sesi ve parlaklığı ayarlarım, müzik çalarım, "
        "zamanlayıcı ve hatırlatıcı kurarım, not alırım. Takvime görev ya da toplantı ekler, silerim ve "
        "okurum. Hesap yaparım, uygulama ve web sitesi açarım, internette arama yaparım, bir konu "
        "hakkında bilgi veririm, ekran görüntüsü alırım. Bir de sohbet ederim.")

SUGGESTIONS = [
    "Saat kaç", "Hava durumu", "Yarın hava nasıl", "Sesi kıs", "Parlaklığı yüzde 60 yap",
    "Tarkan çal", "10 dakika sonra beni uyar", "Yarın saat 15'te toplantı ekle",
    "Bugün neler var", "Not al süt almayı unutma", "25 çarpı 4 kaç eder", "Atatürk kimdir",
    "Hesap makinesini aç", "Google'da ara", "Ekran görüntüsü al", "Bir şaka yap",
]


class Reply:
    def __init__(self, text="", action=None):
        self.text = text
        self.action = action


# --------------------------------------------------------------------------
# Sistem kontrolleri
# --------------------------------------------------------------------------
def _tr_title(s):
    return " ".join((w[:1].replace("i", "İ").upper() + w[1:]) for w in s.split())


def _key(vk):
    u = ctypes.windll.user32
    u.keybd_event(vk, 0, 0, 0)
    u.keybd_event(vk, 0, 2, 0)


class SystemControl:
    @staticmethod
    def _endpoint():
        from pycaw.pycaw import AudioUtilities
        return AudioUtilities.GetSpeakers().EndpointVolume

    def get_volume(self):
        try:
            return round(self._endpoint().GetMasterVolumeLevelScalar() * 100)
        except Exception:
            return None

    def set_volume(self, pct):
        pct = max(0, min(100, pct))
        try:
            ep = self._endpoint()
            ep.SetMute(0, None)
            ep.SetMasterVolumeLevelScalar(pct / 100, None)
            return pct
        except Exception:
            return None

    def mute(self, on=True):
        try:
            self._endpoint().SetMute(1 if on else 0, None)
            return True
        except Exception:
            _key(0xAD)
            return False

    def is_muted(self):
        try:
            return bool(self._endpoint().GetMute())
        except Exception:
            return False

    @staticmethod
    def get_brightness():
        import screen_brightness_control as sbc
        return sbc.get_brightness()[0]

    @staticmethod
    def set_brightness(pct):
        import screen_brightness_control as sbc
        sbc.set_brightness(max(0, min(100, pct)))
        return max(0, min(100, pct))


# --------------------------------------------------------------------------
# Asistan
# --------------------------------------------------------------------------
class VoiceAssistant:
    def __init__(self, user_name="", speaker=None, on_reply=None, on_exit=None):
        self.user = (user_name or "").strip()
        self.speaker = speaker
        self.on_reply = on_reply or (lambda t: None)
        self.on_exit = on_exit or (lambda: None)
        self.sysc = SystemControl()
        self.pending = None          # çok adımlı diyalog için bir sonraki cevabı bekleyen fonksiyon
        self.timers = []             # (bitiş, mesaj, threading.Timer)
        self.lock = threading.RLock()
        self.default_city = os.environ.get("WEATHER_CITY", "İstanbul")
        takvim_db.init_db()
        self.handlers = [
            self.h_exit, self.h_stop, self.h_help, self.h_calendar, self.h_timer, self.h_notes,
            self.h_calc, self.h_system, self.h_datetime, self.h_weather, self.h_volume,
            self.h_brightness, self.h_media, self.h_apps, self.h_search, self.h_knowledge,
            self.h_smalltalk,
        ]

    # -- genel akış ---------------------------------------------------
    def say(self, text):
        if not text:
            return
        self.on_reply(text)
        if self.speaker:
            self.speaker.speak(text)

    def greet(self):
        h = datetime.now().hour
        zaman = "Günaydın" if 5 <= h < 12 else "İyi günler" if h < 18 else "İyi akşamlar"
        who = f" {self.user}" if self.user else ""
        self.say(f"{zaman}{who}! Ben asistanın. Ne yapmamı istersin? Yardım dersen neler yapabildiğimi anlatırım.")

    def process(self, text):
        """Metni işle, yanıtı hem arayüze hem sese ilet."""
        with self.lock:
            try:
                reply = self.handle(text)
            except Exception as e:  # asla çökme
                print(f"[Asistan] hata: {e!r}")
                reply = Reply("Bu isteği yaparken bir sorun oldu, tekrar dener misin?")
        self.say(reply.text)
        if reply.action == "exit":
            if self.speaker:
                self.speaker.wait_idle(8)
            self.on_exit()

    def handle(self, text):
        norm = tr_lower(clean(text)).strip()
        f = fold(norm)
        f = re.sub(r"\s+", " ", f)
        norm = re.sub(r"\s+", " ", norm)
        if not f:
            return Reply("")
        if self.pending:
            if re.search(r"\b(iptal|vazgectim|vazgec|bos ver|bosver)\b", f):
                self.pending = None
                return Reply("Tamam, vazgeçtim.")
            fn, self.pending = self.pending, None
            r = fn(norm, f)
            if r is not None:
                return r
        for h in self.handlers:
            r = h(norm, f)
            if r is not None:
                return r
        return Reply(random.choice([
            "Bunu tam anlayamadım. 'Yardım' diyerek neler yapabildiğimi öğrenebilirsin.",
            "Hmm, bunu yapamıyorum ya da anlayamadım. Başka türlü söyler misin?",
        ]))

    def ask(self, question, fn):
        self.pending = fn
        return Reply(question)

    # -- çıkış / durdurma / yardım ---------------------------------------
    def h_exit(self, norm, f):
        if f in {"kapat", "cikis", "cikis yap", "gorusuruz", "hosca kal", "hoscakal", "bay bay",
                 "sistemi kapat", "asistani kapat", "kapat kendini", "gule gule", "kendini kapat"}:
            return Reply(random.choice(["Görüşmek üzere!", "Hoşça kal, yine beklerim."]), "exit")

    def h_stop(self, norm, f):
        if f in {"sus", "dur", "yeter", "sessiz ol", "sustur", "tamam yeter", "sus artik"}:
            if self.speaker:
                self.speaker.stop()
            return Reply("")

    def h_help(self, norm, f):
        if re.search(r"\b(yardim|ne yapabilirsin|neler yapabilirsin|komutlar|ozellikler)", f):
            return Reply(HELP)

    # -- saat / tarih ----------------------------------------------------
    def h_datetime(self, norm, f):
        now = datetime.now()
        if re.search(r"\bsaat kac|\bsaati soyle|\bsaat ne\b|^saat$|zaman kac", f):
            return Reply(f"Saat {now.strftime('%H:%M')}.")
        if re.search(r"\b(tarih|bugun gunlerden|hangi gun|gunlerden ne|bugun ayin kaci|ayin kaci)", f):
            return Reply(f"Bugün {now.day} {MONTH_TR[now.month - 1]} {now.year}, {DAY_TR[now.weekday()]}.")
        if re.search(r"\bhangi ay|\bhangi yil|\bkacinci hafta", f):
            return Reply(f"Şu an {MONTH_TR[now.month - 1]} {now.year}.")

    # -- hava durumu -----------------------------------------------------
    def _find_city(self, f):
        for tok in f.split():
            m = _CITY_RE.match(tok)
            if m:
                return _PROV_BY_FOLD[m.group(1)]
        return None

    def h_weather(self, norm, f):
        if not re.search(r"\bhava\b(?! ?(?:ac|kapat))|\bhavalar|yagmur yagacak|sicaklik|kac derece|havasi", f):
            return None
        city = self._find_city(f) or self.default_city
        day = 1 if re.search(r"\byarin", f) else 2 if re.search(r"obur gun|yarindan sonra", f) else 0
        try:
            r = requests.get(f"https://wttr.in/{urllib.parse.quote(fold(city))}",
                             params={"format": "j1", "lang": "tr"}, headers=UA, timeout=8)
            r.raise_for_status()
            data = r.json()
            if day == 0:
                c = data["current_condition"][0]
                desc = (c.get("lang_tr") or c["weatherDesc"])[0]["value"].lower()
                return Reply(f"{city} için şu an hava {desc}, sıcaklık {c['temp_C']} derece, hissedilen "
                             f"{c['FeelsLikeC']} derece. Nem yüzde {c['humidity']}, rüzgar saatte "
                             f"{c['windspeedKmph']} kilometre.")
            w = data["weather"][day]
            hrs = w["hourly"][4]
            desc = (hrs.get("lang_tr") or hrs["weatherDesc"])[0]["value"].lower()
            gun = "yarın" if day == 1 else "öbür gün"
            return Reply(f"{city} için {gun} hava {desc}. En yüksek {w['maxtempC']}, en düşük "
                         f"{w['mintempC']} derece olacak.")
        except Exception as e:
            print(f"[Hava] {e!r}")
            return Reply("Hava durumunu şu an alamadım, internet bağlantını kontrol eder misin?")

    # -- ses / parlaklık -------------------------------------------------
    @staticmethod
    def _delta(f, base):
        if re.search(r"\b(cok|epey|iyice)\b", f):
            return base * 2
        if re.search(r"\b(biraz|azicik|hafif)\b", f):
            return max(2, base // 2)
        return base

    def h_volume(self, norm, f):
        if not re.search(r"\bses(i|ini|e|in)?\b|\bsessiz|\bmute\b", f):
            return None
        n = numberize(f)
        m = re.search(r"\b(\d{1,3})\b", n)
        if m and re.search(r"\byap|\bayarla|\bkoy|\bgetir|yuzde|%", n):
            v = self.sysc.set_volume(int(m.group(1)))
            return Reply(f"Ses yüzde {v} yapıldı." if v is not None else "Ses ayarlanamadı.")
        if re.search(r"sessize|sessiz|\bmute\b|sesi kapat|sesi sustur|sesi kes", f):
            self.sysc.mute(True)
            return Reply("Ses kapatıldı.")
        if re.search(r"\b(maksimum|tam|sonuna)\b", f) and re.search(r"\b(ac|yukselt|artir)", f):
            self.sysc.set_volume(100)
            return Reply("Ses sonuna kadar açıldı.")
        if re.search(r"ses kac|ses seviyesi|ses ne kadar", f):
            v = self.sysc.get_volume()
            return Reply(f"Ses seviyesi yüzde {v}." if v is not None else "Ses seviyesini okuyamadım.")
        up = re.search(r"\b(ac|artir|yukselt|yukari|coskulu|fazlalastir)\w*", f)
        down = re.search(r"\b(kis|azalt|dusur|alcalt|asagi|indir)\w*", f)
        if up or down:
            cur = self.sysc.get_volume()
            if cur is None:
                return Reply("Ses seviyesine erişemedim.")
            if self.sysc.is_muted() and up:
                self.sysc.mute(False)
            step = self._delta(f, 10)
            new = self.sysc.set_volume(cur + (step if up else -step))
            return Reply(f"Ses yüzde {new}.")
        return None

    def h_brightness(self, norm, f):
        if not re.search(r"\bparlak|\bekran(i)? (ac|kis|karart|aydinlat)|\bisigi|\bkarart|\baydinlat", f):
            return None
        try:
            n = numberize(f)
            m = re.search(r"\b(\d{1,3})\b", n)
            if m and re.search(r"\byap|\bayarla|yuzde|%", n):
                v = self.sysc.set_brightness(int(m.group(1)))
                return Reply(f"Parlaklık yüzde {v} yapıldı.")
            cur = self.sysc.get_brightness()
            step = self._delta(f, 15)
            if re.search(r"\b(kis|azalt|dusur|karart|alcalt)\w*", f):
                new = self.sysc.set_brightness(cur - step)
            elif re.search(r"\b(ac|artir|yukselt|aydinlat|arttir)\w*", f):
                new = self.sysc.set_brightness(cur + step)
            else:
                return Reply(f"Parlaklık yüzde {cur}.")
            return Reply(f"Parlaklık yüzde {new}.")
        except Exception as e:
            print(f"[Parlaklık] {e!r}")
            return Reply("Bu ekranın parlaklığını yazılımla değiştiremiyorum.")

    # -- müzik / medya ---------------------------------------------------
    def _youtube_play(self, query):
        for _ in range(2):
            try:
                r = requests.get("https://www.youtube.com/results", params={"search_query": query},
                                 headers={**UA, "Accept-Language": "tr"}, timeout=8)
                ids = re.findall(r'"videoId":"([\w-]{11})"', r.text)
                if ids:
                    webbrowser.open(f"https://www.youtube.com/watch?v={ids[0]}")
                    return Reply(f"{_tr_title(query)} açılıyor.")
                break
            except Exception as e:
                print(f"[YouTube] {e!r}")
        webbrowser.open("https://www.youtube.com/results?search_query=" + urllib.parse.quote(query))
        return Reply(f"{query} için YouTube aramasını açtım.")

    def h_media(self, norm, f):
        toks = f.split()
        mus = re.search(r"\b(muzi[kg]|sarki|parca|calan)\w*", f)
        if re.search(r"\b(sonraki|siradaki|atla|gec)\b", f) and (mus or len(toks) <= 3):
            _key(0xB0)
            return Reply("Sonraki şarkı.")
        if re.search(r"\b(onceki|geri sar|bir onceki)\b", f) and (mus or len(toks) <= 3):
            _key(0xB1)
            return Reply("Önceki şarkı.")
        if mus and re.search(r"\b(durdur|duraklat|kapat|sustur|dur|kes)\w*", f):
            _key(0xB3)
            return Reply("Müzik duraklatıldı.")
        if re.search(r"^(devam|devam et|oynat|muzige devam|muzigi baslat)$", f):
            _key(0xB3)
            return Reply("Devam ediyorum.")
        if any(t in {"cal", "calsana", "oynat", "calar", "cald", "dinlemek"} or
               (mus and t in {"ac", "baslat"}) for t in toks):
            drop = {"muzik", "muzigi", "muzigini", "sarki", "sarkisi", "sarkiyi", "parca", "cal", "calsana", "calar", "oynat",
                    "ac", "baslat", "bana", "bir", "benim", "icin", "lutfen", "youtubeda", "youtube", "da",
                    "de", "dinlemek", "istiyorum", "misin", "mi", "rastgele", "yi", "yu", "in"}
            q = " ".join(o for o, t in zip(norm.split(), toks) if t not in drop)
            if not q:
                return self.ask("Hangi şarkıyı ya da sanatçıyı çalayım?", lambda n, ff: self._youtube_play(n))
            return self._youtube_play(q)
        if mus and re.search(r"\b(ac|baslat|cal)", f):
            return self.ask("Hangi şarkıyı ya da sanatçıyı çalayım?", lambda n, ff: self._youtube_play(n))

    # -- zamanlayıcı -----------------------------------------------------
    def _fmt_dur(self, s):
        parts = []
        if s >= 3600:
            parts.append(f"{s // 3600} saat")
            s %= 3600
        if s >= 60:
            parts.append(f"{s // 60} dakika")
            s %= 60
        if s:
            parts.append(f"{s} saniye")
        return " ".join(parts) or "0 saniye"

    def h_timer(self, norm, f):
        if re.search(r"\b(zamanlayici|geri sayim|kronometre)\w* (iptal|sil|durdur|kapat)|\b(iptal|sil)\w* .*\b(zamanlayici|alarm)", f):
            for _, _, t in self.timers:
                t.cancel()
            n = len(self.timers)
            self.timers.clear()
            return Reply(f"{n} zamanlayıcı iptal edildi." if n else "Aktif zamanlayıcı yok.")
        if re.search(r"\b(zamanlayici|alarm)\w*.*(ne kadar|kac dakika|kaldi|var mi)|ne kadar kaldi", f):
            now = time.time()
            act = [(e, m) for e, m, t in self.timers if e > now]
            if not act:
                return Reply("Aktif zamanlayıcı yok.")
            return Reply("; ".join(f"{self._fmt_dur(int(e - now))} kaldı" + (f" ({m})" if m else "") for e, m in act))
        if not re.search(r"\b(zamanlayici|geri sayim|hatirlat|uyar|alarm|haber ver|bildir)\w*", f):
            return None
        secs = parse_duration(f)
        if secs is None or secs <= 0:
            return None
        drop = {"zamanlayici", "zamanlayiciyi", "kur", "kurar", "misin", "hatirlat", "hatirlatir", "beni", "uyar",
                "uyarir", "alarm", "sonra", "icin", "bana", "bir", "lutfen", "haber", "ver", "bildir", "sayim", "geri",
                "baslat", "olarak", "kuralim", "ayarla", "bugun", "yarin", "simdi", "sonra"}
        msg = " ".join(o for o, t in zip(norm.split(), f.split())
                       if t not in drop and not t.isdigit() and t not in NUMW
                       and not re.match(r"^(saniye|sn|dakika|dk|saat|yarim)\w*$", t))
        self._start_timer(secs, msg)
        extra = f" '{msg}' için" if msg else ""
        return Reply(f"Tamam, {self._fmt_dur(secs)}{extra} zamanlayıcı kuruldu.")

    def _start_timer(self, secs, msg):
        def fire():
            self.timers[:] = [x for x in self.timers if x[2] is not t]
            self.say(f"Süre doldu! {msg}" if msg else "Zamanlayıcı bitti!")
            _key(0)  # sistem sesi yerine kısa uyarı
            try:
                import winsound
                winsound.MessageBeep()
            except Exception:
                pass
        t = threading.Timer(secs, fire)
        t.daemon = True
        self.timers.append((time.time() + secs, msg, t))
        t.start()

    # -- notlar ----------------------------------------------------------
    def _load_notes(self):
        try:
            return json.loads(NOTES_FILE.read_text(encoding="utf-8"))
        except Exception:
            return []

    def _save_note(self, content):
        notes = self._load_notes()
        notes.append({"text": content.strip(), "time": datetime.now().strftime("%d.%m.%Y %H:%M")})
        NOTES_FILE.write_text(json.dumps(notes, ensure_ascii=False, indent=1), encoding="utf-8")
        return Reply(f"Not alındı: {content.strip()}")

    def h_notes(self, norm, f):
        if re.search(r"\bnot(lar)?(im|imi|lari|larimi)?\b.*\b(sil|temizle)\w*|\b(sil|temizle)\w*.*\bnotlar", f):
            if "not" in f.split() or re.search(r"\bnotlar", f):
                NOTES_FILE.write_text("[]", encoding="utf-8")
                return Reply("Tüm notlar silindi.")
        if re.search(r"\bnotlar(im|imi|i)?\b.*\b(oku|listele|goster|ne|neler|soyle)\w*|\bnotlarimi\b", f):
            notes = self._load_notes()
            if not notes:
                return Reply("Kayıtlı notun yok.")
            return Reply(f"{len(notes)} notun var. " + " ".join(f"{i + 1}. {n['text']}." for i, n in enumerate(notes[-5:], 0)))
        m = re.search(r"\bnot\s+(al|et|tut|yaz|kaydet)\w*", f)
        if m and "defter" not in f:
            after = norm[m.end():].strip(" :-")
            before = norm[:m.start()].strip()
            before = re.sub(r"\b(şunu|bunu|bana|benim için|bir|şöyle|lütfen)\b", " ", before).strip()
            content = after or before
            if content:
                return self._save_note(content)
            return self.ask("Ne not alayım?", lambda n, ff: self._save_note(n))

    # -- takvim ----------------------------------------------------------
    def _type_of(self, f, norm):
        toks = f.split()
        for stem, disp in TYPES:
            for t in toks:
                if t.startswith(stem):
                    return disp, t
        for t in toks:
            if t in {"is", "isim"}:
                return "iş", t
        for t in toks:
            if t.startswith("plan") and not t.startswith("planla"):
                return "plan", t
        return None, None

    def _is_junk(self, t, typ_tok):
        if t == typ_tok or t in STOP or t.isdigit() or t in NUMW or re.fullmatch(rf"({NUMW_RE})(da|de|ta|te)", t) or re.match(r"^\d{1,2}[:./]\d{2}", t):
            return True
        return any(t.startswith(x) for x in MONTHS + DAYS) or t.startswith(("takvim", "bugun", "yarin"))

    def _desc_of(self, norm, f, typ_tok):
        return " ".join(o for o, t in zip(norm.split(), f.split()) if not self._is_junk(t, typ_tok)).strip()

    def h_calendar(self, norm, f):
        typ, typ_tok = self._type_of(f, norm)
        takv = "takvim" in f
        add = re.search(r"\b(ekle|kaydet|olustur|planla|yaz|ayarla|koy)\w*", f)
        if takv and re.search(r"\b(kapat)\w*", f):
            return self._close_calendar()
        if takv and re.search(r"\b(ac|goster|baslat)\w*", f) and not re.search(r"ne var|neler", f):
            subprocess.Popen([sys.executable, str(BASE_DIR / "takvim_gui.py")], cwd=str(BASE_DIR))
            return Reply("Takvimi açıyorum.")
        if (typ or takv) and add:
            slots = {"type": typ or "görev", "desc": self._desc_of(norm, f, typ_tok),
                     "date": parse_date(f), "time": parse_time(f)}
            return self._cal_add(slots)
        if typ and re.search(r"\b(sil|iptal|kaldir)\w*", f):
            return self._cal_modify(norm, f, "delete")
        if typ and re.search(r"\b(tamamla|tamamlandi|bitti|bitir|yaptim|isaretle)\w*", f):
            return self._cal_modify(norm, f, "complete")
        listq = re.search(r"\b(ne var|neler var|var mi|listele|oku|goster|anlat|planim|programim|ajanda|ne yapacagim)\w*", f)
        own = re.search(r"\b(\w*(larim|lerim)|gorevim|toplantim|randevum|islerim)\b", f)
        daywords = re.search(r"\b(bugun|yarin|obur gun|bu hafta|haftaya|" + "|".join(DAYS) + r")", f)
        if listq and daywords and not add:
            return self._cal_list(f, typ)
        if own and typ and not add and not re.search(r"\b(sil|tamamla|iptal)", f):
            return self._cal_list(f, typ)
        if (typ or takv or re.search(r"\b(planim|programim|ajanda|planlarim)", f)) and listq:
            return self._cal_list(f, typ)
        if re.search(r"\b(planim|planlarim|programim|ajandam)\b", f):
            return self._cal_list(f, None)

    def _close_calendar(self):
        if psutil:
            n = 0
            for p in psutil.process_iter(["cmdline"]):
                try:
                    if p.info["cmdline"] and any("takvim_gui.py" in c for c in p.info["cmdline"]):
                        p.terminate()
                        n += 1
                except Exception:
                    pass
            return Reply("Takvim kapatıldı." if n else "Açık takvim penceresi yok.")
        return Reply("Takvim penceresini kapatamadım.")

    def _cal_add(self, s):
        if s["date"] is None:
            def got(n, ff):
                d = parse_date(ff)
                if d is None:
                    return Reply("Tarihi anlayamadım. 'yarın', 'cuma' ya da '5 Haziran' gibi söyler misin?")
                s["date"] = d
                return self._cal_add(s)
            return self.ask("Hangi gün için?", got)
        if s["time"] is None and not s.get("no_time"):
            def got_t(n, ff):
                if re.search(r"\b(farketmez|fark etmez|saat yok|saatsiz|gerek yok)", ff):
                    s["no_time"] = True
                    return self._cal_add(s)
                t = parse_time(numberize(ff) if False else ff, bare=True)
                if t is None:
                    return Reply("Saati anlayamadım. '15:30' ya da 'on beş otuz' gibi söyler misin? Saat önemli değilse 'fark etmez' de.")
                s["time"] = t
                return self._cal_add(s)
            return self.ask("Saat kaçta? Önemli değilse 'fark etmez' diyebilirsin.", got_t)
        tstr = f"{s['time'][0]:02d}:{s['time'][1]:02d}" if s["time"] else ""
        dstr = s["date"].strftime("%Y-%m-%d")
        if tstr and not s.get("confirmed"):
            ex = takvim_db.get_task_by_datetime(dstr, tstr)
            if ex:
                def yn(n, ff):
                    if re.search(r"\b(evet|tamam|olur|ekle|yine de)", ff):
                        s["confirmed"] = True
                        return self._cal_add(s)
                    return Reply("Tamam, eklemedim.")
                return self.ask(f"Bu saatte zaten '{ex[1]}' var. Yine de ekleyeyim mi?", yn)
        takvim_db.add_task(s["type"], s["desc"], dstr, tstr)
        extra = f" ({s['desc']})" if s["desc"] else ""
        return Reply(f"Tamam, {fmt_date(s['date'])}{' saat ' + tstr if tstr else ''} için {s['type']}{extra} eklendi.")

    def _cal_list(self, f, typ):
        today = date.today()
        if re.search(r"\bbu hafta|\bhaftalik", f):
            days = [today + timedelta(days=i) for i in range(7)]
        else:
            days = [parse_date(f) or today]
        out = []
        for d in days:
            tasks = takvim_db.get_all_tasks_by_date(d.strftime("%Y-%m-%d"))
            if typ and typ != "plan":
                tasks = [t for t in tasks if typ in (t[1] or "").lower()]
            for t in sorted(tasks, key=lambda x: x[4] or ""):
                st = "tamamlandı" if t[5] else ""
                out.append(f"{fmt_date(d) + ' ' if len(days) > 1 else ''}{t[4] or ''} {t[1]}{' ' + t[2] if t[2] else ''} {st}".strip())
        label = (typ or "planın")
        when = "bu hafta" if len(days) > 1 else ("bugün" if days[0] == today else fmt_date(days[0]))
        if not out:
            return Reply(f"{when[:1].upper() + when[1:]} için kayıtlı {label} yok.")
        when = when[:1].upper() + when[1:]
        return Reply(f"{when} için {len(out)} kayıt var: " + "; ".join(out) + ".")

    def _cal_modify(self, norm, f, mode):
        verb = "silindi" if mode == "delete" else "tamamlandı olarak işaretlendi"
        d = parse_date(f)
        t = parse_time(f)
        if re.search(r"\bson\b|\bsonuncu|\ben son", f) or (d is None and t is None):
            task = takvim_db.get_last_task()
        else:
            cands = takvim_db.get_all_tasks_by_date((d or date.today()).strftime("%Y-%m-%d"))
            if t:
                cands = [c for c in cands if c[4] == f"{t[0]:02d}:{t[1]:02d}"]
            if len(cands) > 1:
                def pick(n, ff):
                    tt = parse_time(ff, bare=True)
                    sel = [c for c in cands if tt and c[4] == f"{tt[0]:02d}:{tt[1]:02d}"]
                    if len(sel) != 1:
                        return Reply("Hangisi olduğunu anlayamadım.")
                    return self._apply(sel[0], mode, verb)
                lst = ", ".join(f"saat {c[4] or '—'} {c[1]}" for c in cands)
                return self.ask(f"O gün {len(cands)} kayıt var: {lst}. Hangisinin saatini söylersin?", pick)
            task = cands[0] if cands else None
        if not task:
            return Reply("Böyle bir kayıt bulamadım.")
        return self._apply(task, mode, verb)

    def _apply(self, task, mode, verb):
        (takvim_db.delete_task if mode == "delete" else takvim_db.mark_task_completed)(task[0])
        try:
            when = fmt_date(datetime.strptime(task[3], "%Y-%m-%d").date())
        except ValueError:
            when = task[3]
        return Reply(f"{when} {task[4] or ''} {task[1]} kaydı {verb}.".replace("  ", " "))

    # -- hesap makinesi --------------------------------------------------
    def h_calc(self, norm, f):
        n = numberize(f)
        ops = {"arti": "+", "eksi": "-", "carpi": "*", "kere": "*", "bolu": "/", "bolunur": "/"}
        toks = []
        for t in n.split():
            t = t.replace("x", "*") if re.fullmatch(r"x", t) else t
            if t in ops:
                toks.append(ops[t])
            elif re.fullmatch(r"\d+([.,]\d+)?", t):
                toks.append(t.replace(",", "."))
            elif re.fullmatch(r"[+\-*/]", t):
                toks.append(t)
        nums = [t for t in toks if t[0].isdigit()]
        opn = [t for t in toks if t in "+-*/"]
        if len(nums) < 2 or not opn:
            return None
        if not (re.search(r"\bkac eder|\bnedir|\bsonuc|\bhesapla|\beder\b", f) or
                any(w in f.split() for w in ops)):
            return None
        expr = "".join(toks)
        if not re.fullmatch(r"[\d+\-*/.]+", expr):
            return None
        try:
            val = _safe_eval(expr)
        except ZeroDivisionError:
            return Reply("Sıfıra bölemem.")
        except Exception:
            return None
        txt = str(int(val)) if float(val).is_integer() else f"{val:.4f}".rstrip("0").rstrip(".").replace(".", " virgül ")
        return Reply(f"Sonuç {txt}.")

    # -- sistem ----------------------------------------------------------
    def h_system(self, norm, f):
        if re.search(r"ekran goruntusu|ekran resmi|screenshot|ekrani kaydet", f):
            try:
                from PIL import ImageGrab
                folder = Path.home() / "Pictures"
                folder.mkdir(exist_ok=True)
                path = folder / f"ekran_{datetime.now():%Y%m%d_%H%M%S}.png"
                ImageGrab.grab().save(path)
                return Reply(f"Ekran görüntüsü Resimler klasörüne kaydedildi.")
            except Exception as e:
                return Reply(f"Ekran görüntüsü alınamadı: {e}")
        if re.search(r"\bkilitle", f):
            ctypes.windll.user32.LockWorkStation()
            return Reply("Bilgisayar kilitleniyor.")
        if re.search(r"\b(pil|batarya|sarj)\b", f) and psutil:
            b = psutil.sensors_battery()
            if not b:
                return Reply("Bu bilgisayarda pil bilgisi yok.")
            return Reply(f"Pil yüzde {round(b.percent)}, {'şarjda' if b.power_plugged else 'şarj olmuyor'}.")
        if re.search(r"\b(islemci|cpu|bellek|ram)\b|sistem durumu|bilgisayar nasil", f) and psutil:
            return Reply(f"İşlemci kullanımı yüzde {round(psutil.cpu_percent(interval=0.5))}, "
                         f"bellek kullanımı yüzde {round(psutil.virtual_memory().percent)}.")

    # -- uygulama / web / arama -----------------------------------------
    def h_apps(self, norm, f):
        opening = re.search(r"\b(ac|acar misin|baslat|calistir|git)\w*", f)
        closing = re.search(r"\bkapat\w*", f)
        if not (opening or closing):
            return None
        for key, (name, cmd) in APPS.items():
            if key in f:
                if closing:
                    proc = APP_PROC.get(key)
                    if not proc:
                        return Reply(f"{name} uygulamasını kapatamıyorum.")
                    subprocess.run(["taskkill", "/IM", proc], capture_output=True)
                    return Reply(f"{name} kapatılıyor.")
                os.startfile(cmd) if cmd.endswith(":") else subprocess.Popen(cmd, shell=True)
                return Reply(f"{name} açılıyor.")
        if opening:
            for key, url in SITES.items():
                if key in f:
                    webbrowser.open(url)
                    return Reply(f"{key.capitalize()} açılıyor.")

    def _web_search(self, q, site="google"):
        if site == "youtube":
            webbrowser.open("https://www.youtube.com/results?search_query=" + urllib.parse.quote(q))
        else:
            webbrowser.open("https://www.google.com/search?q=" + urllib.parse.quote(q))
        return Reply(f"{q} için {'YouTube' if site == 'youtube' else 'Google'} aramasını açtım.")

    def h_search(self, norm, f):
        toks = f.split()
        if not any(t in {"ara", "arat", "arama", "arastir", "bak"} or t.startswith("arastir") for t in toks):
            return None
        site = "youtube" if "youtube" in f else "google"
        drop = {"ara", "arat", "arama", "arastir", "yap", "internette", "internet", "googleda", "google", "youtubeda",
                "youtube", "bana", "bir", "icin", "lutfen", "da", "de", "bak", "webde", "yi", "yu", "i", "u"}
        q = " ".join(o for o, t in zip(norm.split(), toks) if t not in drop)
        if not q:
            return self.ask("Ne aramamı istersin?", lambda n, ff: self._web_search(n, site))
        return self._web_search(q, site)

    # -- bilgi (Vikipedi) ------------------------------------------------
    def h_knowledge(self, norm, f):
        m = re.search(r"^(.*?)\s*\b(nedir|kimdir|ne demek|nerede|hakkinda bilgi|anlatir misin|kim bu)\b", f)
        q = None
        if m and m.group(1).strip():
            q = norm[:len(m.group(1))].strip()
        else:
            m = re.search(r"^(kim|ne|nedir)\s+(.+)$", f)
            if m and re.match(r"^(kim|ne)\s+(\w+)", f) and len(f.split()) > 1:
                return None
        if not q:
            return None
        q = re.sub(r"\b(bana|bir|şu|bu|lütfen|bilgi ver|hakkında)\b", " ", q).strip()
        if not q or len(q) < 2:
            return None
        try:
            s = requests.get("https://tr.wikipedia.org/w/api.php", headers=UA, timeout=8, params={
                "action": "query", "list": "search", "srsearch": q, "format": "json", "srlimit": 1})
            hits = s.json()["query"]["search"]
            if not hits:
                return Reply(f"{q} hakkında bir şey bulamadım.")
            title = hits[0]["title"]
            r = requests.get("https://tr.wikipedia.org/api/rest_v1/page/summary/" + urllib.parse.quote(title),
                             headers=UA, timeout=8)
            extract = re.sub(r"\([^)]*\)", "", r.json().get("extract", "")).strip()
            sents = re.split(r"(?<=[.!?])\s+", extract)
            text = " ".join(sents[:2])[:420]
            return Reply(text or f"{title} hakkında özet bulamadım.")
        except Exception as e:
            print(f"[Vikipedi] {e!r}")
            return Reply("Bilgiye şu an ulaşamadım, internet bağlantını kontrol eder misin?")

    # -- sohbet ----------------------------------------------------------
    def h_smalltalk(self, norm, f):
        who = self.user or "dostum"
        rules = [
            (r"\b(merhaba|selam|selamlar|hey|naber)\b", [f"Merhaba {who}!", "Selam, nasıl yardımcı olabilirim?"]),
            (r"gunaydin", [f"Günaydın {who}! Güzel bir gün olsun."]),
            (r"iyi geceler", ["İyi geceler, tatlı rüyalar!"]),
            (r"iyi aksamlar", ["İyi akşamlar!"]),
            (r"nasilsin|ne haber|iyi misin|nasil gidiyor", ["Harikayım, sorduğun için teşekkürler! Sen nasılsın?", "Çok iyiyim, sen nasılsın?"]),
            (r"ne yapiyorsun|naptin", ["Seni dinliyorum, bir şey yapmamı ister misin?"]),
            (r"(kimsin|adin ne|ismin ne|sen kimsin|kendini tanit)", ["Ben yüz tanıma ve el hareketleriyle girişi doğrulanan akıllı asistanım."]),
            (r"(ben kimim|beni taniyor musun|adim ne|ismim ne)", [f"Sen {who}, yüzünden seni tanıdım."]),
            (r"tesekkur|sag ol|eyvallah|saol", ["Rica ederim!", "Ne demek, her zaman!"]),
            (r"\b(seni seviyorum|aferin|harikasin|super|bravo)", ["Çok teşekkür ederim, sen de harikasın!"]),
            (r"yoruldum|bitkinim|uykum var", ["Anlıyorum. Biraz dinlenmek iyi gelir. İstersen sakin bir müzik açabilirim."]),
            (r"sikildim|canim sikiliyor", ["Bir şaka yapayım mı? Ya da müzik açabilirim."]),
            (r"mutluyum|cok iyiyim|harika", ["Bunu duyduğuma çok sevindim!"]),
            (r"uzgunum|moralim bozuk|kotuyum", ["Üzüldüm. İstersen biraz konuşalım ya da moral verici bir söz söyleyeyim."]),
            (r"saka|fikra|guldur", JOKES),
            (r"guzel soz|anlamli bir soz|motive|ilham|soz soyle", QUOTES),
            (r"yazi tura", ["Yazı!", "Tura!"]),
            (r"zar at", [lambda: f"Zar {random.randint(1, 6)} geldi."]),
            (r"1 ile \d+ arasi|sayi tut|rastgele sayi", [lambda: f"Aklımdaki sayı {random.randint(1, 10)}."]),
            (r"kac yasindasin", ["Yaşım yok ama her gün biraz daha öğreniyorum."]),
            (r"^(evet|tamam|olur|peki|anladim)$", ["Anlaşıldı."]),
            (r"^(hayir|yok|olmaz)$", ["Peki, tamam."]),
        ]
        n = numberize(f)
        for pat, answers in rules:
            if re.search(pat, n):
                a = random.choice(answers)
                return Reply(a() if callable(a) else a)


def _safe_eval(expr):
    """Yalnızca sayılar ve + - * / içeren ifadeyi güvenle hesapla."""
    def ev(node):
        if isinstance(node, ast.Expression):
            return ev(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            return node.value
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
            v = ev(node.operand)
            return v if isinstance(node.op, ast.UAdd) else -v
        if isinstance(node, ast.BinOp):
            a, b = ev(node.left), ev(node.right)
            if isinstance(node.op, ast.Add):
                return a + b
            if isinstance(node.op, ast.Sub):
                return a - b
            if isinstance(node.op, ast.Mult):
                return a * b
            if isinstance(node.op, ast.Div):
                return a / b
        raise ValueError("izin verilmeyen ifade")
    return ev(ast.parse(expr, mode="eval"))

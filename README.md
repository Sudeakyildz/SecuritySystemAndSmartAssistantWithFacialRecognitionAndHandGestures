# Yüz Tanıma ve El Hareketleriyle Güvenlik Sistemi ve Akıllı Asistan

**Security System and Smart Assistant with Facial Recognition and Hand Gestures**

Yüz tanıma, kişiye özel el hareketi doğrulaması ve Türkçe sesli asistan özelliklerini bir araya getiren masaüstü uygulaması. Eğitim ve proje amaçlı geliştirilmiştir.

---

## Özellikler

- **Yüz tanıma** — Kamera ile kullanıcı tanıma
- **5 saniye doğrulama** — Sabit yüz süresi kontrolü
- **El hareketi tanıma** — Kişiye atanmış el işareti (A–I) ile giriş
- **Türkçe sesli asistan** — Sesli komutlarla takvim, hava durumu, müzik, ses/parlaklık
- **Takvim entegrasyonu** — Görev ve toplantı ekleme/silme/tamamlandı (sesli)
- **Çevrimdışı ses** — İsteğe bağlı Vosk ile Türkçe STT

## Gereksinimler

- Python 3.8+
- Windows 10/11 (test edilmiş)
- Kamera (webcam), mikrofon, hoparlör

## Kurulum

```bash
git clone https://github.com/Sudeakyildz/SecuritySystemAndSmartAssistantWithFacialRecognitionAndHandGestures.git
cd SecuritySystemAndSmartAssistantWithFacialRecognitionAndHandGestures
pip install -r requirements.txt
```

### İsteğe bağlı (sesli asistan için)

- **Vosk (çevrimdışı Türkçe):** [vosk-model-small-tr-0.3](https://alphacephei.com/vosk/models) indirip proje köküne `vosk-model-small-tr-0.3` klasörü olarak çıkarın.
- **Ses/parlaklık:** Windows’ta `pycaw` ve `screen_brightness_control` kullanılır (opsiyonel).

### Görseller (opsiyonel)

Arayüzde avatar ve ikon göstermek için `images/` klasörü oluşturup şu dosyaları ekleyebilirsiniz:

- `images/avatar.png` — Ana ekran avatar
- `images/assistant_icon.png` — Asistan ikonu

Yoksa uygulama bu görseller olmadan da çalışır.

## Kullanım

1. **Yüz verisi topla:** `python face_data_collection.py`
2. **El hareketi verisi topla:** `python hand_data_collection.py`
3. **(İsteğe bağlı)** Ses verisi: `python voice_data_collection.py`
4. **Ana uygulama:** `python main_system.py` → "Sistemi Başlat"

Detaylı adımlar ve sorun giderme: **[KULLANIM_KILAVUZU.md](KULLANIM_KILAVUZU.md)**

## Proje Yapısı

| Dosya / Klasör | Açıklama |
|----------------|----------|
| `main_system.py` | Ana uygulama (GUI, yüz/el/sesli asistan) |
| `face_data_collection.py` | Yüz verisi toplama |
| `hand_data_collection.py` | El hareketi verisi toplama |
| `voice_data_collection.py` | Sesli komut verisi toplama |
| `face_hand_recognition.py` | Yüz/el model eğitimi |
| `train_voice_command_model.py` | Sesli komut modeli eğitimi |
| `takvim_db.py` / `takvim_gui.py` | Takvim veritabanı ve arayüz |
| `data/` | Yüz, el ve ses verileri (oluşturulur) |
| `models/` | Eğitilmiş modeller (oluşturulur) |

## Lisans

Eğitim amaçlıdır. Ticari veya güvenlik amaçlı kullanım için ek testler önerilir.

## İletişim

Proje sahibi: [Sudeakyildz](https://github.com/Sudeakyildz)

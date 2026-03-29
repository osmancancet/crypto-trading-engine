# 📜 PROJE ANAYASASI: Algoritmik İşlem Botu (HFT-Lite)
**Geliştirme Ortamı:** Claude Opus / Antigravity / Claude Code
**Temel Hedef:** Çoklu borsa destekli, veri odaklı ve katı risk yönetimli otonom ticaret sistemi.

---

## 1. YAZILIM MİMARİSİ VE DOSYA YAPISI
AI, aşağıdaki modüler yapıyı kesinlikle takip etmelidir. Tek parça (monolith) dosya yasaktır.

- `/core`: Ana motor, event loop ve `ccxt.pro` borsa bağlantıları.
- `/strategies`: Strateji sınıfları (Linear Regression, EMA, Orderbook Imbalance).
- `/risk`: Pozisyon büyüklüğü, Stop-Loss/Take-Profit ve Drawdown koruma mantığı.
- `/database`: SQLite şemaları, JSON state yönetimi ve ticaret kayıtları.
- `/interface`: Intelligence Desk dashboard verisi (API/JSON export).
- `/utils`: Loglama (`loguru`), Telegram bildirimleri ve yardımcı fonksiyonlar.

---

## 2. KODLAMA STANDARTLARI (Profesyonel Geliştirici Kuralları)
- **Tip Güvenliği:** Python Type Hints zorunludur. (Örn: `def get_balance(coin: str) -> float:`).
- **Asenkron Yapı:** Tüm Girdi/Çıktı (I/O) işlemleri `asyncio` ve `ccxt.pro` (WebSocket) ile bloklamadan yapılmalıdır.
- **Hata Yönetimi:** Her API çağrısı `try-except` blokları ile sarmalanmalı ve `ccxt` hataları (NetworkError, InsufficientFunds vb.) özel olarak yakalanmalıdır.
- **Dokümantasyon:** Her fonksiyon; aldığı argümanları, döndürdüğü veri tipini ve olası istisnaları (exceptions) içeren Docstring’e sahip olmalıdır.

---

## 3. STRATEJİ VE KARAR MEKANİZMASI (Burak Arslan Protokolü)
- **Çoklu Borsa Onayı:** Bir sinyal, ancak Binance ve Coinbase arasındaki fiyat farkı (spread) %0.05'in altındaysa geçerlidir (Ani çökmeleri veya borsa kopmalarını önlemek için).
- **Orderbook Imbalance (OBI):** Emir gönderilmeden önce derinlik kontrol edilmelidir. Alıcı/Satıcı oranı 0.6'nın altındaysa işlem iptal edilir.
- **Zaman Dilimi Filtresi:** Üst zaman dilimi (HTF - 1 saat) trendi kontrol edilmelidir. 1 saatlik trend ayı piyasasında ise 15 dakikalık uzun (long) sinyaller reddedilmelidir.
- **Uygulama:** Kaymayı (slippage) önlemek için piyasa emri yerine, fiyatın %0.01 önüne yerleştirilmiş "Limit Emirler" tercih edilmelidir.

---

## 4. KATI RİSK YÖNETİMİ (Güvenlik Protokolleri)
- **%2 Kuralı:** Tek bir işlemde riske edilen tutar, toplam kasanın %2'sini asla geçemez.
- **Pozisyon Boyutu:** `Boyut = (Kasa * Risk%) / (Giriş_Fiyatı - Stop_Loss_Fiyatı)` formülü kullanılmalıdır.
- **Acil Durum Kapatma (Kill-Switch):** - Günlük %5 kayıp durumunda bot tüm işlemleri kapatır ve kendini durdurur.
    - Aynı anda maksimum 3 aktif pozisyon açılabilir.
- **Durum Koruma (Persistence):** Aktif pozisyonlar ve SL/TP seviyeleri anlık olarak `state.json` dosyasına kaydedilmelidir. Bot çökerse, yeniden başladığında bu dosyadan mevcut pozisyonlara tekrar bağlanmalıdır.

---

## 5. LOGLAMA VE ŞEFFAFLIK (Debug Kuralları)
- **Karar Defteri:** Botun verdiği her karar (neden girmediği dahil) şu formatta loglanmalıdır:
  `[ZAMAN] [SINYAL] [BORSA_VERISI] [KARAR: AL/SAT/RED] [NEDEN: ...]`
- **Paper Trade Önceliği:** `ENV_MODE` değişkeni olmalıdır. 
    - `MODE=PAPER`: `set_sandbox_mode(True)` aktif olmalı.
    - `MODE=LIVE`: Başlatırken manuel bir "LIVE_CONFIRM" onayı istenmeli.
- **Backtest Doğrulaması:** Her yeni strateji, canlıya entegre edilmeden önce geçmiş veri üzerinde test edilmeli ve rapor sunulmalıdır.

---

## 6. AI ETKİLEŞİM KURALLARI (Claude/Antigravity İçin)
- **Placeholder Yasaktır:** "# Mantık buraya gelecek" gibi ifadeler kullanma. Fonksiyonel ve tam kod yaz.
- **Güvenlik:** API Key’ler asla koda gömülmemeli, `.env` üzerinden okunmalıdır.
- **Refactoring:** Bir dosya 300 satırı geçerse, AI otomatik olarak modüllere bölmeyi teklif etmelidir.
- **Test Odaklılık:** Yazılan her modül için `pytest` uyumlu bir test scripti taslak olarak sunulmalıdır.

---

## 7. DASHBOARD VE GÖRSEL VERİ (Intelligence Desk Spec)
Bot, her 5 saniyede bir `status.json` çıktısı üretmelidir. Bu dosya şunları içermelidir:
- `pnl_tracker`: Anlık ve toplam kâr/zarar.
- `exchange_health`: Borsa bağlantı gecikmeleri (ping).
- `indicator_sync`: Görseldeki gibi Linear Regression Channel ve RSI değerlerinin anlık durumu.
- `trade_history`: Son 10 işlemin başarı/başarısızlık nedeni.
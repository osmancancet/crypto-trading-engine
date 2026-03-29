from __future__ import annotations

"""
utils/telegram.py

Telegram bot üzerinden bildirim gönderme modülü.
İşlem açılışı, kapanışı, kill-switch ve hata durumlarında
kullanıcıya anlık mesaj gönderir.
"""

import asyncio
import os
from typing import Optional
from urllib.parse import quote

from loguru import logger

try:
    from urllib.request import Request, urlopen
    from urllib.error import URLError
except ImportError:
    pass  # Test ortamında sorun olmasın

TELEGRAM_API_BASE = "https://api.telegram.org/bot"


class TelegramNotifier:
    """Telegram bildirim yöneticisi.

    .env dosyasından TELEGRAM_BOT_TOKEN ve TELEGRAM_CHAT_ID okur.
    Eksikse sessizce devre dışı kalır.

    Attributes:
        bot_token: Telegram bot token'ı.
        chat_id: Hedef sohbet/kanal kimliği.
        enabled: Gerekli bilgiler mevcutsa True.
    """

    def __init__(
        self,
        bot_token: Optional[str] = None,
        chat_id: Optional[str] = None,
    ) -> None:
        self.bot_token = bot_token or os.getenv("TELEGRAM_BOT_TOKEN", "")
        self.chat_id = chat_id or os.getenv("TELEGRAM_CHAT_ID", "")
        self.enabled = bool(self.bot_token and self.chat_id)

        if not self.enabled:
            logger.info("Telegram bildirimleri devre dışı (token/chat_id eksik)")

    async def send_message(self, text: str, parse_mode: str = "HTML") -> bool:
        """Telegram'a mesaj gönderir (async, bloklamaz).

        Args:
            text: Gönderilecek mesaj metni.
            parse_mode: Mesaj formatı ("HTML" veya "Markdown").

        Returns:
            True ise gönderim başarılı.
        """
        if not self.enabled:
            return False

        url = (
            f"{TELEGRAM_API_BASE}{self.bot_token}/sendMessage"
            f"?chat_id={self.chat_id}"
            f"&parse_mode={parse_mode}"
            f"&text={quote(text)}"
        )

        try:
            loop = asyncio.get_event_loop()
            await loop.run_in_executor(None, self._http_get, url)
            logger.debug(f"Telegram mesaj gönderildi: {text[:50]}...")
            return True
        except Exception as e:
            logger.warning(f"Telegram gönderim hatası: {e}")
            return False

    @staticmethod
    def _http_get(url: str) -> None:
        """Basit HTTP GET isteği (stdlib, ek bağımlılık yok).

        Args:
            url: İstek URL'si.
        """
        req = Request(url, method="GET")
        urlopen(req, timeout=10)

    # ── Hazır Bildirim Şablonları ────────────────────────────────

    async def notify_trade_open(
        self,
        symbol: str,
        side: str,
        amount: float,
        entry_price: float,
        stop_loss: float,
        take_profit: float,
    ) -> None:
        """Pozisyon açılış bildirimi.

        Args:
            symbol: İşlem çifti.
            side: Yön (BUY/SELL).
            amount: Miktar.
            entry_price: Giriş fiyatı.
            stop_loss: SL fiyatı.
            take_profit: TP fiyatı.
        """
        emoji = "🟢" if side == "buy" else "🔴"
        text = (
            f"{emoji} <b>POZİSYON AÇILDI</b>\n"
            f"Çift: {symbol}\n"
            f"Yön: {side.upper()}\n"
            f"Miktar: {amount:.6f}\n"
            f"Giriş: {entry_price:.2f}\n"
            f"SL: {stop_loss:.2f} | TP: {take_profit:.2f}"
        )
        await self.send_message(text)

    async def notify_trade_close(
        self,
        symbol: str,
        side: str,
        pnl: float,
        reason: str,
    ) -> None:
        """Pozisyon kapanış bildirimi.

        Args:
            symbol: İşlem çifti.
            side: Yön.
            pnl: Gerçekleşen kâr/zarar.
            reason: Kapanış nedeni.
        """
        emoji = "✅" if pnl >= 0 else "❌"
        text = (
            f"{emoji} <b>POZİSYON KAPATILDI</b>\n"
            f"Çift: {symbol}\n"
            f"Yön: {side.upper()}\n"
            f"PnL: {pnl:+.2f} USDT\n"
            f"Neden: {reason}"
        )
        await self.send_message(text)

    async def notify_kill_switch(self, daily_loss_pct: float) -> None:
        """Kill-switch aktivasyon bildirimi.

        Args:
            daily_loss_pct: Günlük kayıp yüzdesi.
        """
        text = (
            f"🚨 <b>KILL-SWITCH AKTİF!</b>\n"
            f"Günlük kayıp: {daily_loss_pct:.2%}\n"
            f"Tüm işlemler durduruldu."
        )
        await self.send_message(text)

    async def notify_error(self, error_msg: str) -> None:
        """Hata bildirimi.

        Args:
            error_msg: Hata açıklaması.
        """
        text = f"⚠️ <b>HATA</b>\n{error_msg}"
        await self.send_message(text)

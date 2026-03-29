from __future__ import annotations

"""
interface/dashboard.py

Intelligence Desk dashboard verisi.
Her 5 saniyede status.json dosyası üretir.

İçerik:
  - pnl_tracker: Anlık ve toplam kâr/zarar
  - exchange_health: Borsa bağlantı gecikmeleri
  - indicator_sync: Strateji gösterge değerleri
  - trade_history: Son 10 işlem
"""

import asyncio
import json
import os
import time
from typing import Any, Optional

from loguru import logger

STATUS_FILE: str = "status.json"
EXPORT_INTERVAL: float = 5.0  # saniye


class Dashboard:
    """Intelligence Desk dashboard yöneticisi.

    TradingEngine'den veri alarak status.json dosyasını günceller.

    Attributes:
        engine: Referans verilen ticaret motoru.
        path: status.json dosya yolu.
        _indicator_data: Strateji gösterge değerleri.
    """

    def __init__(self, path: str = STATUS_FILE) -> None:
        self.path = path
        self._indicator_data: dict[str, Any] = {}
        self._engine_status: dict = {}

    def update_from_engine(self, status: dict) -> None:
        """Engine'den gelen durum verisini alır.

        Args:
            status: TradingEngine.get_status() çıktısı.
        """
        self._engine_status = status

    def update_indicators(
        self,
        lin_reg: Optional[dict] = None,
        ema_fast: Optional[float] = None,
        ema_slow: Optional[float] = None,
        rsi: Optional[float] = None,
        obi: Optional[float] = None,
    ) -> None:
        """Strateji gösterge değerlerini günceller.

        Args:
            lin_reg: Linear Regression Channel değerleri.
            ema_fast: Hızlı EMA değeri.
            ema_slow: Yavaş EMA değeri.
            rsi: RSI değeri.
            obi: Orderbook Imbalance oranı.
        """
        if lin_reg is not None:
            self._indicator_data["linear_regression"] = lin_reg
        if ema_fast is not None:
            self._indicator_data["ema_fast"] = ema_fast
        if ema_slow is not None:
            self._indicator_data["ema_slow"] = ema_slow
        if rsi is not None:
            self._indicator_data["rsi"] = rsi
        if obi is not None:
            self._indicator_data["obi"] = obi

    def export(self) -> dict:
        """Tam status.json verisini oluşturur.

        Returns:
            Dashboard verisi dict olarak.
        """
        return {
            "pnl_tracker": self._engine_status.get("pnl_tracker", {}),
            "exchange_health": self._engine_status.get("exchange_health", {}),
            "indicator_sync": self._indicator_data,
            "trade_history": self._engine_status.get("trade_history", []),
            "timestamp": int(time.time() * 1000),
        }

    def write_to_file(self) -> None:
        """status.json dosyasını diske yazar (atomik).

        Atomik yazma: önce .tmp dosyaya yazar, sonra rename ile taşır.
        """
        data = self.export()
        tmp_path = self.path + ".tmp"
        try:
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
            os.replace(tmp_path, self.path)
        except IOError as e:
            logger.error(f"status.json yazma hatası: {e}")
            if os.path.exists(tmp_path):
                os.remove(tmp_path)

    async def export_loop(self, get_status_fn: Any) -> None:
        """Periyodik status.json export döngüsü.

        Args:
            get_status_fn: Engine'in get_status() metodu.
        """
        while True:
            try:
                status = get_status_fn()
                self.update_from_engine(status)
                self.write_to_file()
            except Exception as e:
                logger.error(f"Dashboard export hatası: {e}")
            await asyncio.sleep(EXPORT_INTERVAL)

from __future__ import annotations

"""
strategies/orderbook_imbalance.py

Orderbook Imbalance (OBI) stratejisi.
Emir defterindeki alıcı/satıcı dengesizliğine göre sinyal üretir.
rules.md: Alıcı/Satıcı oranı 0.6'nın altındaysa işlem iptal edilir.
"""

from typing import Optional

from loguru import logger

from strategies.base import BaseStrategy, Signal, StrategyResult

# ── Varsayılan Parametreler ──────────────────────────────────────
OBI_BUY_THRESHOLD: float = 1.5  # Alım baskısı eşiği
OBI_SELL_THRESHOLD: float = 0.6  # Satış baskısı eşiği (rules.md)
DEFAULT_DEPTH_LEVELS: int = 10


class OrderbookImbalanceStrategy(BaseStrategy):
    """Orderbook Imbalance strateji sınıfı.

    OBI > buy_threshold → güçlü alım baskısı → BUY
    OBI < sell_threshold → güçlü satış baskısı → SELL
    Aradaysa → HOLD

    Attributes:
        buy_threshold: BUY sinyali için minimum OBI oranı.
        sell_threshold: SELL sinyali için maksimum OBI oranı.
        depth_levels: Hesaplamada kullanılacak derinlik seviyesi.
    """

    def __init__(
        self,
        buy_threshold: float = OBI_BUY_THRESHOLD,
        sell_threshold: float = OBI_SELL_THRESHOLD,
        depth_levels: int = DEFAULT_DEPTH_LEVELS,
        timeframe: str = "15m",
    ) -> None:
        super().__init__(name="OBI", timeframe=timeframe)
        self.buy_threshold = buy_threshold
        self.sell_threshold = sell_threshold
        self.depth_levels = depth_levels

    def analyze(
        self, candles: list[dict], orderbook: Optional[dict] = None
    ) -> StrategyResult:
        """Emir defteri dengesizliğini analiz eder.

        Args:
            candles: OHLCV verileri (son fiyat için kullanılır).
            orderbook: Emir defteri verisi (zorunlu).
                {"bids": [[price, amount], ...], "asks": [[price, amount], ...]}

        Returns:
            StrategyResult — BUY/SELL/HOLD sinyali.
        """
        if orderbook is None:
            return StrategyResult(
                signal=Signal.HOLD,
                confidence=0.0,
                reason="Emir defteri verisi yok",
                strategy_name=self.name,
            )

        bids = orderbook.get("bids", [])[:self.depth_levels]
        asks = orderbook.get("asks", [])[:self.depth_levels]

        if not bids or not asks:
            return StrategyResult(
                signal=Signal.HOLD,
                confidence=0.0,
                reason="Emir defteri boş",
                strategy_name=self.name,
            )

        bid_volume = sum(b[1] for b in bids)
        ask_volume = sum(a[1] for a in asks)

        if ask_volume == 0:
            return StrategyResult(
                signal=Signal.HOLD,
                confidence=0.0,
                reason="Ask hacmi sıfır",
                strategy_name=self.name,
            )

        obi_ratio = bid_volume / ask_volume

        current_price = candles[-1]["close"] if candles else 0.0

        # Ağırlıklı ortalama fiyatlar
        bid_vwap = self._volume_weighted_price(bids)
        ask_vwap = self._volume_weighted_price(asks)

        if obi_ratio >= self.buy_threshold:
            confidence = min((obi_ratio - self.buy_threshold) / self.buy_threshold, 1.0)
            return StrategyResult(
                signal=Signal.BUY,
                confidence=confidence,
                reason=(
                    f"OBI Alım Baskısı: OBI={obi_ratio:.2f} >= {self.buy_threshold} | "
                    f"Bid hacim={bid_volume:.2f}, Ask hacim={ask_volume:.2f}"
                ),
                entry_price=current_price,
                strategy_name=self.name,
            )

        if obi_ratio <= self.sell_threshold:
            confidence = min((self.sell_threshold - obi_ratio) / self.sell_threshold, 1.0)
            return StrategyResult(
                signal=Signal.SELL,
                confidence=confidence,
                reason=(
                    f"OBI Satış Baskısı: OBI={obi_ratio:.2f} <= {self.sell_threshold} | "
                    f"Bid hacim={bid_volume:.2f}, Ask hacim={ask_volume:.2f}"
                ),
                entry_price=current_price,
                strategy_name=self.name,
            )

        # Nötr bölge — OBI yönüne göre düşük confidence sinyal
        # OBI > 1.0 → alım baskısı, OBI < 1.0 → satış baskısı
        distance = abs(obi_ratio - 1.0)
        confidence = min(distance * 0.3, 0.2)

        if obi_ratio > 1.0:
            return StrategyResult(
                signal=Signal.BUY,
                confidence=confidence,
                reason=(
                    f"OBI hafif alım: {obi_ratio:.2f} > 1.0 | "
                    f"Bid={bid_volume:.2f}, Ask={ask_volume:.2f}"
                ),
                entry_price=current_price,
                strategy_name=self.name,
            )

        return StrategyResult(
            signal=Signal.SELL,
            confidence=confidence,
            reason=(
                f"OBI hafif satış: {obi_ratio:.2f} < 1.0 | "
                f"Bid={bid_volume:.2f}, Ask={ask_volume:.2f}"
            ),
            entry_price=current_price,
            strategy_name=self.name,
        )

    @staticmethod
    def _volume_weighted_price(levels: list[list[float]]) -> float:
        """Hacim ağırlıklı ortalama fiyat (VWAP) hesaplar.

        Args:
            levels: [[price, amount], ...] formatında seviyeler.

        Returns:
            VWAP değeri.
        """
        total_volume = sum(lv[1] for lv in levels)
        if total_volume == 0:
            return 0.0
        return sum(lv[0] * lv[1] for lv in levels) / total_volume

from __future__ import annotations

"""
strategies/vwap.py

VWAP (Volume Weighted Average Price) stratejisi.
Fiyat VWAP'ın altına düşerse BUY, üstüne çıkarsa SELL sinyali üretir.
Hacim filtresi ile güçlendirilir.
"""

from typing import Optional

from strategies.base import BaseStrategy, Signal, StrategyResult

DEFAULT_DEVIATION_PCT: float = 0.5  # VWAP'tan %0.5 sapma eşiği


class VWAPStrategy(BaseStrategy):
    """VWAP strateji sınıfı.

    Fiyat < VWAP * (1 - deviation) → BUY
    Fiyat > VWAP * (1 + deviation) → SELL

    Attributes:
        deviation_pct: VWAP'tan sapma eşiği (yüzde).
    """

    def __init__(
        self,
        deviation_pct: float = DEFAULT_DEVIATION_PCT,
        timeframe: str = "15m",
    ) -> None:
        super().__init__(name="VWAP", timeframe=timeframe)
        self.deviation_pct = deviation_pct / 100.0

    def analyze(
        self, candles: list[dict], orderbook: Optional[dict] = None
    ) -> StrategyResult:
        if not self._validate_candles(candles, 10):
            return StrategyResult(
                signal=Signal.HOLD,
                confidence=0.0,
                reason=f"Yetersiz veri: {len(candles)}/10 mum",
                strategy_name=self.name,
            )

        vwap = self._calculate_vwap(candles)
        if vwap == 0:
            return StrategyResult(
                signal=Signal.HOLD,
                confidence=0.0,
                reason="VWAP hesaplanamadı (hacim sıfır)",
                strategy_name=self.name,
            )

        current_price = candles[-1]["close"]
        deviation = (current_price - vwap) / vwap

        lower_bound = vwap * (1 - self.deviation_pct)
        upper_bound = vwap * (1 + self.deviation_pct)

        if current_price <= lower_bound:
            confidence = min(abs(deviation) / (self.deviation_pct * 2), 1.0)
            return StrategyResult(
                signal=Signal.BUY,
                confidence=confidence,
                reason=(
                    f"VWAP altında: Fiyat={current_price:.2f} < "
                    f"VWAP={vwap:.2f} (sapma={deviation:.4f})"
                ),
                entry_price=current_price,
                strategy_name=self.name,
            )

        if current_price >= upper_bound:
            confidence = min(abs(deviation) / (self.deviation_pct * 2), 1.0)
            return StrategyResult(
                signal=Signal.SELL,
                confidence=confidence,
                reason=(
                    f"VWAP üstünde: Fiyat={current_price:.2f} > "
                    f"VWAP={vwap:.2f} (sapma={deviation:.4f})"
                ),
                entry_price=current_price,
                strategy_name=self.name,
            )

        # VWAP yakınında — sapma yönüne göre düşük confidence sinyal
        confidence = min(abs(deviation) / (self.deviation_pct + 1e-9) * 0.3, 0.25)

        if current_price < vwap:
            return StrategyResult(
                signal=Signal.BUY,
                confidence=confidence,
                reason=f"VWAP altında: Fiyat={current_price:.2f} < VWAP={vwap:.2f}",
                entry_price=current_price,
                strategy_name=self.name,
            )

        return StrategyResult(
            signal=Signal.SELL,
            confidence=confidence,
            reason=f"VWAP üstünde: Fiyat={current_price:.2f} > VWAP={vwap:.2f}",
            entry_price=current_price,
            strategy_name=self.name,
        )

    @staticmethod
    def _calculate_vwap(candles: list[dict]) -> float:
        total_pv = 0.0
        total_volume = 0.0
        for c in candles:
            typical_price = (c["high"] + c["low"] + c["close"]) / 3
            volume = c.get("volume", 0)
            total_pv += typical_price * volume
            total_volume += volume
        if total_volume == 0:
            return 0.0
        return total_pv / total_volume

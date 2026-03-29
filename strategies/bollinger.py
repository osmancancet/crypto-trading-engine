from __future__ import annotations

"""
strategies/bollinger.py

Bollinger Bands stratejisi.
Fiyat alt banda değdiğinde BUY, üst banda değdiğinde SELL sinyali üretir.
"""

import math
from typing import Optional

from strategies.base import BaseStrategy, Signal, StrategyResult

DEFAULT_PERIOD: int = 20
DEFAULT_STD_DEV: float = 2.0


class BollingerStrategy(BaseStrategy):
    """Bollinger Bands strateji sınıfı.

    Fiyat < Alt Band → BUY (mean reversion)
    Fiyat > Üst Band → SELL (mean reversion)

    Attributes:
        period: SMA periyodu.
        std_dev: Standart sapma çarpanı.
    """

    def __init__(
        self,
        period: int = DEFAULT_PERIOD,
        std_dev: float = DEFAULT_STD_DEV,
        timeframe: str = "15m",
    ) -> None:
        super().__init__(name="BOLL", timeframe=timeframe)
        self.period = period
        self.std_dev = std_dev

    def analyze(
        self, candles: list[dict], orderbook: Optional[dict] = None
    ) -> StrategyResult:
        if not self._validate_candles(candles, self.period):
            return StrategyResult(
                signal=Signal.HOLD,
                confidence=0.0,
                reason=f"Yetersiz veri: {len(candles)}/{self.period} mum",
                strategy_name=self.name,
            )

        closes = [c["close"] for c in candles[-self.period:]]
        current_price = closes[-1]

        sma = sum(closes) / len(closes)
        variance = sum((c - sma) ** 2 for c in closes) / len(closes)
        std = math.sqrt(variance)

        upper = sma + self.std_dev * std
        lower = sma - self.std_dev * std

        # %B göstergesi: (fiyat - alt) / (üst - alt)
        band_width = upper - lower
        pct_b = (current_price - lower) / band_width if band_width > 0 else 0.5

        if current_price <= lower:
            confidence = min((lower - current_price) / (std + 1e-9), 1.0)
            return StrategyResult(
                signal=Signal.BUY,
                confidence=confidence,
                reason=(
                    f"Bollinger alt band: Fiyat={current_price:.2f} <= "
                    f"Alt={lower:.2f} (SMA={sma:.2f}, %B={pct_b:.2f})"
                ),
                entry_price=current_price,
                strategy_name=self.name,
            )

        if current_price >= upper:
            confidence = min((current_price - upper) / (std + 1e-9), 1.0)
            return StrategyResult(
                signal=Signal.SELL,
                confidence=confidence,
                reason=(
                    f"Bollinger üst band: Fiyat={current_price:.2f} >= "
                    f"Üst={upper:.2f} (SMA={sma:.2f}, %B={pct_b:.2f})"
                ),
                entry_price=current_price,
                strategy_name=self.name,
            )

        # Band içi — %B pozisyonuna göre düşük confidence sinyal
        # %B < 0.5 → alt banda yakın → BUY, %B > 0.5 → üst banda yakın → SELL
        distance = abs(pct_b - 0.5)
        confidence = min(distance * 0.5, 0.25)

        if pct_b < 0.5:
            return StrategyResult(
                signal=Signal.BUY,
                confidence=confidence,
                reason=(
                    f"Bollinger alt eğilim: %B={pct_b:.2f} < 0.5, "
                    f"Fiyat={current_price:.2f}"
                ),
                entry_price=current_price,
                strategy_name=self.name,
            )

        return StrategyResult(
            signal=Signal.SELL,
            confidence=confidence,
            reason=(
                f"Bollinger üst eğilim: %B={pct_b:.2f} > 0.5, "
                f"Fiyat={current_price:.2f}"
            ),
            entry_price=current_price,
            strategy_name=self.name,
        )

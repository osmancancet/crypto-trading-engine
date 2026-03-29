from __future__ import annotations

"""
strategies/ema_cross.py

EMA (Exponential Moving Average) Crossover stratejisi.
Kısa EMA uzun EMA'yı yukarı keserse BUY, aşağı keserse SELL sinyali üretir.
HTF (1 saatlik) trend filtresi ile desteklenir.
"""

from typing import Optional

from loguru import logger

from strategies.base import BaseStrategy, Signal, StrategyResult

# ── Varsayılan Parametreler ──────────────────────────────────────
DEFAULT_FAST_PERIOD: int = 9
DEFAULT_SLOW_PERIOD: int = 21


class EMACrossStrategy(BaseStrategy):
    """EMA Crossover strateji sınıfı.

    Attributes:
        fast_period: Hızlı EMA periyodu.
        slow_period: Yavaş EMA periyodu.
    """

    def __init__(
        self,
        fast_period: int = DEFAULT_FAST_PERIOD,
        slow_period: int = DEFAULT_SLOW_PERIOD,
        timeframe: str = "15m",
    ) -> None:
        super().__init__(name="EMA_CROSS", timeframe=timeframe)
        self.fast_period = fast_period
        self.slow_period = slow_period

    def analyze(
        self, candles: list[dict], orderbook: Optional[dict] = None
    ) -> StrategyResult:
        """EMA crossover analizi yapar.

        Args:
            candles: OHLCV mum verileri (en az slow_period + 2 mum gerekli).
            orderbook: Kullanılmaz (uyumluluk için).

        Returns:
            StrategyResult — BUY/SELL/HOLD sinyali.
        """
        min_required = self.slow_period + 2
        if not self._validate_candles(candles, min_required):
            return StrategyResult(
                signal=Signal.HOLD,
                confidence=0.0,
                reason=f"Yetersiz veri: {len(candles)}/{min_required} mum",
                strategy_name=self.name,
            )

        closes = [c["close"] for c in candles]

        fast_ema = self._calculate_ema(closes, self.fast_period)
        slow_ema = self._calculate_ema(closes, self.slow_period)

        if len(fast_ema) < 2 or len(slow_ema) < 2:
            return StrategyResult(
                signal=Signal.HOLD,
                confidence=0.0,
                reason="EMA hesaplaması için yetersiz veri",
                strategy_name=self.name,
            )

        # Mevcut ve önceki EMA değerleri
        fast_now = fast_ema[-1]
        fast_prev = fast_ema[-2]
        slow_now = slow_ema[-1]
        slow_prev = slow_ema[-2]

        current_price = closes[-1]

        # Crossover tespiti
        if fast_prev <= slow_prev and fast_now > slow_now:
            # Altın çapraz — BUY sinyali
            confidence = min((fast_now - slow_now) / slow_now * 100, 1.0)
            return StrategyResult(
                signal=Signal.BUY,
                confidence=confidence,
                reason=(
                    f"EMA Altın Çapraz: Hızlı({self.fast_period})={fast_now:.2f} > "
                    f"Yavaş({self.slow_period})={slow_now:.2f}"
                ),
                entry_price=current_price,
                strategy_name=self.name,
            )

        if fast_prev >= slow_prev and fast_now < slow_now:
            # Ölüm çaprazı — SELL sinyali
            confidence = min((slow_now - fast_now) / slow_now * 100, 1.0)
            return StrategyResult(
                signal=Signal.SELL,
                confidence=confidence,
                reason=(
                    f"EMA Ölüm Çaprazı: Hızlı({self.fast_period})={fast_now:.2f} < "
                    f"Yavaş({self.slow_period})={slow_now:.2f}"
                ),
                entry_price=current_price,
                strategy_name=self.name,
            )

        # Çapraz yok — trend yönüne göre düşük confidence sinyal
        ema_diff = (fast_now - slow_now) / slow_now * 100
        confidence = min(abs(ema_diff) * 0.3, 0.3)

        if fast_now > slow_now:
            return StrategyResult(
                signal=Signal.BUY,
                confidence=confidence,
                reason=f"EMA trend yukarı: Hızlı={fast_now:.2f} > Yavaş={slow_now:.2f}",
                entry_price=current_price,
                strategy_name=self.name,
            )

        return StrategyResult(
            signal=Signal.SELL,
            confidence=confidence,
            reason=f"EMA trend aşağı: Hızlı={fast_now:.2f} < Yavaş={slow_now:.2f}",
            entry_price=current_price,
            strategy_name=self.name,
        )

    @staticmethod
    def _calculate_ema(data: list[float], period: int) -> list[float]:
        """EMA (Exponential Moving Average) hesaplar.

        Args:
            data: Fiyat verileri.
            period: EMA periyodu.

        Returns:
            EMA değerleri listesi.
        """
        if len(data) < period:
            return []

        multiplier = 2 / (period + 1)
        # İlk EMA = SMA
        sma = sum(data[:period]) / period
        ema_values = [sma]

        for price in data[period:]:
            ema = (price - ema_values[-1]) * multiplier + ema_values[-1]
            ema_values.append(ema)

        return ema_values

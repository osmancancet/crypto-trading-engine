from __future__ import annotations

"""
strategies/macd.py

MACD (Moving Average Convergence Divergence) stratejisi.
MACD çizgisi sinyal çizgisini kestiğinde sinyal üretir.
"""

from typing import Optional

from strategies.base import BaseStrategy, Signal, StrategyResult

DEFAULT_FAST: int = 12
DEFAULT_SLOW: int = 26
DEFAULT_SIGNAL: int = 9


class MACDStrategy(BaseStrategy):
    """MACD strateji sınıfı.

    MACD > Signal ve önceki MACD <= Signal → BUY (yükseliş crossover)
    MACD < Signal ve önceki MACD >= Signal → SELL (düşüş crossover)

    Attributes:
        fast_period: Hızlı EMA periyodu.
        slow_period: Yavaş EMA periyodu.
        signal_period: Sinyal çizgisi EMA periyodu.
    """

    def __init__(
        self,
        fast_period: int = DEFAULT_FAST,
        slow_period: int = DEFAULT_SLOW,
        signal_period: int = DEFAULT_SIGNAL,
        timeframe: str = "15m",
    ) -> None:
        super().__init__(name="MACD", timeframe=timeframe)
        self.fast_period = fast_period
        self.slow_period = slow_period
        self.signal_period = signal_period

    def analyze(
        self, candles: list[dict], orderbook: Optional[dict] = None
    ) -> StrategyResult:
        min_required = self.slow_period + self.signal_period + 2
        if not self._validate_candles(candles, min_required):
            return StrategyResult(
                signal=Signal.HOLD,
                confidence=0.0,
                reason=f"Yetersiz veri: {len(candles)}/{min_required} mum",
                strategy_name=self.name,
            )

        closes = [c["close"] for c in candles]
        current_price = closes[-1]

        fast_ema = self._ema(closes, self.fast_period)
        slow_ema = self._ema(closes, self.slow_period)

        # MACD line = fast EMA - slow EMA (hizala: slow EMA daha kısa)
        offset = len(fast_ema) - len(slow_ema)
        macd_line = [
            fast_ema[offset + i] - slow_ema[i]
            for i in range(len(slow_ema))
        ]

        if len(macd_line) < self.signal_period + 1:
            return StrategyResult(
                signal=Signal.HOLD,
                confidence=0.0,
                reason="MACD hesaplaması için yetersiz veri",
                strategy_name=self.name,
            )

        signal_line = self._ema(macd_line, self.signal_period)

        if len(signal_line) < 2:
            return StrategyResult(
                signal=Signal.HOLD,
                confidence=0.0,
                reason="Sinyal çizgisi hesaplanamadı",
                strategy_name=self.name,
            )

        # Son iki MACD-Signal farkı (histogram)
        macd_offset = len(macd_line) - len(signal_line)
        macd_now = macd_line[macd_offset + len(signal_line) - 1]
        macd_prev = macd_line[macd_offset + len(signal_line) - 2]
        sig_now = signal_line[-1]
        sig_prev = signal_line[-2]

        histogram = macd_now - sig_now

        if macd_prev <= sig_prev and macd_now > sig_now:
            confidence = min(abs(histogram) / (abs(current_price) * 0.001 + 1e-9), 1.0)
            return StrategyResult(
                signal=Signal.BUY,
                confidence=confidence,
                reason=(
                    f"MACD yükseliş crossover: MACD={macd_now:.2f} > "
                    f"Signal={sig_now:.2f}, Histogram={histogram:.2f}"
                ),
                entry_price=current_price,
                strategy_name=self.name,
            )

        if macd_prev >= sig_prev and macd_now < sig_now:
            confidence = min(abs(histogram) / (abs(current_price) * 0.001 + 1e-9), 1.0)
            return StrategyResult(
                signal=Signal.SELL,
                confidence=confidence,
                reason=(
                    f"MACD düşüş crossover: MACD={macd_now:.2f} < "
                    f"Signal={sig_now:.2f}, Histogram={histogram:.2f}"
                ),
                entry_price=current_price,
                strategy_name=self.name,
            )

        # Çapraz yok — MACD pozisyonuna göre düşük confidence sinyal
        confidence = min(abs(histogram) / (abs(current_price) * 0.001 + 1e-9), 0.3)

        if macd_now > sig_now:
            return StrategyResult(
                signal=Signal.BUY,
                confidence=confidence,
                reason=f"MACD yukarıda: MACD={macd_now:.2f} > Signal={sig_now:.2f}",
                entry_price=current_price,
                strategy_name=self.name,
            )

        return StrategyResult(
            signal=Signal.SELL,
            confidence=confidence,
            reason=f"MACD aşağıda: MACD={macd_now:.2f} < Signal={sig_now:.2f}",
            entry_price=current_price,
            strategy_name=self.name,
        )

    @staticmethod
    def _ema(data: list[float], period: int) -> list[float]:
        if len(data) < period:
            return []
        multiplier = 2 / (period + 1)
        sma = sum(data[:period]) / period
        result = [sma]
        for val in data[period:]:
            result.append((val - result[-1]) * multiplier + result[-1])
        return result

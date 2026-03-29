from __future__ import annotations

"""
strategies/rsi.py

RSI (Relative Strength Index) stratejisi.
Aşırı alım/satım bölgelerinde sinyal üretir.
"""

from typing import Optional

from strategies.base import BaseStrategy, Signal, StrategyResult

DEFAULT_PERIOD: int = 14
OVERBOUGHT: float = 70.0
OVERSOLD: float = 30.0


class RSIStrategy(BaseStrategy):
    """RSI strateji sınıfı.

    RSI < oversold → BUY (aşırı satım)
    RSI > overbought → SELL (aşırı alım)

    Attributes:
        period: RSI hesaplama periyodu.
        overbought: Aşırı alım eşiği.
        oversold: Aşırı satım eşiği.
    """

    def __init__(
        self,
        period: int = DEFAULT_PERIOD,
        overbought: float = OVERBOUGHT,
        oversold: float = OVERSOLD,
        timeframe: str = "15m",
    ) -> None:
        super().__init__(name="RSI", timeframe=timeframe)
        self.period = period
        self.overbought = overbought
        self.oversold = oversold

    def analyze(
        self, candles: list[dict], orderbook: Optional[dict] = None
    ) -> StrategyResult:
        min_required = self.period + 2
        if not self._validate_candles(candles, min_required):
            return StrategyResult(
                signal=Signal.HOLD,
                confidence=0.0,
                reason=f"Yetersiz veri: {len(candles)}/{min_required} mum",
                strategy_name=self.name,
            )

        closes = [c["close"] for c in candles]
        rsi = self._calculate_rsi(closes, self.period)
        if rsi is None:
            return StrategyResult(
                signal=Signal.HOLD,
                confidence=0.0,
                reason="RSI hesaplanamadı",
                strategy_name=self.name,
            )

        current_price = closes[-1]

        if rsi <= self.oversold:
            confidence = min((self.oversold - rsi) / self.oversold, 1.0)
            return StrategyResult(
                signal=Signal.BUY,
                confidence=confidence,
                reason=f"RSI aşırı satım: {rsi:.1f} <= {self.oversold}",
                entry_price=current_price,
                strategy_name=self.name,
            )

        if rsi >= self.overbought:
            confidence = min((rsi - self.overbought) / (100 - self.overbought), 1.0)
            return StrategyResult(
                signal=Signal.SELL,
                confidence=confidence,
                reason=f"RSI aşırı alım: {rsi:.1f} >= {self.overbought}",
                entry_price=current_price,
                strategy_name=self.name,
            )

        # Nötr bölge — RSI yönüne göre düşük confidence sinyal
        midpoint = 50.0
        distance = abs(rsi - midpoint) / midpoint
        confidence = min(distance * 0.4, 0.25)

        if rsi < midpoint:
            return StrategyResult(
                signal=Signal.BUY,
                confidence=confidence,
                reason=f"RSI alım eğilimi: {rsi:.1f} < 50",
                entry_price=current_price,
                strategy_name=self.name,
            )

        return StrategyResult(
            signal=Signal.SELL,
            confidence=confidence,
            reason=f"RSI satım eğilimi: {rsi:.1f} > 50",
            entry_price=current_price,
            strategy_name=self.name,
        )

    @staticmethod
    def _calculate_rsi(closes: list[float], period: int) -> Optional[float]:
        if len(closes) < period + 1:
            return None

        changes = [closes[i] - closes[i - 1] for i in range(1, len(closes))]

        gains = [max(c, 0) for c in changes[:period]]
        losses = [abs(min(c, 0)) for c in changes[:period]]

        avg_gain = sum(gains) / period
        avg_loss = sum(losses) / period

        for c in changes[period:]:
            avg_gain = (avg_gain * (period - 1) + max(c, 0)) / period
            avg_loss = (avg_loss * (period - 1) + abs(min(c, 0))) / period

        if avg_loss == 0:
            return 100.0

        rs = avg_gain / avg_loss
        return 100 - (100 / (1 + rs))

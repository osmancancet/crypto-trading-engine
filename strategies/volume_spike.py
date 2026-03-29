from __future__ import annotations

"""
strategies/volume_spike.py

Volume Spike stratejisi.
Ani hacim artışı + fiyat yönüne göre sinyal üretir.
Ortalama hacmin X katı aşılırsa ve fiyat yönü belirliyse işlem sinyali verir.
"""

from typing import Optional

from strategies.base import BaseStrategy, Signal, StrategyResult

DEFAULT_LOOKBACK: int = 20
DEFAULT_SPIKE_MULTIPLIER: float = 2.0


class VolumeSpikeStrategy(BaseStrategy):
    """Volume Spike strateji sınıfı.

    Son mum hacmi > ortalama hacim * spike_multiplier
    VE son mum yeşilse → BUY
    VE son mum kırmızıysa → SELL

    Attributes:
        lookback: Ortalama hacim hesaplama periyodu.
        spike_multiplier: Hacim spike çarpanı.
    """

    def __init__(
        self,
        lookback: int = DEFAULT_LOOKBACK,
        spike_multiplier: float = DEFAULT_SPIKE_MULTIPLIER,
        timeframe: str = "15m",
    ) -> None:
        super().__init__(name="VOL_SPIKE", timeframe=timeframe)
        self.lookback = lookback
        self.spike_multiplier = spike_multiplier

    def analyze(
        self, candles: list[dict], orderbook: Optional[dict] = None
    ) -> StrategyResult:
        min_required = self.lookback + 1
        if not self._validate_candles(candles, min_required):
            return StrategyResult(
                signal=Signal.HOLD,
                confidence=0.0,
                reason=f"Yetersiz veri: {len(candles)}/{min_required} mum",
                strategy_name=self.name,
            )

        # Son mumun hacmi ve önceki ortalama
        volumes = [c.get("volume", 0) for c in candles[-(self.lookback + 1):-1]]
        avg_volume = sum(volumes) / len(volumes) if volumes else 0

        if avg_volume == 0:
            return StrategyResult(
                signal=Signal.HOLD,
                confidence=0.0,
                reason="Ortalama hacim sıfır",
                strategy_name=self.name,
            )

        current_candle = candles[-1]
        current_volume = current_candle.get("volume", 0)
        volume_ratio = current_volume / avg_volume

        if volume_ratio < self.spike_multiplier:
            # Spike yok — mum yönüne göre çok düşük confidence sinyal
            is_bullish = current_candle["close"] > current_candle["open"]
            confidence = min(volume_ratio / self.spike_multiplier * 0.05, 0.05)
            return StrategyResult(
                signal=Signal.BUY if is_bullish else Signal.SELL,
                confidence=confidence,
                reason=(
                    f"Hacim düşük ({volume_ratio:.1f}x): "
                    f"{'yeşil' if is_bullish else 'kırmızı'} mum"
                ),
                entry_price=current_candle["close"],
                strategy_name=self.name,
            )

        # Spike var — fiyat yönünü belirle
        is_bullish = current_candle["close"] > current_candle["open"]
        confidence = min((volume_ratio - self.spike_multiplier) / self.spike_multiplier, 1.0)

        if is_bullish:
            return StrategyResult(
                signal=Signal.BUY,
                confidence=confidence,
                reason=(
                    f"Hacim spike BUY: {volume_ratio:.1f}x ortalama, "
                    f"yeşil mum (O={current_candle['open']:.2f} → "
                    f"C={current_candle['close']:.2f})"
                ),
                entry_price=current_candle["close"],
                strategy_name=self.name,
            )

        return StrategyResult(
            signal=Signal.SELL,
            confidence=confidence,
            reason=(
                f"Hacim spike SELL: {volume_ratio:.1f}x ortalama, "
                f"kırmızı mum (O={current_candle['open']:.2f} → "
                f"C={current_candle['close']:.2f})"
            ),
            entry_price=current_candle["close"],
            strategy_name=self.name,
        )

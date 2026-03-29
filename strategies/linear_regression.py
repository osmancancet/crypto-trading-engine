from __future__ import annotations

"""
strategies/linear_regression.py

Linear Regression Channel stratejisi.
Fiyatın regresyon kanalının dışına çıkması durumunda
ortalamaya dönüş (mean reversion) sinyalleri üretir.
"""

import math
from typing import Optional

from loguru import logger

from strategies.base import BaseStrategy, Signal, StrategyResult

# ── Varsayılan Parametreler ──────────────────────────────────────
DEFAULT_PERIOD: int = 100
DEFAULT_STD_MULTIPLIER: float = 2.0


class LinearRegressionStrategy(BaseStrategy):
    """Linear Regression Channel strateji sınıfı.

    Fiyat kanalın altına düşerse BUY (oversold),
    kanalın üstüne çıkarsa SELL (overbought) sinyali verir.

    Attributes:
        period: Regresyon hesaplama periyodu.
        std_multiplier: Standart sapma çarpanı (kanal genişliği).
    """

    def __init__(
        self,
        period: int = DEFAULT_PERIOD,
        std_multiplier: float = DEFAULT_STD_MULTIPLIER,
        timeframe: str = "15m",
    ) -> None:
        super().__init__(name="LIN_REG", timeframe=timeframe)
        self.period = period
        self.std_multiplier = std_multiplier

    def analyze(
        self, candles: list[dict], orderbook: Optional[dict] = None
    ) -> StrategyResult:
        """Linear Regression Channel analizi yapar.

        Args:
            candles: OHLCV mum verileri (en az period mum gerekli).
            orderbook: Kullanılmaz.

        Returns:
            StrategyResult — BUY/SELL/HOLD sinyali.
        """
        if not self._validate_candles(candles, self.period):
            return StrategyResult(
                signal=Signal.HOLD,
                confidence=0.0,
                reason=f"Yetersiz veri: {len(candles)}/{self.period} mum",
                strategy_name=self.name,
            )

        closes = [c["close"] for c in candles[-self.period :]]
        current_price = closes[-1]

        # Regresyon çizgisi ve kanal hesapla
        slope, intercept = self._linear_regression(closes)
        std_dev = self._standard_deviation(closes, slope, intercept)

        reg_value = slope * (len(closes) - 1) + intercept
        upper_band = reg_value + (std_dev * self.std_multiplier)
        lower_band = reg_value - (std_dev * self.std_multiplier)

        # Fiyatın kanal içindeki pozisyonu (0=alt, 1=üst)
        channel_width = upper_band - lower_band
        if channel_width > 0:
            position_in_channel = (current_price - lower_band) / channel_width
        else:
            position_in_channel = 0.5

        if current_price <= lower_band:
            # Fiyat alt bandın altında — aşırı satım → BUY
            distance = (lower_band - current_price) / lower_band
            confidence = min(distance * 50, 1.0)
            return StrategyResult(
                signal=Signal.BUY,
                confidence=confidence,
                reason=(
                    f"LinReg alt band kırılımı: Fiyat={current_price:.2f} < "
                    f"Alt={lower_band:.2f} (Reg={reg_value:.2f})"
                ),
                entry_price=current_price,
                strategy_name=self.name,
            )

        if current_price >= upper_band:
            # Fiyat üst bandın üstünde — aşırı alım → SELL
            distance = (current_price - upper_band) / upper_band
            confidence = min(distance * 50, 1.0)
            return StrategyResult(
                signal=Signal.SELL,
                confidence=confidence,
                reason=(
                    f"LinReg üst band kırılımı: Fiyat={current_price:.2f} > "
                    f"Üst={upper_band:.2f} (Reg={reg_value:.2f})"
                ),
                entry_price=current_price,
                strategy_name=self.name,
            )

        # Kanal içi — pozisyona göre düşük confidence sinyal
        # Orta noktanın altında → BUY, üstünde → SELL
        distance = abs(position_in_channel - 0.5)
        confidence = min(distance * 0.5, 0.25)

        if position_in_channel < 0.5:
            return StrategyResult(
                signal=Signal.BUY,
                confidence=confidence,
                reason=(
                    f"LinReg alt eğilim: Fiyat={current_price:.2f}, "
                    f"Pozisyon={position_in_channel:.2%}"
                ),
                entry_price=current_price,
                strategy_name=self.name,
            )

        return StrategyResult(
            signal=Signal.SELL,
            confidence=confidence,
            reason=(
                f"LinReg üst eğilim: Fiyat={current_price:.2f}, "
                f"Pozisyon={position_in_channel:.2%}"
            ),
            entry_price=current_price,
            strategy_name=self.name,
        )

    def get_channel_values(
        self, candles: list[dict]
    ) -> Optional[dict[str, float]]:
        """Mevcut kanal değerlerini döndürür (dashboard için).

        Args:
            candles: OHLCV mum verileri.

        Returns:
            {"regression", "upper", "lower", "slope"} veya None.
        """
        if len(candles) < self.period:
            return None

        closes = [c["close"] for c in candles[-self.period :]]
        slope, intercept = self._linear_regression(closes)
        std_dev = self._standard_deviation(closes, slope, intercept)
        reg_value = slope * (len(closes) - 1) + intercept

        return {
            "regression": reg_value,
            "upper": reg_value + (std_dev * self.std_multiplier),
            "lower": reg_value - (std_dev * self.std_multiplier),
            "slope": slope,
        }

    @staticmethod
    def _linear_regression(data: list[float]) -> tuple[float, float]:
        """En küçük kareler yöntemiyle doğrusal regresyon hesaplar.

        Args:
            data: Y değerleri (fiyatlar). X değerleri 0, 1, 2, ... olarak alınır.

        Returns:
            (slope, intercept) tuple.
        """
        n = len(data)
        if n == 0:
            return 0.0, 0.0

        sum_x = n * (n - 1) / 2
        sum_y = sum(data)
        sum_xy = sum(i * y for i, y in enumerate(data))
        sum_x2 = n * (n - 1) * (2 * n - 1) / 6

        denominator = n * sum_x2 - sum_x * sum_x
        if denominator == 0:
            return 0.0, sum_y / n if n > 0 else 0.0

        slope = (n * sum_xy - sum_x * sum_y) / denominator
        intercept = (sum_y - slope * sum_x) / n

        return slope, intercept

    @staticmethod
    def _standard_deviation(
        data: list[float], slope: float, intercept: float
    ) -> float:
        """Regresyon çizgisinden standart sapmayı hesaplar.

        Args:
            data: Fiyat verileri.
            slope: Regresyon eğimi.
            intercept: Regresyon kesişimi.

        Returns:
            Standart sapma değeri.
        """
        n = len(data)
        if n < 2:
            return 0.0

        residuals = [
            (y - (slope * i + intercept)) ** 2 for i, y in enumerate(data)
        ]
        return math.sqrt(sum(residuals) / (n - 1))

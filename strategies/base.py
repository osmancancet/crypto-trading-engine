from __future__ import annotations

"""
strategies/base.py

Tüm strateji sınıflarının türediği soyut temel sınıf.
Her strateji analyze() metodu ile sinyal üretir.
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass
from enum import Enum
from typing import Optional


class Signal(str, Enum):
    """Strateji sinyal türleri."""

    BUY = "BUY"
    SELL = "SELL"
    HOLD = "HOLD"


@dataclass
class StrategyResult:
    """Bir stratejinin analiz sonucu.

    Attributes:
        signal: Üretilen sinyal (BUY/SELL/HOLD).
        confidence: Sinyal güven skoru (0.0 - 1.0).
        reason: Sinyalin nedeni (log için).
        entry_price: Önerilen giriş fiyatı.
        stop_loss: Önerilen SL fiyatı.
        take_profit: Önerilen TP fiyatı.
        strategy_name: Sinyali üreten strateji adı.
    """

    signal: Signal
    confidence: float
    reason: str
    entry_price: Optional[float] = None
    stop_loss: Optional[float] = None
    take_profit: Optional[float] = None
    strategy_name: str = ""


class BaseStrategy(ABC):
    """Tüm stratejilerin uygulaması gereken soyut temel sınıf.

    Alt sınıflar analyze() metodunu implemente etmelidir.

    Attributes:
        name: Strateji adı.
        timeframe: Çalıştığı zaman dilimi (örn. "15m", "1h").
    """

    def __init__(self, name: str, timeframe: str = "15m") -> None:
        self.name = name
        self.timeframe = timeframe

    @abstractmethod
    def analyze(self, candles: list[dict], orderbook: Optional[dict] = None) -> StrategyResult:
        """Mum verileri ve emir defterini analiz ederek sinyal üretir.

        Args:
            candles: OHLCV mum verileri listesi.
                Her mum: {"timestamp", "open", "high", "low", "close", "volume"}
            orderbook: Opsiyonel emir defteri verisi.

        Returns:
            StrategyResult — sinyal, güven skoru ve açıklama.
        """
        ...

    def _validate_candles(self, candles: list[dict], min_length: int) -> bool:
        """Mum verisi yeterliliğini kontrol eder.

        Args:
            candles: Mum verileri.
            min_length: Gereken minimum mum sayısı.

        Returns:
            True ise veri yeterli.
        """
        return len(candles) >= min_length

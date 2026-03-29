from __future__ import annotations

"""
risk/types.py

Risk yönetimi modülü için paylaşılan veri yapıları.
Pozisyon, SL/TP seviyeleri ve günlük PnL takibi.
"""

from dataclasses import dataclass, field
from enum import Enum
from typing import Optional

from core.types import ExchangeId, Side


class PositionStatus(str, Enum):
    """Pozisyon durumu."""

    OPEN = "open"
    CLOSED = "closed"
    STOPPED = "stopped"  # SL ile kapatıldı
    TARGET = "target"  # TP ile kapatıldı


@dataclass
class StopLevels:
    """Bir pozisyonun Stop-Loss ve Take-Profit seviyeleri.

    Attributes:
        stop_loss: Zarar durdurma fiyatı.
        take_profit: Kâr alma fiyatı.
    """

    stop_loss: float
    take_profit: float


@dataclass
class Position:
    """Aktif veya kapatılmış bir işlem pozisyonu.

    Attributes:
        position_id: Benzersiz pozisyon kimliği.
        exchange: Pozisyonun açıldığı borsa.
        symbol: İşlem çifti.
        side: Yön (BUY/SELL).
        entry_price: Giriş fiyatı.
        amount: Pozisyon miktarı.
        stop_loss: Zarar durdurma fiyatı.
        take_profit: Kâr alma fiyatı.
        status: Pozisyon durumu.
        order_id: Borsanın emir kimliği.
        pnl: Gerçekleşen kâr/zarar (kapatıldığında).
        exit_price: Çıkış fiyatı (kapatıldığında).
        opened_at: Açılış zamanı (ISO 8601).
        closed_at: Kapanış zamanı (ISO 8601).
    """

    position_id: str
    exchange: ExchangeId
    symbol: str
    side: Side
    entry_price: float
    amount: float
    stop_loss: float
    take_profit: float
    status: PositionStatus = PositionStatus.OPEN
    order_id: str = ""
    pnl: float = 0.0
    commission: float = 0.0  # Toplam komisyon (giriş + çıkış)
    exit_price: Optional[float] = None
    opened_at: str = ""
    closed_at: str = ""
    leverage: int = 1


@dataclass
class DailyPnL:
    """Günlük kâr/zarar takibi.

    Attributes:
        date: Tarih (YYYY-MM-DD).
        realized_pnl: Gerçekleşen toplam kâr/zarar.
        starting_balance: Günün başlangıç bakiyesi.
        trade_count: Gün içinde yapılan işlem sayısı.
    """

    date: str
    realized_pnl: float = 0.0
    total_commission: float = 0.0
    starting_balance: float = 0.0
    trade_count: int = 0

    @property
    def daily_loss_pct(self) -> float:
        """Günlük kayıp yüzdesi (negatif = zarar).

        Returns:
            Kayıp oranı. Başlangıç bakiyesi 0 ise 0.0 döner.
        """
        if self.starting_balance <= 0:
            return 0.0
        return self.realized_pnl / self.starting_balance

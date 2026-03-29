from __future__ import annotations

"""
core/types.py

Proje genelinde paylaşılan veri yapıları.
Ticker, OrderResult ve ExchangeHealth gibi yapılar tüm modüller tarafından kullanılır.
"""

from dataclasses import dataclass
from enum import Enum


class ExchangeId(str, Enum):
    """Desteklenen borsa tanımlayıcıları."""

    BINANCE = "binance"
    COINBASE = "coinbase"


class Side(str, Enum):
    """Emir yönü."""

    BUY = "buy"
    SELL = "sell"


@dataclass(frozen=True)
class Ticker:
    """Bir borsadan alınan anlık fiyat verisi (immutable snapshot).

    Attributes:
        exchange: Verinin geldiği borsa.
        symbol: İşlem çifti (örn. "BTC/USDT").
        bid: En iyi alış fiyatı.
        ask: En iyi satış fiyatı.
        last: Son işlem fiyatı.
        timestamp: Borsa zaman damgası (ms).
    """

    exchange: ExchangeId
    symbol: str
    bid: float
    ask: float
    last: float
    timestamp: int


@dataclass(frozen=True)
class OrderResult:
    """Borsadan dönen emir onay bilgisi (immutable).

    Attributes:
        exchange: Emrin gönderildiği borsa.
        order_id: Borsanın atadığı emir kimliği.
        symbol: İşlem çifti.
        side: Emir yönü (BUY/SELL).
        price: Emirde belirtilen fiyat.
        amount: Emir miktarı.
        status: Emir durumu (open, closed, canceled, vb.).
    """

    exchange: ExchangeId
    order_id: str
    symbol: str
    side: Side
    price: float
    amount: float
    status: str


@dataclass
class ExchangeHealth:
    """Borsa bağlantı sağlık durumu (mutable — sürekli güncellenir).

    Attributes:
        exchange: Borsa tanımlayıcısı.
        ping_ms: Son ölçülen gecikme (milisaniye).
        connected: Bağlantı aktif mi.
        last_heartbeat: Son başarılı iletişim zamanı (ms epoch).
    """

    exchange: ExchangeId
    ping_ms: float
    connected: bool
    last_heartbeat: int

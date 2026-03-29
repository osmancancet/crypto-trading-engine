from __future__ import annotations

"""
risk/trade_memory.py

İşlem hafızası — bot kendi hatalarından öğrenir.

Her coin için son işlemleri takip eder ve gelecek işlemleri buna göre ayarlar:
  - Ardışık kayıp → cooldown uzatılır
  - Düşük win rate → pozisyon boyutu küçültülür
  - SL sürekli tetikleniyorsa → SL mesafesi genişletilir
  - Negatif toplam PnL → kaldıraç düşürülür
  - Kazanan patternler → normal devam

Her coin için bağımsız istatistik tutulur.
Veriler session boyunca bellekte kalır (restart → sıfırlanır).
"""

import time
from dataclasses import dataclass, field
from loguru import logger


@dataclass
class SymbolStats:
    """Tek coin için session istatistikleri."""
    symbol: str
    wins: int = 0
    losses: int = 0
    total_pnl: float = 0.0
    total_commission: float = 0.0
    consecutive_losses: int = 0
    sl_hits: int = 0  # SL ile kapanan trade sayısı
    tp_hits: int = 0  # TP ile kapanan trade sayısı
    last_trade_time: float = 0.0
    last_side: str = ""  # son trade yönü
    recent_pnls: list[float] = field(default_factory=list)  # son 10 trade PnL

    @property
    def trade_count(self) -> int:
        return self.wins + self.losses

    @property
    def win_rate(self) -> float:
        if self.trade_count == 0:
            return 0.5  # veri yok → nötr
        return self.wins / self.trade_count

    @property
    def sl_ratio(self) -> float:
        """SL tetiklenme oranı."""
        total = self.sl_hits + self.tp_hits
        if total == 0:
            return 0.0
        return self.sl_hits / total

    @property
    def avg_pnl(self) -> float:
        if self.trade_count == 0:
            return 0.0
        return self.total_pnl / self.trade_count


class TradeMemory:
    """Bot'un işlem hafızası — coin başına performans takibi.

    Kullanım:
        memory = TradeMemory()
        memory.record_trade("BTC/USDT", pnl=5.2, commission=0.3, was_sl=False)
        advice = memory.get_advice("BTC/USDT")
        # advice.size_multiplier, advice.leverage_cap, advice.extra_cooldown, etc.
    """

    def __init__(self) -> None:
        self._stats: dict[str, SymbolStats] = {}
        self._global_consecutive_losses: int = 0
        self._global_wins: int = 0
        self._global_losses: int = 0

    def _get_stats(self, symbol: str) -> SymbolStats:
        if symbol not in self._stats:
            self._stats[symbol] = SymbolStats(symbol=symbol)
        return self._stats[symbol]

    def record_trade(
        self,
        symbol: str,
        pnl: float,
        commission: float,
        was_sl: bool,
        was_tp: bool,
        side: str,
    ) -> None:
        """Kapanan trade'i hafızaya kaydet."""
        stats = self._get_stats(symbol)

        net_pnl = pnl  # pnl zaten net (komisyon düşülmüş)
        stats.total_pnl += net_pnl
        stats.total_commission += commission
        stats.last_trade_time = time.time()
        stats.last_side = side

        # Son 10 PnL
        stats.recent_pnls.append(net_pnl)
        if len(stats.recent_pnls) > 10:
            stats.recent_pnls.pop(0)

        if net_pnl >= 0:
            stats.wins += 1
            stats.consecutive_losses = 0
            self._global_wins += 1
            self._global_consecutive_losses = 0
        else:
            stats.losses += 1
            stats.consecutive_losses += 1
            self._global_losses += 1
            self._global_consecutive_losses += 1

        if was_sl:
            stats.sl_hits += 1
        if was_tp:
            stats.tp_hits += 1

        # Öğrenme logları
        if stats.consecutive_losses >= 3:
            logger.warning(
                f"🧠 HAFIZA: {symbol} ardışık {stats.consecutive_losses} kayıp! "
                f"Toplam PnL: {stats.total_pnl:+.2f}"
            )
        if self._global_consecutive_losses >= 4:
            logger.warning(
                f"🧠 HAFIZA: Genel ardışık {self._global_consecutive_losses} kayıp! "
                f"Tüm stratejiler gözden geçirilmeli"
            )
        if stats.trade_count >= 3 and stats.win_rate < 0.3:
            logger.warning(
                f"🧠 HAFIZA: {symbol} win rate çok düşük: "
                f"{stats.win_rate:.0%} ({stats.wins}W/{stats.losses}L)"
            )

    def get_advice(self, symbol: str) -> TradeAdvice:
        """Coin için işlem tavsiyesi döndürür."""
        stats = self._get_stats(symbol)
        advice = TradeAdvice()

        # ── 1) Ardışık kayıp → cooldown uzat ──
        if stats.consecutive_losses >= 4:
            advice.should_skip = True
            advice.skip_reason = f"{stats.consecutive_losses} ardışık kayıp — bu coin atlanmalı"
            return advice

        if stats.consecutive_losses >= 3:
            advice.extra_cooldown = 600  # +10 dakika
            advice.size_multiplier = 0.3  # %30 boyut
            advice.leverage_cap = 5
        elif stats.consecutive_losses >= 2:
            advice.extra_cooldown = 300  # +5 dakika
            advice.size_multiplier = 0.5  # %50 boyut
            advice.leverage_cap = 8

        # ── 2) Düşük win rate → pozisyon küçült ──
        if stats.trade_count >= 3:
            if stats.win_rate < 0.3:
                advice.size_multiplier = min(advice.size_multiplier, 0.3)
                advice.leverage_cap = min(advice.leverage_cap, 5)
            elif stats.win_rate < 0.5:
                advice.size_multiplier = min(advice.size_multiplier, 0.6)
                advice.leverage_cap = min(advice.leverage_cap, 10)

        # ── 3) Negatif toplam PnL → kaldıraç düşür ──
        if stats.total_pnl < -5.0:
            advice.leverage_cap = min(advice.leverage_cap, 5)
            advice.size_multiplier = min(advice.size_multiplier, 0.5)
        elif stats.total_pnl < -2.0:
            advice.leverage_cap = min(advice.leverage_cap, 8)

        # ── 4) SL sürekli tetikleniyorsa → SL mesafesi genişlet ──
        if stats.trade_count >= 3 and stats.sl_ratio > 0.7:
            advice.sl_multiplier = 1.3  # SL'i %30 genişlet
            advice.note = "SL çok sık tetikleniyor — mesafe genişletildi"

        # ── 5) Son 5 trade hep aynı yönde kayıp → ters yön bonus ──
        if len(stats.recent_pnls) >= 3:
            last_3 = stats.recent_pnls[-3:]
            if all(p < 0 for p in last_3) and stats.last_side:
                advice.avoid_side = stats.last_side
                advice.note = f"Son 3 trade {stats.last_side} yönünde kayıp — ters yön tercih et"

        # ── 6) Genel ardışık kayıp → tüm coinlerde küçült ──
        if self._global_consecutive_losses >= 3:
            advice.size_multiplier = min(advice.size_multiplier, 0.5)
            advice.leverage_cap = min(advice.leverage_cap, 8)
            advice.extra_cooldown = max(advice.extra_cooldown, 120)

        return advice

    def get_summary(self) -> dict:
        """Dashboard için özet istatistikler."""
        symbols = {}
        for sym, stats in self._stats.items():
            if stats.trade_count == 0:
                continue
            symbols[sym] = {
                "trades": stats.trade_count,
                "wins": stats.wins,
                "losses": stats.losses,
                "win_rate": round(stats.win_rate * 100, 1),
                "total_pnl": round(stats.total_pnl, 2),
                "consecutive_losses": stats.consecutive_losses,
                "sl_ratio": round(stats.sl_ratio * 100, 1),
            }

        return {
            "symbols": symbols,
            "global_consecutive_losses": self._global_consecutive_losses,
            "total_wins": self._global_wins,
            "total_losses": self._global_losses,
        }


@dataclass
class TradeAdvice:
    """Hafızaya dayalı trade tavsiyesi."""
    should_skip: bool = False
    skip_reason: str = ""
    size_multiplier: float = 1.0  # pozisyon boyutu çarpanı (0.3-1.0)
    leverage_cap: int = 20  # maks kaldıraç limiti
    extra_cooldown: int = 0  # ek cooldown süresi (saniye)
    sl_multiplier: float = 1.0  # SL mesafesi çarpanı (1.0 = normal, 1.3 = %30 geniş)
    avoid_side: str = ""  # bu yönden kaçın
    note: str = ""

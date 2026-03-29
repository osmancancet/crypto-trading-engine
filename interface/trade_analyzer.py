from __future__ import annotations

"""
interface/trade_analyzer.py

İşlem analiz motoru — Win Rate, Loss Insights, performans istatistikleri.
Kapatılmış işlemleri analiz ederek pattern tespiti ve kayıp nedeni
sınıflandırması yapar.
"""

from collections import Counter
from typing import Optional

from risk.types import Position, PositionStatus


class TradeAnalyzer:
    """İşlem performans analiz sınıfı.

    Attributes:
        positions: Tüm pozisyonlar (açık + kapalı).
    """

    def __init__(self, positions: Optional[list[Position]] = None) -> None:
        self.positions = positions or []

    def update(self, positions: list[Position]) -> None:
        """Pozisyon listesini günceller.

        Args:
            positions: Güncel pozisyon listesi.
        """
        self.positions = positions

    # ── Temel İstatistikler ──────────────────────────────────────

    def get_closed_positions(self) -> list[Position]:
        """Kapatılmış pozisyonları döndürür."""
        return [
            p for p in self.positions
            if p.status != PositionStatus.OPEN
        ]

    def get_stats(self) -> dict:
        """Genel işlem istatistikleri.

        Returns:
            total_trades, wins, losses, win_rate, total_pnl,
            avg_win, avg_loss, profit_factor, best_trade, worst_trade
        """
        closed = self.get_closed_positions()
        if not closed:
            return {
                "total_trades": 0,
                "wins": 0,
                "losses": 0,
                "win_rate": 0.0,
                "total_pnl": 0.0,
                "avg_win": 0.0,
                "avg_loss": 0.0,
                "profit_factor": 0.0,
                "best_trade": 0.0,
                "worst_trade": 0.0,
            }

        wins = [p for p in closed if p.pnl > 0]
        losses = [p for p in closed if p.pnl <= 0]

        total_win = sum(p.pnl for p in wins)
        total_loss = abs(sum(p.pnl for p in losses))

        return {
            "total_trades": len(closed),
            "wins": len(wins),
            "losses": len(losses),
            "win_rate": len(wins) / len(closed) * 100 if closed else 0.0,
            "total_pnl": sum(p.pnl for p in closed),
            "avg_win": total_win / len(wins) if wins else 0.0,
            "avg_loss": -total_loss / len(losses) if losses else 0.0,
            "profit_factor": round(total_win / total_loss, 2) if total_loss > 0 else 999.99,
            "best_trade": max(p.pnl for p in closed) if closed else 0.0,
            "worst_trade": min(p.pnl for p in closed) if closed else 0.0,
        }

    # ── Kayıp Analizi ────────────────────────────────────────────

    def get_loss_insights(self) -> dict:
        """Kayıp pattern analizi.

        Kayıp işlemlerini sınıflandırır:
        - SL tetiklenen (stop_loss hit)
        - Ardışık kayıplar (losing streak)
        - En çok kaybedilen sembol
        - Ortalama kayıp süresi

        Returns:
            Loss insights verisi.
        """
        closed = self.get_closed_positions()
        losses = [p for p in closed if p.pnl < 0]

        if not losses:
            return {
                "total_losses": 0,
                "loss_reasons": {},
                "losing_streak": 0,
                "worst_symbol": None,
                "avg_loss": 0.0,
                "patterns": ["Henüz kayıp yok."],
            }

        # Kayıp nedenleri
        reason_counts: Counter = Counter()
        for p in losses:
            if p.status == PositionStatus.STOPPED:
                reason_counts["Stop-Loss tetiklendi"] += 1
            elif p.status == PositionStatus.CLOSED:
                reason_counts["Manuel kapatma"] += 1
            else:
                reason_counts["Diğer"] += 1

        # Ardışık kayıp serisi
        max_streak = 0
        current_streak = 0
        for p in closed:
            if p.pnl < 0:
                current_streak += 1
                max_streak = max(max_streak, current_streak)
            else:
                current_streak = 0

        # En çok kaybedilen sembol
        symbol_losses: Counter = Counter()
        for p in losses:
            symbol_losses[p.symbol] += abs(p.pnl)
        worst_symbol = symbol_losses.most_common(1)[0] if symbol_losses else None

        # Pattern tespiti
        patterns = self._detect_patterns(closed, losses, max_streak)

        return {
            "total_losses": len(losses),
            "loss_reasons": dict(reason_counts),
            "losing_streak": max_streak,
            "worst_symbol": {
                "symbol": worst_symbol[0],
                "total_loss": round(worst_symbol[1], 2),
            } if worst_symbol else None,
            "avg_loss": round(sum(p.pnl for p in losses) / len(losses), 2),
            "patterns": patterns,
        }

    def _detect_patterns(
        self,
        closed: list[Position],
        losses: list[Position],
        max_streak: int,
    ) -> list[str]:
        """Kayıp patternlerini tespit eder.

        Args:
            closed: Tüm kapatılmış pozisyonlar.
            losses: Sadece kayıplı pozisyonlar.
            max_streak: Maks ardışık kayıp.

        Returns:
            Tespit edilen pattern açıklamaları.
        """
        patterns = []

        if not losses:
            return ["Henüz kayıp pattern'i yok."]

        # Ardışık kayıp uyarısı
        if max_streak >= 3:
            patterns.append(
                f"Ardışık {max_streak} kayıp tespit edildi — "
                f"strateji parametrelerini gözden geçirin."
            )

        # SL oranı yüksekse
        sl_count = sum(1 for p in losses if p.status == PositionStatus.STOPPED)
        if losses and sl_count / len(losses) > 0.7:
            patterns.append(
                f"Kayıpların %{sl_count / len(losses) * 100:.0f}'i SL ile kapatıldı — "
                f"SL mesafesi çok dar olabilir."
            )

        # Win rate düşükse
        stats = self.get_stats()
        if stats["total_trades"] >= 5 and stats["win_rate"] < 40:
            patterns.append(
                f"Win rate düşük: %{stats['win_rate']:.1f} — "
                f"sinyal kalitesini artırmayı düşünün."
            )

        # Profit factor düşükse
        if stats["profit_factor"] < 1.0 and stats["total_trades"] >= 5:
            patterns.append(
                f"Profit factor {stats['profit_factor']:.2f} < 1.0 — "
                f"sistem net zararda."
            )

        if not patterns:
            patterns.append("Belirgin kayıp pattern'i yok.")

        return patterns

    # ── Son İşlemler ─────────────────────────────────────────────

    def get_recent_trades(self, count: int = 10) -> list[dict]:
        """Son N kapatılmış işlemi detaylı döndürür.

        Args:
            count: Döndürülecek işlem sayısı.

        Returns:
            İşlem detayları listesi.
        """
        closed = self.get_closed_positions()
        recent = closed[-count:]

        return [
            {
                "id": p.position_id,
                "exchange": p.exchange.value,
                "symbol": p.symbol,
                "side": p.side.value,
                "entry_price": p.entry_price,
                "exit_price": p.exit_price,
                "amount": p.amount,
                "pnl": round(p.pnl, 2),
                "commission": round(getattr(p, "commission", 0.0), 2),
                "status": p.status.value,
                "opened_at": p.opened_at,
                "closed_at": p.closed_at,
            }
            for p in recent
        ]

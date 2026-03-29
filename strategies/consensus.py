from __future__ import annotations

"""
strategies/consensus.py

Çoklu strateji puanlama (consensus) motoru.
Her strateji bir puan verir, toplam puan eşiği geçerse işlem açılır.

Puanlama:
  - Her strateji BUY/SELL sinyali verirse: +weight * confidence puan
  - HOLD → 0 puan
  - BUY puanları toplanır, SELL puanları toplanır
  - Yön: Hangi taraf eşiği geçerse o yönde sinyal üretilir
  - Eşik geçilmezse HOLD
"""

from dataclasses import dataclass, field
from typing import Optional

from loguru import logger

from strategies.base import BaseStrategy, Signal, StrategyResult


# ── Varsayılan Eşikler ────────────────────────────────────────────
DEFAULT_BUY_THRESHOLD: float = 3.0   # BUY için minimum toplam puan
DEFAULT_SELL_THRESHOLD: float = 3.0  # SELL için minimum toplam puan


@dataclass
class StrategyVote:
    """Tek bir stratejinin oyu.

    Attributes:
        name: Strateji adı.
        signal: Üretilen sinyal.
        confidence: Güven skoru (0-1).
        weight: Strateji ağırlığı.
        score: Hesaplanan puan (weight * confidence).
        reason: Sinyal nedeni.
    """

    name: str
    signal: Signal
    confidence: float
    weight: float
    score: float
    reason: str


@dataclass
class ConsensusResult:
    """Consensus sonucu.

    Attributes:
        signal: Nihai sinyal.
        total_buy_score: Toplam BUY puanı.
        total_sell_score: Toplam SELL puanı.
        buy_threshold: BUY eşiği.
        sell_threshold: SELL eşiği.
        votes: Tüm strateji oyları.
        strategy_result: Engine'e gönderilecek StrategyResult.
    """

    signal: Signal
    total_buy_score: float
    total_sell_score: float
    buy_threshold: float
    sell_threshold: float
    votes: list[StrategyVote] = field(default_factory=list)
    strategy_result: Optional[StrategyResult] = None


class ConsensusEngine:
    """Çoklu strateji puanlama motoru.

    Her strateji bir ağırlıkla kayıt edilir. Analiz sırasında tüm
    stratejiler çalıştırılır, puanları toplanır ve eşik kontrolü yapılır.

    Attributes:
        strategies: (strateji, ağırlık) listesi.
        buy_threshold: BUY için minimum toplam puan.
        sell_threshold: SELL için minimum toplam puan.
    """

    def __init__(
        self,
        buy_threshold: float = DEFAULT_BUY_THRESHOLD,
        sell_threshold: float = DEFAULT_SELL_THRESHOLD,
    ) -> None:
        self.strategies: list[tuple[BaseStrategy, float]] = []
        self.buy_threshold = buy_threshold
        self.sell_threshold = sell_threshold
        self._last_consensus: Optional[ConsensusResult] = None

    def add_strategy(self, strategy: BaseStrategy, weight: float = 1.0) -> None:
        """Strateji ekler.

        Args:
            strategy: Strateji instance.
            weight: Strateji ağırlığı (varsayılan 1.0).
        """
        self.strategies.append((strategy, weight))

    def evaluate(
        self, candles: list[dict], orderbook: Optional[dict] = None
    ) -> ConsensusResult:
        """Tüm stratejileri çalıştırır ve consensus hesaplar.

        Args:
            candles: OHLCV mum verileri.
            orderbook: Emir defteri verisi.

        Returns:
            ConsensusResult — nihai sinyal ve tüm oylar.
        """
        votes: list[StrategyVote] = []
        buy_score = 0.0
        sell_score = 0.0

        # Her stratejiyi çalıştır
        for strategy, weight in self.strategies:
            result = strategy.analyze(candles, orderbook)

            if result.signal == Signal.BUY:
                score = weight * result.confidence
                buy_score += score
            elif result.signal == Signal.SELL:
                score = weight * result.confidence
                sell_score += score
            else:
                score = 0.0

            votes.append(StrategyVote(
                name=strategy.name,
                signal=result.signal,
                confidence=round(result.confidence, 3),
                weight=weight,
                score=round(score, 3),
                reason=result.reason,
            ))

        # Consensus kararı
        final_signal = Signal.HOLD
        winning_result = None

        if buy_score >= self.buy_threshold and buy_score > sell_score:
            final_signal = Signal.BUY
            # En yüksek puanlı BUY stratejisinin entry bilgisini kullan
            winning_result = self._pick_best_result(
                candles, orderbook, Signal.BUY
            )

        elif sell_score >= self.sell_threshold and sell_score > buy_score:
            final_signal = Signal.SELL
            winning_result = self._pick_best_result(
                candles, orderbook, Signal.SELL
            )

        # Consensus StrategyResult oluştur
        if winning_result and final_signal != Signal.HOLD:
            strategy_result = StrategyResult(
                signal=final_signal,
                confidence=max(buy_score, sell_score) / self._max_possible_score(),
                reason=self._format_consensus_reason(votes, final_signal, buy_score, sell_score),
                entry_price=winning_result.entry_price,
                stop_loss=winning_result.stop_loss,
                take_profit=winning_result.take_profit,
                strategy_name="CONSENSUS",
            )
        else:
            strategy_result = StrategyResult(
                signal=Signal.HOLD,
                confidence=0.0,
                reason=self._format_consensus_reason(votes, Signal.HOLD, buy_score, sell_score),
                strategy_name="CONSENSUS",
            )

        consensus = ConsensusResult(
            signal=final_signal,
            total_buy_score=round(buy_score, 3),
            total_sell_score=round(sell_score, 3),
            buy_threshold=self.buy_threshold,
            sell_threshold=self.sell_threshold,
            votes=votes,
            strategy_result=strategy_result,
        )

        self._last_consensus = consensus

        logger.debug(
            f"Consensus: BUY={buy_score:.2f}/{self.buy_threshold} "
            f"SELL={sell_score:.2f}/{self.sell_threshold} → {final_signal.value}"
        )

        return consensus

    def get_last_consensus(self) -> Optional[ConsensusResult]:
        """Son consensus sonucunu döndürür (dashboard için)."""
        return self._last_consensus

    def get_scoreboard(self) -> dict:
        """Dashboard için puan tablosu verisi döndürür."""
        if self._last_consensus is None:
            return {
                "signal": "HOLD",
                "buy_score": 0.0,
                "sell_score": 0.0,
                "buy_threshold": self.buy_threshold,
                "sell_threshold": self.sell_threshold,
                "votes": [],
            }

        c = self._last_consensus
        return {
            "signal": c.signal.value,
            "buy_score": c.total_buy_score,
            "sell_score": c.total_sell_score,
            "buy_threshold": c.buy_threshold,
            "sell_threshold": c.sell_threshold,
            "votes": [
                {
                    "name": v.name,
                    "signal": v.signal.value,
                    "confidence": v.confidence,
                    "weight": v.weight,
                    "score": v.score,
                    "reason": v.reason,
                }
                for v in c.votes
            ],
        }

    def _pick_best_result(
        self,
        candles: list[dict],
        orderbook: Optional[dict],
        target_signal: Signal,
    ) -> Optional[StrategyResult]:
        """Hedef sinyale sahip en yüksek puanlı stratejinin sonucunu döndürür."""
        best_score = -1.0
        best_result = None

        for strategy, weight in self.strategies:
            result = strategy.analyze(candles, orderbook)
            if result.signal == target_signal:
                score = weight * result.confidence
                if score > best_score:
                    best_score = score
                    best_result = result

        return best_result

    def _max_possible_score(self) -> float:
        """Maksimum olası toplam puanı hesaplar."""
        total = sum(w for _, w in self.strategies)
        return total if total > 0 else 1.0

    @staticmethod
    def _format_consensus_reason(
        votes: list[StrategyVote],
        signal: Signal,
        buy_score: float,
        sell_score: float,
    ) -> str:
        """Consensus kararı için okunabilir neden oluşturur."""
        active_votes = [v for v in votes if v.signal != Signal.HOLD]
        vote_summary = ", ".join(
            f"{v.name}:{v.signal.value}({v.score:.1f})"
            for v in active_votes
        )
        if not vote_summary:
            vote_summary = "sinyal yok"

        return (
            f"Consensus [{vote_summary}] "
            f"BUY={buy_score:.1f} SELL={sell_score:.1f} → {signal.value}"
        )

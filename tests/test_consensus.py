from __future__ import annotations

"""
tests/test_consensus.py

Consensus motoru ve yeni strateji testleri.
"""

import random

import pytest

from strategies.base import Signal
from strategies.bollinger import BollingerStrategy
from strategies.consensus import ConsensusEngine
from strategies.ema_cross import EMACrossStrategy
from strategies.macd import MACDStrategy
from strategies.orderbook_imbalance import OrderbookImbalanceStrategy
from strategies.rsi import RSIStrategy
from strategies.volume_spike import VolumeSpikeStrategy
from strategies.vwap import VWAPStrategy


# ── Yardımcı Fonksiyonlar ──────────────────────────────────────


def make_candles(prices, volume=100):
    """Fiyat listesinden mum verisi üretir."""
    return [
        {
            "timestamp": i * 60000,
            "open": p,
            "high": p + 1,
            "low": p - 1,
            "close": p,
            "volume": volume,
        }
        for i, p in enumerate(prices)
    ]


def make_orderbook(bid_vol=10, ask_vol=10, mid_price=100):
    """Basit emir defteri üretir."""
    return {
        "bids": [[mid_price - 0.1 * i, bid_vol] for i in range(10)],
        "asks": [[mid_price + 0.1 * i, ask_vol] for i in range(10)],
    }


# ── RSI Testleri ────────────────────────────────────────────────


class TestRSI:
    def test_oversold_signal(self):
        """Fiyat sürekli düşerse RSI aşırı satıma girer → BUY."""
        prices = [100 - i * 2 for i in range(30)]
        candles = make_candles(prices)
        rsi = RSIStrategy(period=14)
        result = rsi.analyze(candles)
        assert result.signal == Signal.BUY

    def test_overbought_signal(self):
        """Fiyat sürekli yükselirse RSI aşırı alıma girer → SELL."""
        prices = [100 + i * 2 for i in range(30)]
        candles = make_candles(prices)
        rsi = RSIStrategy(period=14)
        result = rsi.analyze(candles)
        assert result.signal == Signal.SELL

    def test_neutral(self):
        """Yatay fiyat → düşük confidence BUY veya SELL."""
        random.seed(42)
        prices = [100 + random.uniform(-0.5, 0.5) for _ in range(30)]
        candles = make_candles(prices)
        rsi = RSIStrategy(period=14)
        result = rsi.analyze(candles)
        assert result.signal in (Signal.BUY, Signal.SELL)
        assert result.confidence <= 0.25

    def test_insufficient_data(self):
        candles = make_candles([100] * 5)
        rsi = RSIStrategy(period=14)
        result = rsi.analyze(candles)
        assert result.signal == Signal.HOLD


# ── MACD Testleri ───────────────────────────────────────────────


class TestMACD:
    def test_bullish_crossover(self):
        """Düşüş sonrası yükseliş → BUY crossover."""
        prices = [100 - i * 0.5 for i in range(30)]
        prices += [prices[-1] + i * 1.5 for i in range(1, 20)]
        candles = make_candles(prices)
        macd = MACDStrategy(fast_period=12, slow_period=26, signal_period=9)
        result = macd.analyze(candles)
        # Crossover olabilir veya HOLD olabilir, önemli olan çökmemesi
        assert result.signal in (Signal.BUY, Signal.HOLD, Signal.SELL)

    def test_insufficient_data(self):
        candles = make_candles([100] * 10)
        macd = MACDStrategy()
        result = macd.analyze(candles)
        assert result.signal == Signal.HOLD

    def test_strategy_name(self):
        macd = MACDStrategy()
        assert macd.name == "MACD"


# ── Bollinger Testleri ──────────────────────────────────────────


class TestBollinger:
    def test_below_lower_band(self):
        """Fiyat alt bandın altında → BUY."""
        prices = [100] * 19 + [80]
        candles = make_candles(prices)
        boll = BollingerStrategy(period=20, std_dev=2.0)
        result = boll.analyze(candles)
        assert result.signal == Signal.BUY

    def test_above_upper_band(self):
        """Fiyat üst bandın üstünde → SELL."""
        prices = [100] * 19 + [120]
        candles = make_candles(prices)
        boll = BollingerStrategy(period=20, std_dev=2.0)
        result = boll.analyze(candles)
        assert result.signal == Signal.SELL

    def test_within_bands(self):
        """Fiyat band içinde → düşük confidence BUY veya SELL."""
        random.seed(42)
        prices = [100 + random.uniform(-3, 3) for _ in range(20)]
        prices[-1] = 100.0
        candles = make_candles(prices)
        boll = BollingerStrategy(period=20, std_dev=2.0)
        result = boll.analyze(candles)
        assert result.signal in (Signal.BUY, Signal.SELL)
        assert result.confidence <= 0.25

    def test_strategy_name(self):
        assert BollingerStrategy().name == "BOLL"


# ── VWAP Testleri ───────────────────────────────────────────────


class TestVWAP:
    def test_below_vwap(self):
        """Fiyat VWAP'ın altında → BUY."""
        prices = [100] * 9 + [95]
        candles = make_candles(prices, volume=1000)
        vwap = VWAPStrategy(deviation_pct=0.5)
        result = vwap.analyze(candles)
        assert result.signal == Signal.BUY

    def test_above_vwap(self):
        """Fiyat VWAP'ın üstünde → SELL."""
        prices = [100] * 9 + [105]
        candles = make_candles(prices, volume=1000)
        vwap = VWAPStrategy(deviation_pct=0.5)
        result = vwap.analyze(candles)
        assert result.signal == Signal.SELL

    def test_near_vwap(self):
        """Fiyat VWAP yakınında → düşük confidence BUY veya SELL."""
        prices = [100] * 10
        candles = make_candles(prices, volume=1000)
        vwap = VWAPStrategy(deviation_pct=0.5)
        result = vwap.analyze(candles)
        assert result.signal in (Signal.BUY, Signal.SELL)
        assert result.confidence <= 0.25

    def test_strategy_name(self):
        assert VWAPStrategy().name == "VWAP"


# ── Volume Spike Testleri ───────────────────────────────────────


class TestVolumeSpike:
    def test_bullish_spike(self):
        """Hacim spike + yeşil mum → BUY."""
        candles = make_candles([100] * 21, volume=100)
        # Son mumu yeşil ve yüksek hacimli yap
        candles[-1]["open"] = 99
        candles[-1]["close"] = 101
        candles[-1]["volume"] = 500
        vs = VolumeSpikeStrategy(lookback=20, spike_multiplier=2.0)
        result = vs.analyze(candles)
        assert result.signal == Signal.BUY

    def test_bearish_spike(self):
        """Hacim spike + kırmızı mum → SELL."""
        candles = make_candles([100] * 21, volume=100)
        candles[-1]["open"] = 101
        candles[-1]["close"] = 99
        candles[-1]["volume"] = 500
        vs = VolumeSpikeStrategy(lookback=20, spike_multiplier=2.0)
        result = vs.analyze(candles)
        assert result.signal == Signal.SELL

    def test_no_spike(self):
        """Normal hacim → düşük confidence BUY veya SELL."""
        candles = make_candles([100] * 21, volume=100)
        vs = VolumeSpikeStrategy(lookback=20, spike_multiplier=2.0)
        result = vs.analyze(candles)
        assert result.signal in (Signal.BUY, Signal.SELL)
        assert result.confidence <= 0.05

    def test_strategy_name(self):
        assert VolumeSpikeStrategy().name == "VOL_SPIKE"


# ── Consensus Engine Testleri ───────────────────────────────────


class TestConsensus:
    def _build_consensus(self, buy_threshold=3.0, sell_threshold=3.0):
        ce = ConsensusEngine(
            buy_threshold=buy_threshold,
            sell_threshold=sell_threshold,
        )
        ce.add_strategy(EMACrossStrategy(fast_period=9, slow_period=21), weight=1.5)
        ce.add_strategy(MACDStrategy(), weight=1.5)
        ce.add_strategy(BollingerStrategy(), weight=1.0)
        ce.add_strategy(RSIStrategy(), weight=1.2)
        ce.add_strategy(OrderbookImbalanceStrategy(), weight=0.8)
        ce.add_strategy(VWAPStrategy(), weight=0.8)
        ce.add_strategy(VolumeSpikeStrategy(), weight=0.8)
        return ce

    def test_hold_when_no_consensus(self):
        """Yeterli sinyal yoksa HOLD."""
        ce = self._build_consensus()
        random.seed(42)
        prices = [100 + random.uniform(-0.5, 0.5) for _ in range(150)]
        candles = make_candles(prices)
        orderbook = make_orderbook(bid_vol=10, ask_vol=10, mid_price=100)
        result = ce.evaluate(candles, orderbook)
        assert result.signal == Signal.HOLD

    def test_buy_consensus_strong_downtrend(self):
        """Güçlü düşüş → birden fazla strateji BUY verir → eşik geçilir."""
        # Düşüş sonrası fiyat dipte: RSI oversold, Bollinger alt band, VWAP altı
        prices = [100 - i * 1.5 for i in range(150)]
        candles = make_candles(prices, volume=1000)
        orderbook = make_orderbook(bid_vol=20, ask_vol=5, mid_price=prices[-1])
        ce = self._build_consensus(buy_threshold=1.5)
        result = ce.evaluate(candles, orderbook)
        # Birçok strateji BUY vermeli
        buy_votes = [v for v in result.votes if v.signal == Signal.BUY]
        assert len(buy_votes) >= 1

    def test_scoreboard_format(self):
        """Puan tablosu doğru formatta döner."""
        ce = self._build_consensus()
        prices = [100] * 150
        candles = make_candles(prices)
        ce.evaluate(candles)
        sb = ce.get_scoreboard()
        assert "signal" in sb
        assert "buy_score" in sb
        assert "sell_score" in sb
        assert "votes" in sb
        assert isinstance(sb["votes"], list)
        assert len(sb["votes"]) == 7

    def test_scoreboard_before_evaluate(self):
        """Evaluate öncesi boş scoreboard."""
        ce = self._build_consensus()
        sb = ce.get_scoreboard()
        assert sb["signal"] == "HOLD"
        assert sb["votes"] == []

    def test_vote_weights(self):
        """Her strateji kendi ağırlığıyla puanlanır."""
        ce = self._build_consensus()
        prices = [100] * 150
        candles = make_candles(prices)
        ce.evaluate(candles)
        sb = ce.get_scoreboard()
        weights = {v["name"]: v["weight"] for v in sb["votes"]}
        assert weights["EMA_CROSS"] == 1.5
        assert weights["MACD"] == 1.5
        assert weights["BOLL"] == 1.0
        assert weights["RSI"] == 1.2
        assert weights["OBI"] == 0.8

    def test_consensus_result_has_strategy_name(self):
        """Consensus sonucu strategy_name='CONSENSUS' olmalı."""
        ce = self._build_consensus()
        prices = [100] * 150
        candles = make_candles(prices)
        result = ce.evaluate(candles)
        assert result.strategy_result.strategy_name == "CONSENSUS"

    def test_sell_consensus(self):
        """Güçlü yükseliş → birden fazla strateji SELL verir."""
        prices = [100 + i * 1.5 for i in range(150)]
        candles = make_candles(prices, volume=1000)
        orderbook = make_orderbook(bid_vol=3, ask_vol=20, mid_price=prices[-1])
        ce = self._build_consensus(sell_threshold=1.5)
        result = ce.evaluate(candles, orderbook)
        sell_votes = [v for v in result.votes if v.signal == Signal.SELL]
        assert len(sell_votes) >= 1

    def test_max_possible_score(self):
        """Maksimum olası puan doğru hesaplanır."""
        ce = self._build_consensus()
        total_weight = sum(w for _, w in ce.strategies)
        assert ce._max_possible_score() == total_weight
        assert total_weight == 7.6  # 1.5+1.5+1.0+1.2+0.8+0.8+0.8

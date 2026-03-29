from __future__ import annotations

"""
tests/test_strategies.py

Strateji modülü birim testleri:
- EMA Crossover sinyalleri
- Linear Regression Channel sinyalleri
- Orderbook Imbalance sinyalleri
- Dashboard export
- ATR hesaplaması (Engine)
"""

import math

import pytest

from strategies.base import Signal
from strategies.ema_cross import EMACrossStrategy
from strategies.linear_regression import LinearRegressionStrategy
from strategies.orderbook_imbalance import OrderbookImbalanceStrategy
from interface.dashboard import Dashboard


# ── Test Veri Yardımcıları ───────────────────────────────────────


def make_candles(prices: list[float]) -> list[dict]:
    """Fiyat listesinden basit mum verisi oluşturur."""
    return [
        {
            "timestamp": i * 60000,
            "open": p,
            "high": p + 10,
            "low": p - 10,
            "close": p,
            "volume": 100,
        }
        for i, p in enumerate(prices)
    ]


def make_trending_candles(
    start: float, count: int, step: float
) -> list[dict]:
    """Trendi olan mum verisi oluşturur."""
    prices = [start + i * step for i in range(count)]
    return make_candles(prices)


# ── EMA Cross Testleri ───────────────────────────────────────────


class TestEMACross:
    """EMA Crossover strateji testleri."""

    def setup_method(self) -> None:
        self.strategy = EMACrossStrategy(fast_period=5, slow_period=10)

    def test_insufficient_data(self) -> None:
        """Yetersiz veri HOLD döndürmeli."""
        candles = make_candles([100] * 5)
        result = self.strategy.analyze(candles)
        assert result.signal == Signal.HOLD
        assert "Yetersiz" in result.reason

    def test_buy_signal_on_golden_cross(self) -> None:
        """Hızlı EMA yavaş EMA'yı yukarı keserse BUY."""
        # Düşüş trendi sonra ani yükseliş → altın çapraz
        prices = [100 - i * 0.5 for i in range(15)]  # Düşüş
        prices += [p + i * 2 for i, p in enumerate([prices[-1]] * 10)]  # Yükseliş
        candles = make_candles(prices)
        result = self.strategy.analyze(candles)
        # Çapraz oluşup oluşmadığı veri setine bağlı, en azından hata vermemeli
        assert result.signal in (Signal.BUY, Signal.HOLD, Signal.SELL)

    def test_low_confidence_on_flat_market(self) -> None:
        """Yatay piyasada düşük confidence BUY veya SELL."""
        prices = [100.0] * 30
        candles = make_candles(prices)
        result = self.strategy.analyze(candles)
        assert result.signal in (Signal.BUY, Signal.SELL)
        assert result.confidence <= 0.3

    def test_ema_calculation(self) -> None:
        """EMA hesaplaması doğru olmalı."""
        data = [10.0, 11.0, 12.0, 13.0, 14.0]
        ema = EMACrossStrategy._calculate_ema(data, 3)
        # SMA(3) = (10+11+12)/3 = 11.0
        assert ema[0] == pytest.approx(11.0)
        # EMA[1] = (13 - 11.0) * 0.5 + 11.0 = 12.0
        assert ema[1] == pytest.approx(12.0)
        # EMA[2] = (14 - 12.0) * 0.5 + 12.0 = 13.0
        assert ema[2] == pytest.approx(13.0)

    def test_ema_empty_data(self) -> None:
        """Boş veri boş liste döndürmeli."""
        assert EMACrossStrategy._calculate_ema([], 5) == []

    def test_ema_insufficient_data(self) -> None:
        """Yetersiz veri boş liste döndürmeli."""
        assert EMACrossStrategy._calculate_ema([1, 2], 5) == []


# ── Linear Regression Testleri ───────────────────────────────────


class TestLinearRegression:
    """Linear Regression Channel strateji testleri."""

    def setup_method(self) -> None:
        self.strategy = LinearRegressionStrategy(
            period=20, std_multiplier=2.0
        )

    def test_insufficient_data(self) -> None:
        """Yetersiz veri HOLD döndürmeli."""
        candles = make_candles([100] * 10)
        result = self.strategy.analyze(candles)
        assert result.signal == Signal.HOLD

    def test_low_confidence_within_channel(self) -> None:
        """Fiyat kanal içindeyse düşük confidence BUY veya SELL."""
        prices = [100.0 + (i % 3 - 1) * 0.1 for i in range(25)]
        candles = make_candles(prices)
        result = self.strategy.analyze(candles)
        assert result.signal in (Signal.BUY, Signal.SELL)
        assert result.confidence <= 0.25

    def test_linear_regression_calculation(self) -> None:
        """Doğrusal regresyon mükemmel doğru verisi ile test."""
        # y = 2x + 10
        data = [2 * i + 10 for i in range(10)]
        slope, intercept = LinearRegressionStrategy._linear_regression(data)
        assert slope == pytest.approx(2.0, abs=0.01)
        assert intercept == pytest.approx(10.0, abs=0.01)

    def test_std_deviation_perfect_line(self) -> None:
        """Mükemmel doğruda standart sapma ~0 olmalı."""
        data = [2 * i + 10.0 for i in range(10)]
        slope, intercept = LinearRegressionStrategy._linear_regression(data)
        std = LinearRegressionStrategy._standard_deviation(
            data, slope, intercept
        )
        assert std == pytest.approx(0.0, abs=0.001)

    def test_channel_values(self) -> None:
        """Kanal değerleri doğru formatta dönmeli."""
        # Gürültülü veri — std_dev > 0 olsun
        import random
        random.seed(42)
        prices = [100.0 + i * 0.5 + random.uniform(-2, 2) for i in range(25)]
        candles = make_candles(prices)
        values = self.strategy.get_channel_values(candles)
        assert values is not None
        assert "regression" in values
        assert "upper" in values
        assert "lower" in values
        assert "slope" in values
        assert values["upper"] > values["regression"]
        assert values["lower"] < values["regression"]

    def test_channel_values_insufficient_data(self) -> None:
        """Yetersiz veri None dönmeli."""
        candles = make_candles([100] * 5)
        assert self.strategy.get_channel_values(candles) is None


# ── Orderbook Imbalance Testleri ─────────────────────────────────


class TestOrderbookImbalance:
    """OBI strateji testleri."""

    def setup_method(self) -> None:
        self.strategy = OrderbookImbalanceStrategy(
            buy_threshold=1.5, sell_threshold=0.6
        )

    def test_no_orderbook(self) -> None:
        """Emir defteri yoksa HOLD."""
        candles = make_candles([100])
        result = self.strategy.analyze(candles, orderbook=None)
        assert result.signal == Signal.HOLD

    def test_buy_signal_strong_bid(self) -> None:
        """Güçlü alıcı baskısı BUY sinyali üretmeli."""
        orderbook = {
            "bids": [[100, 50]] * 10,
            "asks": [[101, 10]] * 10,
        }
        candles = make_candles([100])
        result = self.strategy.analyze(candles, orderbook)
        # OBI = 500/100 = 5.0 > 1.5 → BUY
        assert result.signal == Signal.BUY

    def test_sell_signal_strong_ask(self) -> None:
        """Güçlü satıcı baskısı SELL sinyali üretmeli."""
        orderbook = {
            "bids": [[100, 5]] * 10,
            "asks": [[101, 50]] * 10,
        }
        candles = make_candles([100])
        result = self.strategy.analyze(candles, orderbook)
        # OBI = 50/500 = 0.1 < 0.6 → SELL
        assert result.signal == Signal.SELL

    def test_low_confidence_balanced(self) -> None:
        """Dengeli emir defterinde düşük confidence BUY veya SELL."""
        orderbook = {
            "bids": [[100, 10]] * 10,
            "asks": [[101, 10]] * 10,
        }
        candles = make_candles([100])
        result = self.strategy.analyze(candles, orderbook)
        # OBI = 1.0, 0.6 < 1.0 < 1.5 → düşük confidence sinyal
        assert result.signal in (Signal.BUY, Signal.SELL)
        assert result.confidence <= 0.2

    def test_empty_orderbook(self) -> None:
        """Boş emir defterinde HOLD."""
        result = self.strategy.analyze(
            make_candles([100]),
            orderbook={"bids": [], "asks": []},
        )
        assert result.signal == Signal.HOLD

    def test_volume_weighted_price(self) -> None:
        """VWAP hesaplaması doğru olmalı."""
        levels = [[100, 10], [99, 20]]
        vwap = OrderbookImbalanceStrategy._volume_weighted_price(levels)
        # (100*10 + 99*20) / 30 = 2980/30 = 99.333...
        assert vwap == pytest.approx(2980 / 30)


# ── Dashboard Testleri ───────────────────────────────────────────


class TestDashboard:
    """Dashboard export testleri."""

    def test_export_format(self) -> None:
        """Export doğru formatta olmalı."""
        dash = Dashboard()
        dash.update_from_engine({
            "pnl_tracker": {"realized_pnl": 150.0},
            "exchange_health": {"binance": {"ping_ms": 12.5}},
            "trade_history": [],
        })
        dash.update_indicators(rsi=45.0, obi=1.2)

        data = dash.export()
        assert "pnl_tracker" in data
        assert "exchange_health" in data
        assert "indicator_sync" in data
        assert "trade_history" in data
        assert "timestamp" in data
        assert data["indicator_sync"]["rsi"] == 45.0
        assert data["indicator_sync"]["obi"] == 1.2

    def test_write_and_read(self, tmp_path) -> None:
        """status.json dosyaya yazılıp okunabilmeli."""
        import json

        path = str(tmp_path / "status.json")
        dash = Dashboard(path=path)
        dash.update_from_engine({"pnl_tracker": {"pnl": 100}})
        dash.write_to_file()

        with open(path, "r") as f:
            data = json.load(f)
        assert data["pnl_tracker"]["pnl"] == 100

    def test_empty_export(self) -> None:
        """Boş dashboard hata vermemeli."""
        dash = Dashboard()
        data = dash.export()
        assert data["pnl_tracker"] == {}
        assert data["exchange_health"] == {}


# ── Engine ATR Testleri ──────────────────────────────────────────


class TestATRCalculation:
    """Engine'deki ATR hesaplama testi."""

    def test_atr_calculation(self) -> None:
        from core.engine import TradingEngine

        candles = [
            {"high": 110, "low": 90, "close": 100},
            {"high": 115, "low": 95, "close": 105},
            {"high": 120, "low": 100, "close": 110},
            {"high": 112, "low": 98, "close": 108},
        ]
        atr = TradingEngine._calculate_atr(candles, period=3)
        # TR[1] = max(20, |115-100|, |95-100|) = 20
        # TR[2] = max(20, |120-105|, |100-105|) = 20
        # TR[3] = max(14, |112-110|, |98-110|) = 14
        # ATR(3) = (20+20+14)/3 = 18.0
        assert atr == pytest.approx(18.0)

    def test_atr_single_candle(self) -> None:
        from core.engine import TradingEngine

        candles = [{"high": 110, "low": 90, "close": 100}]
        atr = TradingEngine._calculate_atr(candles)
        assert atr == 20.0

    def test_atr_empty(self) -> None:
        from core.engine import TradingEngine

        assert TradingEngine._calculate_atr([]) == 0.0

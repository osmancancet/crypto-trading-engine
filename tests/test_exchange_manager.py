"""
tests/test_exchange_manager.py

ExchangeManager sınıfı için birim testleri.
Saf mantık testleri (OBI, spread, fiyat ofseti) + mock tabanlı async testler.
"""

import asyncio
import os
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from core.exchange_manager import (
    ExchangeManager,
    LIMIT_OFFSET,
    SPREAD_THRESHOLD,
)
from core.types import ExchangeId, Side, Ticker


# ── Fixtures ─────────────────────────────────────────────────────


@pytest.fixture
def manager() -> ExchangeManager:
    """Boş bir ExchangeManager instance'ı döndürür."""
    return ExchangeManager()


@pytest.fixture
def manager_with_tickers(manager: ExchangeManager) -> ExchangeManager:
    """Binance ve Coinbase ticker verileri önceden yüklenmiş manager."""
    manager.tickers[(ExchangeId.BINANCE, "BTC/USDT")] = Ticker(
        exchange=ExchangeId.BINANCE,
        symbol="BTC/USDT",
        bid=69_935.0,
        ask=69_936.0,
        last=69_935.5,
        timestamp=1773211500,
    )
    manager.tickers[(ExchangeId.COINBASE, "BTC/USDT")] = Ticker(
        exchange=ExchangeId.COINBASE,
        symbol="BTC/USDT",
        bid=69_947.0,
        ask=69_948.0,
        last=69_947.5,
        timestamp=1773211500,
    )
    return manager


# ── OBI Testleri ─────────────────────────────────────────────────


class TestCalculateOBI:
    """Orderbook Imbalance hesaplama testleri."""

    def test_balanced_orderbook(self, manager: ExchangeManager) -> None:
        """Eşit hacimli emir defterinde OBI ~1.0 olmalı."""
        orderbook = {
            "bids": [[100, 10], [99, 10], [98, 10], [97, 10], [96, 10]],
            "asks": [[101, 10], [102, 10], [103, 10], [104, 10], [105, 10]],
        }
        obi = manager.calculate_obi(orderbook)
        assert obi == pytest.approx(1.0)

    def test_buy_pressure(self, manager: ExchangeManager) -> None:
        """Alıcı hacmi yüksekse OBI > 1.0 olmalı."""
        orderbook = {
            "bids": [[100, 50], [99, 50], [98, 50], [97, 50], [96, 50]],
            "asks": [[101, 10], [102, 10], [103, 10], [104, 10], [105, 10]],
        }
        obi = manager.calculate_obi(orderbook)
        assert obi == pytest.approx(5.0)

    def test_sell_pressure(self, manager: ExchangeManager) -> None:
        """Satıcı hacmi yüksekse OBI < 1.0 olmalı."""
        orderbook = {
            "bids": [[100, 5], [99, 5], [98, 5], [97, 5], [96, 5]],
            "asks": [[101, 50], [102, 50], [103, 50], [104, 50], [105, 50]],
        }
        obi = manager.calculate_obi(orderbook)
        assert obi == pytest.approx(0.1)

    def test_empty_orderbook(self, manager: ExchangeManager) -> None:
        """Boş emir defterinde OBI 0.0 olmalı."""
        obi = manager.calculate_obi({"bids": [], "asks": []})
        assert obi == 0.0

    def test_custom_levels(self, manager: ExchangeManager) -> None:
        """Sadece belirtilen seviye sayısı hesaba katılmalı."""
        orderbook = {
            "bids": [[100, 10], [99, 10], [98, 100]],
            "asks": [[101, 10], [102, 10], [103, 100]],
        }
        obi_2 = manager.calculate_obi(orderbook, levels=2)
        assert obi_2 == pytest.approx(1.0)


# ── Spread Testleri ──────────────────────────────────────────────


class TestCrossExchangeSpread:
    """Çapraz borsa spread hesaplama ve doğrulama testleri."""

    def test_spread_calculation(
        self, manager_with_tickers: ExchangeManager
    ) -> None:
        """Spread doğru hesaplanmalı."""
        spread = manager_with_tickers.get_cross_exchange_spread("BTC/USDT")
        assert spread is not None
        # Binance mid: 69935.5, Coinbase mid: 69947.5
        # Fark: 12.0, Ortalama: 69941.5
        # Spread: 12.0 / 69941.5 ≈ 0.0001715
        expected = 12.0 / 69941.5
        assert spread == pytest.approx(expected, rel=1e-4)

    def test_spread_valid_under_threshold(
        self, manager_with_tickers: ExchangeManager
    ) -> None:
        """Spread eşiğin altındaysa geçerli olmalı."""
        # 12.0 / 69941.5 ≈ 0.000172 < 0.0005 → geçerli
        assert manager_with_tickers.is_spread_valid("BTC/USDT") is True

    def test_spread_invalid_over_threshold(
        self, manager: ExchangeManager
    ) -> None:
        """Spread eşiğin üstündeyse geçersiz olmalı."""
        # Büyük fiyat farkı oluştur: Binance 70000, Coinbase 69900
        manager.tickers[(ExchangeId.BINANCE, "BTC/USDT")] = Ticker(
            exchange=ExchangeId.BINANCE,
            symbol="BTC/USDT",
            bid=70_000.0,
            ask=70_000.0,
            last=70_000.0,
            timestamp=0,
        )
        manager.tickers[(ExchangeId.COINBASE, "BTC/USDT")] = Ticker(
            exchange=ExchangeId.COINBASE,
            symbol="BTC/USDT",
            bid=69_900.0,
            ask=69_900.0,
            last=69_900.0,
            timestamp=0,
        )
        # Spread: 100 / 69950 ≈ 0.00143 > 0.0005 → geçersiz
        assert manager.is_spread_valid("BTC/USDT") is False

    def test_spread_missing_data(self, manager: ExchangeManager) -> None:
        """Veri eksikse spread None, doğrulama False olmalı."""
        assert manager.get_cross_exchange_spread("BTC/USDT") is None
        assert manager.is_spread_valid("BTC/USDT") is False

    def test_spread_single_exchange(self, manager: ExchangeManager) -> None:
        """Tek borsa verisi varsa spread None olmalı."""
        manager.tickers[(ExchangeId.BINANCE, "BTC/USDT")] = Ticker(
            exchange=ExchangeId.BINANCE,
            symbol="BTC/USDT",
            bid=70_000.0,
            ask=70_000.0,
            last=70_000.0,
            timestamp=0,
        )
        assert manager.get_cross_exchange_spread("BTC/USDT") is None


# ── Limit Emir Fiyat Ofseti Testleri ─────────────────────────────


class TestLimitOrderOffset:
    """Limit emir fiyat ofseti hesaplama testleri."""

    @pytest.mark.asyncio
    async def test_buy_order_price_offset(
        self, manager: ExchangeManager
    ) -> None:
        """BUY emri referans fiyatın %0.01 üstünde olmalı."""
        mock_exchange = MagicMock()
        mock_exchange.create_limit_order = AsyncMock(
            return_value={"id": "123", "status": "open"}
        )
        manager.exchanges[ExchangeId.BINANCE] = mock_exchange

        reference_price = 70_000.0
        expected_price = reference_price * (1 + LIMIT_OFFSET)

        result = await manager.place_limit_order(
            ExchangeId.BINANCE, "BTC/USDT", Side.BUY, 0.01, reference_price
        )

        mock_exchange.create_limit_order.assert_called_once_with(
            "BTC/USDT", "buy", 0.01, expected_price
        )
        assert result.price == pytest.approx(expected_price)
        assert result.side == Side.BUY
        assert result.order_id == "123"

    @pytest.mark.asyncio
    async def test_sell_order_price_offset(
        self, manager: ExchangeManager
    ) -> None:
        """SELL emri referans fiyatın %0.01 altında olmalı."""
        mock_exchange = MagicMock()
        mock_exchange.create_limit_order = AsyncMock(
            return_value={"id": "456", "status": "open"}
        )
        manager.exchanges[ExchangeId.BINANCE] = mock_exchange

        reference_price = 70_000.0
        expected_price = reference_price * (1 - LIMIT_OFFSET)

        result = await manager.place_limit_order(
            ExchangeId.BINANCE, "BTC/USDT", Side.SELL, 0.01, reference_price
        )

        mock_exchange.create_limit_order.assert_called_once_with(
            "BTC/USDT", "sell", 0.01, expected_price
        )
        assert result.price == pytest.approx(expected_price)
        assert result.side == Side.SELL


# ── Initialize Testleri ──────────────────────────────────────────


class TestInitialize:
    """Başlatma ve mod kontrolü testleri."""

    @pytest.mark.asyncio
    async def test_live_mode_without_confirm_raises(
        self, manager: ExchangeManager
    ) -> None:
        """MODE=LIVE olup LIVE_CONFIRM yoksa ValueError fırlatmalı."""
        with patch.dict(os.environ, {"MODE": "LIVE", "LIVE_CONFIRM": ""}):
            with pytest.raises(ValueError, match="LIVE_CONFIRM=YES"):
                await manager.initialize()

    @pytest.mark.asyncio
    async def test_live_mode_with_wrong_confirm_raises(
        self, manager: ExchangeManager
    ) -> None:
        """LIVE_CONFIRM=YES dışında bir değer de ValueError fırlatmalı."""
        with patch.dict(os.environ, {"MODE": "LIVE", "LIVE_CONFIRM": "NO"}):
            with pytest.raises(ValueError, match="LIVE_CONFIRM=YES"):
                await manager.initialize()


# ── Health Snapshot Testleri ─────────────────────────────────────


class TestHealthSnapshot:
    """Sağlık verisi export testi."""

    def test_empty_health(self, manager: ExchangeManager) -> None:
        """Başlatılmamış manager boş snapshot döndürmeli."""
        snapshot = manager.get_health_snapshot()
        assert snapshot == {}

    def test_health_with_data(self, manager: ExchangeManager) -> None:
        """Sağlık verisi doğru formatta export edilmeli."""
        from core.types import ExchangeHealth

        manager.health[ExchangeId.BINANCE] = ExchangeHealth(
            exchange=ExchangeId.BINANCE,
            ping_ms=15.5,
            connected=True,
            last_heartbeat=1773211500000,
        )
        snapshot = manager.get_health_snapshot()
        assert "binance" in snapshot
        assert snapshot["binance"]["ping_ms"] == 15.5
        assert snapshot["binance"]["connected"] is True
        assert snapshot["binance"]["last_heartbeat"] == 1773211500000

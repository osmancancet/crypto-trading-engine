from __future__ import annotations

"""
tests/test_web_control.py

Web kontrol API endpoint testleri.
"""

import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from httpx import AsyncClient, ASGITransport

from interface.web import app, set_engine


def _make_mock_engine(symbols=None, leverage=5, market_type="future"):
    """Test için mock TradingEngine oluşturur."""
    engine = MagicMock()
    engine.symbols = list(symbols or ["BTC/USDT"])
    engine.market_type = market_type
    engine.leverage = leverage
    engine.primary_exchange = MagicMock()
    engine.primary_exchange.value = "binance"
    engine.consensus = None
    engine._running = MagicMock()
    engine._running.is_set.return_value = True

    engine.get_config.return_value = {
        "symbols": list(engine.symbols),
        "market_type": market_type,
        "leverage": leverage,
        "primary_exchange": "binance",
        "running": True,
        "strategy_count": 8,
        "consensus_enabled": True,
    }

    engine.add_symbol = MagicMock(side_effect=lambda s: s not in engine.symbols and (engine.symbols.append(s) or True))
    engine.remove_symbol = MagicMock(side_effect=lambda s: (
        s in engine.symbols and len(engine.symbols) > 1 and (engine.symbols.remove(s) or True)
    ))

    engine.exchange_manager = MagicMock()
    engine.exchange_manager.set_leverage = AsyncMock()
    engine.exchange_manager.set_margin_mode = AsyncMock()
    engine.exchange_manager.fetch_top_volume_symbols = AsyncMock(return_value=[
        {"symbol": "BTC/USDT", "volume_24h": 5e9, "last_price": 70000.0, "change_pct": 1.5},
        {"symbol": "ETH/USDT", "volume_24h": 3e9, "last_price": 3500.0, "change_pct": -0.3},
        {"symbol": "SOL/USDT", "volume_24h": 1e9, "last_price": 150.0, "change_pct": 2.1},
    ])

    return engine


@pytest.fixture
def mock_engine():
    engine = _make_mock_engine()
    set_engine(engine)
    yield engine
    set_engine(None)


@pytest.mark.asyncio
class TestConfigEndpoint:
    async def test_get_config(self, mock_engine):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            res = await client.get("/api/config")
        data = res.json()
        assert data["symbols"] == ["BTC/USDT"]
        assert data["leverage"] == 5
        assert data["market_type"] == "future"
        assert data["running"] is True

    async def test_config_no_engine(self):
        set_engine(None)
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            res = await client.get("/api/config")
        assert "error" in res.json()


@pytest.mark.asyncio
class TestSymbolEndpoints:
    async def test_add_symbol(self, mock_engine):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            res = await client.post("/api/symbols/add", json={"symbol": "ETH/USDT:USDT"})
        data = res.json()
        assert data["ok"] is True
        assert "ETH/USDT:USDT" in data["symbols"]

    async def test_add_duplicate_symbol(self, mock_engine):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            res = await client.post("/api/symbols/add", json={"symbol": "BTC/USDT"})
        data = res.json()
        assert "error" in data

    async def test_remove_symbol(self, mock_engine):
        mock_engine.symbols = ["BTC/USDT", "ETH/USDT"]
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            res = await client.post("/api/symbols/remove", json={"symbol": "ETH/USDT"})
        data = res.json()
        assert data["ok"] is True
        assert "ETH/USDT" not in data["symbols"]

    async def test_remove_last_symbol_fails(self, mock_engine):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            res = await client.post("/api/symbols/remove", json={"symbol": "BTC/USDT"})
        data = res.json()
        assert "error" in data

    async def test_symbol_uppercase(self, mock_engine):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            res = await client.post("/api/symbols/add", json={"symbol": "eth/usdt"})
        data = res.json()
        assert data["ok"] is True
        assert "ETH/USDT" in data["symbols"]


@pytest.mark.asyncio
class TestLeverageEndpoint:
    async def test_set_leverage(self, mock_engine):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            res = await client.post("/api/leverage", json={"leverage": 10})
        data = res.json()
        assert data["ok"] is True
        assert data["leverage"] == 10
        assert mock_engine.leverage == 10

    async def test_leverage_too_high(self, mock_engine):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            res = await client.post("/api/leverage", json={"leverage": 200})
        assert "error" in res.json()

    async def test_leverage_too_low(self, mock_engine):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            res = await client.post("/api/leverage", json={"leverage": 0})
        assert "error" in res.json()


@pytest.mark.asyncio
class TestTopVolumeEndpoint:
    async def test_top_volume(self, mock_engine):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            res = await client.get("/api/top-volume?limit=10&quote=USDT")
        data = res.json()
        assert "coins" in data
        assert len(data["coins"]) == 3
        assert data["coins"][0]["symbol"] == "BTC/USDT"

    async def test_top_volume_default_params(self, mock_engine):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            res = await client.get("/api/top-volume")
        data = res.json()
        assert "coins" in data


@pytest.mark.asyncio
class TestControlPage:
    async def test_control_html_served(self, mock_engine):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            res = await client.get("/control")
        assert res.status_code == 200
        assert "KRIPTOBOT KONTROL" in res.text

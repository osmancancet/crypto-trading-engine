from __future__ import annotations

"""
tests/test_risk.py

Risk modülü birim testleri:
- Pozisyon boyutu hesaplama (%2 kuralı)
- SL/TP hesaplama
- RiskManager: pozisyon açma/kapatma, kill-switch, maks pozisyon
- StateManager: JSON persistence
"""

import json
import os
import tempfile

import pytest

from core.types import ExchangeId, Side
from database.state_manager import StateManager
from risk.position_sizer import (
    calculate_position_size,
    calculate_risk_amount,
    calculate_stop_loss,
    calculate_take_profit,
)
from risk.risk_manager import (
    DAILY_LOSS_LIMIT,
    MAX_OPEN_POSITIONS,
    RiskManager,
)
from risk.types import DailyPnL, PositionStatus


# ── Position Sizer Testleri ──────────────────────────────────────


class TestPositionSizer:
    """Pozisyon boyutu hesaplama testleri."""

    def test_basic_calculation(self) -> None:
        """Standart senaryo: 10000 USDT, giriş 70000, SL 69300."""
        size = calculate_position_size(10_000, 70_000, 69_300)
        # Risk: 10000 * 0.02 = 200, Fark: 700
        # Boyut: 200 / 700 ≈ 0.2857
        assert size == pytest.approx(200 / 700, rel=1e-4)

    def test_zero_balance(self) -> None:
        """Bakiye sıfırsa boyut 0 olmalı."""
        assert calculate_position_size(0, 70_000, 69_300) == 0.0

    def test_negative_balance(self) -> None:
        """Negatif bakiyede boyut 0 olmalı."""
        assert calculate_position_size(-100, 70_000, 69_300) == 0.0

    def test_same_entry_and_sl(self) -> None:
        """Giriş ve SL aynı ise boyut 0 olmalı (sıfıra bölme koruması)."""
        assert calculate_position_size(10_000, 70_000, 70_000) == 0.0

    def test_custom_risk_pct(self) -> None:
        """Farklı risk yüzdesi ile hesaplama."""
        size = calculate_position_size(10_000, 70_000, 69_300, risk_pct=0.01)
        # Risk: 10000 * 0.01 = 100, Fark: 700
        assert size == pytest.approx(100 / 700, rel=1e-4)

    def test_risk_amount(self) -> None:
        """Risk tutarı hesaplaması."""
        assert calculate_risk_amount(10_000) == 200.0
        assert calculate_risk_amount(10_000, 0.01) == 100.0
        assert calculate_risk_amount(0) == 0.0


class TestStopLossCalculation:
    """ATR tabanlı stop-loss testleri."""

    def test_long_stop_loss(self) -> None:
        """Long pozisyon SL giriş fiyatının altında olmalı."""
        sl = calculate_stop_loss(70_000, is_long=True, atr=500, multiplier=1.5)
        assert sl == 70_000 - (500 * 1.5)

    def test_short_stop_loss(self) -> None:
        """Short pozisyon SL giriş fiyatının üstünde olmalı."""
        sl = calculate_stop_loss(70_000, is_long=False, atr=500, multiplier=1.5)
        assert sl == 70_000 + (500 * 1.5)


class TestTakeProfitCalculation:
    """Risk/Ödül oranına göre take-profit testleri."""

    def test_long_take_profit(self) -> None:
        """Long TP giriş fiyatının üstünde olmalı."""
        tp = calculate_take_profit(70_000, 69_300, rr_ratio=2.0)
        # Risk: 700, TP: 70000 + 1400 = 71400
        assert tp == 71_400.0

    def test_short_take_profit(self) -> None:
        """Short TP giriş fiyatının altında olmalı."""
        tp = calculate_take_profit(70_000, 70_700, rr_ratio=2.0)
        # Risk: 700, TP: 70000 - 1400 = 68600
        assert tp == 68_600.0


# ── StateManager Testleri ────────────────────────────────────────


class TestStateManager:
    """JSON state persistence testleri."""

    def test_save_and_load(self, tmp_path) -> None:
        """Kaydet ve yükle döngüsü doğru çalışmalı."""
        path = str(tmp_path / "state.json")
        sm = StateManager(path)
        data = {"positions": [{"id": "abc"}], "killed": False}
        sm.save(data)
        loaded = sm.load()
        assert loaded["positions"][0]["id"] == "abc"
        assert loaded["killed"] is False

    def test_load_missing_file(self, tmp_path) -> None:
        """Dosya yoksa boş dict dönmeli."""
        path = str(tmp_path / "nonexistent.json")
        sm = StateManager(path)
        assert sm.load() == {}

    def test_load_corrupt_file(self, tmp_path) -> None:
        """Bozuk JSON boş dict dönmeli."""
        path = str(tmp_path / "corrupt.json")
        with open(path, "w") as f:
            f.write("{invalid json")
        sm = StateManager(path)
        assert sm.load() == {}

    def test_update(self, tmp_path) -> None:
        """Tek anahtar güncelleme çalışmalı."""
        path = str(tmp_path / "state.json")
        sm = StateManager(path)
        sm.load()
        sm.update("key1", "value1")
        assert sm.get("key1") == "value1"
        # Diskten tekrar oku
        sm2 = StateManager(path)
        sm2.load()
        assert sm2.get("key1") == "value1"

    def test_clear(self, tmp_path) -> None:
        """Clear sonrası state boş olmalı."""
        path = str(tmp_path / "state.json")
        sm = StateManager(path)
        sm.save({"data": 123})
        sm.clear()
        assert sm.load() == {}


# ── RiskManager Testleri ─────────────────────────────────────────


@pytest.fixture
def risk_mgr(tmp_path) -> RiskManager:
    """Geçici state dosyası ile RiskManager."""
    sm = StateManager(str(tmp_path / "state.json"))
    rm = RiskManager(state_manager=sm)
    rm.set_daily_starting_balance(10_000.0)
    return rm


class TestRiskManagerPositions:
    """Pozisyon açma/kapatma testleri."""

    def test_open_position(self, risk_mgr: RiskManager) -> None:
        """Pozisyon başarıyla açılmalı."""
        pos = risk_mgr.open_position(
            exchange=ExchangeId.BINANCE,
            symbol="BTC/USDT",
            side=Side.BUY,
            entry_price=70_000,
            amount=0.01,
            stop_loss=69_300,
            take_profit=71_400,
        )
        assert pos is not None
        assert pos.status == PositionStatus.OPEN
        assert len(risk_mgr.get_open_positions()) == 1

    def test_max_positions_enforced(self, risk_mgr: RiskManager) -> None:
        """Maks 3 pozisyon sınırı çalışmalı."""
        for i in range(MAX_OPEN_POSITIONS):
            pos = risk_mgr.open_position(
                exchange=ExchangeId.BINANCE,
                symbol=f"COIN{i}/USDT",
                side=Side.BUY,
                entry_price=100,
                amount=1,
                stop_loss=90,
                take_profit=120,
            )
            assert pos is not None

        # 4. pozisyon reddedilmeli
        pos = risk_mgr.open_position(
            exchange=ExchangeId.BINANCE,
            symbol="EXTRA/USDT",
            side=Side.BUY,
            entry_price=100,
            amount=1,
            stop_loss=90,
            take_profit=120,
        )
        assert pos is None

    def test_close_position_pnl(self, risk_mgr: RiskManager) -> None:
        """Pozisyon kapatma PnL doğru hesaplamalı."""
        pos = risk_mgr.open_position(
            exchange=ExchangeId.BINANCE,
            symbol="BTC/USDT",
            side=Side.BUY,
            entry_price=70_000,
            amount=0.1,
            stop_loss=69_300,
            take_profit=71_400,
        )
        assert pos is not None

        closed = risk_mgr.close_position(pos.position_id, 70_500)
        assert closed is not None
        # PnL: (70500 - 70000) * 0.1 = 50
        assert closed.pnl == pytest.approx(50.0)
        assert closed.status == PositionStatus.CLOSED

    def test_close_short_position_pnl(self, risk_mgr: RiskManager) -> None:
        """Short pozisyon PnL doğru hesaplamalı."""
        pos = risk_mgr.open_position(
            exchange=ExchangeId.BINANCE,
            symbol="BTC/USDT",
            side=Side.SELL,
            entry_price=70_000,
            amount=0.1,
            stop_loss=70_700,
            take_profit=68_600,
        )
        assert pos is not None

        closed = risk_mgr.close_position(pos.position_id, 69_500)
        assert closed is not None
        # PnL: (70000 - 69500) * 0.1 = 50
        assert closed.pnl == pytest.approx(50.0)


class TestKillSwitch:
    """Kill-switch testleri."""

    def test_kill_switch_activates_on_5pct_loss(
        self, risk_mgr: RiskManager
    ) -> None:
        """Günlük %5 kayıpta kill-switch aktifleşmeli."""
        # Başlangıç: 10000 USDT, %5 = 500 USDT kayıp
        pos = risk_mgr.open_position(
            exchange=ExchangeId.BINANCE,
            symbol="BTC/USDT",
            side=Side.BUY,
            entry_price=70_000,
            amount=1.0,
            stop_loss=69_000,
            take_profit=72_000,
        )
        assert pos is not None

        # 500 USDT kayıp → %5
        risk_mgr.close_position(pos.position_id, 69_500)
        assert risk_mgr.killed is True

    def test_kill_switch_blocks_new_positions(
        self, risk_mgr: RiskManager
    ) -> None:
        """Kill-switch aktifken yeni pozisyon açılamamalı."""
        risk_mgr.killed = True
        pos = risk_mgr.open_position(
            exchange=ExchangeId.BINANCE,
            symbol="BTC/USDT",
            side=Side.BUY,
            entry_price=70_000,
            amount=0.01,
            stop_loss=69_300,
            take_profit=71_400,
        )
        assert pos is None

    def test_daily_reset_clears_kill_switch(
        self, risk_mgr: RiskManager
    ) -> None:
        """Günlük sıfırlama kill-switch'i temizlemeli."""
        risk_mgr.killed = True
        risk_mgr.reset_daily(10_000)
        assert risk_mgr.killed is False


class TestStopLevelChecks:
    """SL/TP seviye kontrol testleri."""

    def test_stop_loss_triggered(self, risk_mgr: RiskManager) -> None:
        """Fiyat SL'ye düşünce pozisyon STOPPED olarak kapanmalı."""
        pos = risk_mgr.open_position(
            exchange=ExchangeId.BINANCE,
            symbol="BTC/USDT",
            side=Side.BUY,
            entry_price=70_000,
            amount=0.1,
            stop_loss=69_300,
            take_profit=71_400,
        )
        assert pos is not None

        triggered = risk_mgr.check_stop_levels("BTC/USDT", 69_200)
        assert len(triggered) == 1
        assert triggered[0].status == PositionStatus.STOPPED

    def test_take_profit_triggered(self, risk_mgr: RiskManager) -> None:
        """Fiyat TP'ye çıkınca pozisyon TARGET olarak kapanmalı."""
        pos = risk_mgr.open_position(
            exchange=ExchangeId.BINANCE,
            symbol="BTC/USDT",
            side=Side.BUY,
            entry_price=70_000,
            amount=0.1,
            stop_loss=69_300,
            take_profit=71_400,
        )
        assert pos is not None

        triggered = risk_mgr.check_stop_levels("BTC/USDT", 71_500)
        assert len(triggered) == 1
        assert triggered[0].status == PositionStatus.TARGET

    def test_no_trigger_in_range(self, risk_mgr: RiskManager) -> None:
        """Fiyat SL-TP arasındaysa tetiklenmemeli."""
        risk_mgr.open_position(
            exchange=ExchangeId.BINANCE,
            symbol="BTC/USDT",
            side=Side.BUY,
            entry_price=70_000,
            amount=0.1,
            stop_loss=69_300,
            take_profit=71_400,
        )
        triggered = risk_mgr.check_stop_levels("BTC/USDT", 70_500)
        assert len(triggered) == 0


class TestStatePersistence:
    """State persistence entegrasyon testleri."""

    def test_positions_survive_restart(self, tmp_path) -> None:
        """Pozisyonlar state.json üzerinden yeniden yüklenebilmeli."""
        path = str(tmp_path / "state.json")

        # İlk oturum: pozisyon aç
        rm1 = RiskManager(StateManager(path))
        rm1.set_daily_starting_balance(10_000)
        rm1.open_position(
            exchange=ExchangeId.BINANCE,
            symbol="BTC/USDT",
            side=Side.BUY,
            entry_price=70_000,
            amount=0.1,
            stop_loss=69_300,
            take_profit=71_400,
        )

        # İkinci oturum: state'den yükle
        rm2 = RiskManager(StateManager(path))
        rm2.load_state()
        assert len(rm2.get_open_positions()) == 1
        pos = rm2.get_open_positions()[0]
        assert pos.symbol == "BTC/USDT"
        assert pos.entry_price == 70_000


class TestDailyPnL:
    """Günlük PnL takip testleri."""

    def test_daily_loss_pct(self) -> None:
        """Günlük kayıp yüzdesi doğru hesaplanmalı."""
        pnl = DailyPnL(date="2026-03-14", starting_balance=10_000)
        pnl.realized_pnl = -300
        assert pnl.daily_loss_pct == pytest.approx(-0.03)

    def test_daily_loss_pct_zero_balance(self) -> None:
        """Sıfır bakiyede yüzde 0 olmalı."""
        pnl = DailyPnL(date="2026-03-14", starting_balance=0)
        assert pnl.daily_loss_pct == 0.0

    def test_pnl_summary(self, risk_mgr: RiskManager) -> None:
        """PnL özeti doğru formatta olmalı."""
        summary = risk_mgr.get_pnl_summary()
        assert "realized_pnl" in summary
        assert "daily_loss_pct" in summary
        assert "open_positions" in summary
        assert "killed" in summary

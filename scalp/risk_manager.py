from __future__ import annotations

"""
scalp/risk_manager.py

Scalp trading için bağımsız risk yönetimi — CROSS MARGIN.
Normal trading risk_manager'ından tamamen ayrıdır.

Cross Margin Mantığı:
  - Tüm bakiye tüm pozisyonların margin'i olarak kullanılır
  - Likidasyon: bakiye + unrealized PnL ≤ maintenance margin olunca tasfiye
  - Maintenance margin rate: %0.4 (Binance USDT-M standart)
  - Bir pozisyonun kârı diğerinin zararını karşılayabilir
"""

import uuid
from datetime import datetime, timezone
from typing import Optional

from loguru import logger

from core.types import ExchangeId, Side
from database.state_manager import StateManager
from risk.types import DailyPnL, Position, PositionStatus

# ── Scalp Sabitleri ──────────────────────────────────────────────
SCALP_MAX_POSITIONS: int = 1
SCALP_TAKER_FEE: float = 0.0005  # Binance USDT-M taker: %0.05
SCALP_DEFAULT_LEVERAGE: int = 20
SCALP_PAPER_BALANCE: float = 200.0
SCALP_MAINTENANCE_RATE: float = 0.004  # %0.4 maintenance margin (Binance standart)

# SL/TP sabitleri — 5m timeframe için ayarlanmış
SCALP_SL_PCT: float = 0.012  # %1.2 SL (gürültüye dayanıklı)
SCALP_TP_PCT: float = 0.024  # %2.4 TP (2:1 R:R korunuyor)
SCALP_TRAILING_TRIGGER: float = 0.008  # %0.8 kâra geçince trailing başlar
SCALP_TRAILING_DISTANCE: float = 0.005  # %0.5 — SL, fiyatın %0.5 gerisinden takip eder
SCALP_MAX_HOLD_SECONDS: int = 900  # 15 dakika max süre

# Sabit kaldıraç — komisyon kontrolü için
SCALP_LEVERAGE_TIERS: list[tuple[float, int]] = [
    (3.5, 10),   # skor >= 3.5 → 10x (çok güçlü sinyal)
    (3.0, 8),    # skor >= 3.0 → 8x
    (2.5, 6),    # skor >= 2.5 → 6x (varsayılan minimum)
]

# Risk bazlı pozisyon boyutu — tek trade'de maks %1.5 risk
SCALP_MAX_RISK_PCT: float = 0.015


class ScalpRiskManager:
    """Scalp pozisyon ve risk yönetimi — CROSS MARGIN modu.

    Cross margin: tüm bakiye paylaşılır, likidasyon hesabı
    toplam equity üzerinden yapılır (Binance cross margin gibi).
    """

    def __init__(self, state_path: str = "scalp_state.json") -> None:
        self.state_manager = StateManager(path=state_path)
        self.positions: list[Position] = []
        self.daily_pnl: DailyPnL = DailyPnL(
            date=datetime.now(timezone.utc).strftime("%Y-%m-%d"),
            starting_balance=SCALP_PAPER_BALANCE,
        )
        self.killed: bool = False
        self.paper_balance: float = SCALP_PAPER_BALANCE

    # ── State Yönetimi ─────────────────────────────────────────

    def load_state(self) -> None:
        """scalp_state.json'dan pozisyonları yükler."""
        state = self.state_manager.load()

        raw_positions = state.get("positions", [])
        self.positions = []
        for p in raw_positions:
            try:
                pos = Position(
                    position_id=p["position_id"],
                    exchange=ExchangeId(p["exchange"]),
                    symbol=p["symbol"],
                    side=Side(p["side"]),
                    entry_price=p["entry_price"],
                    amount=p["amount"],
                    stop_loss=p["stop_loss"],
                    take_profit=p["take_profit"],
                    status=PositionStatus(p.get("status", "open")),
                    order_id=p.get("order_id", ""),
                    pnl=p.get("pnl", 0.0),
                    commission=p.get("commission", 0.0),
                    exit_price=p.get("exit_price"),
                    opened_at=p.get("opened_at", ""),
                    closed_at=p.get("closed_at", ""),
                    leverage=p.get("leverage", SCALP_DEFAULT_LEVERAGE),
                )
                self.positions.append(pos)
            except (KeyError, ValueError) as e:
                logger.warning(f"[SCALP] Pozisyon yüklenemedi: {e}")

        raw_pnl = state.get("daily_pnl", {})
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        if raw_pnl.get("date") == today:
            self.daily_pnl = DailyPnL(
                date=today,
                realized_pnl=raw_pnl.get("realized_pnl", 0.0),
                total_commission=raw_pnl.get("total_commission", 0.0),
                starting_balance=raw_pnl.get("starting_balance", SCALP_PAPER_BALANCE),
                trade_count=raw_pnl.get("trade_count", 0),
            )
        else:
            self.daily_pnl = DailyPnL(date=today, starting_balance=SCALP_PAPER_BALANCE)

        self.paper_balance = state.get("paper_balance", SCALP_PAPER_BALANCE)
        self.killed = state.get("killed", False)

        open_count = len(self.get_open_positions())
        logger.info(
            f"[SCALP] State yüklendi: {open_count} açık pozisyon, "
            f"bakiye: {self.paper_balance:.2f}, günlük PnL: {self.daily_pnl.realized_pnl:.2f}"
        )

    def save_state(self) -> None:
        """Scalp durumunu scalp_state.json'a kaydeder."""
        state = {
            "positions": [
                {
                    "position_id": p.position_id,
                    "exchange": p.exchange.value,
                    "symbol": p.symbol,
                    "side": p.side.value,
                    "entry_price": p.entry_price,
                    "amount": p.amount,
                    "stop_loss": p.stop_loss,
                    "take_profit": p.take_profit,
                    "status": p.status.value,
                    "order_id": p.order_id,
                    "pnl": p.pnl,
                    "commission": p.commission,
                    "exit_price": p.exit_price,
                    "opened_at": p.opened_at,
                    "closed_at": p.closed_at,
                    "leverage": p.leverage,
                }
                for p in self.positions
            ],
            "daily_pnl": {
                "date": self.daily_pnl.date,
                "realized_pnl": self.daily_pnl.realized_pnl,
                "total_commission": self.daily_pnl.total_commission,
                "starting_balance": self.daily_pnl.starting_balance,
                "trade_count": self.daily_pnl.trade_count,
            },
            "paper_balance": self.paper_balance,
            "killed": self.killed,
        }
        self.state_manager.save(state)

    # ── Cross Margin Hesaplamaları ────────────────────────────

    def get_total_unrealized_pnl(self, prices: dict[str, float] | None = None) -> float:
        """Tüm açık pozisyonların toplam unrealized PnL'i."""
        total = 0.0
        for pos in self.get_open_positions():
            price = prices.get(pos.symbol) if prices else None
            if price is None:
                continue
            if pos.side == Side.BUY:
                total += (price - pos.entry_price) * pos.amount
            else:
                total += (pos.entry_price - price) * pos.amount
        return total

    def get_equity(self, prices: dict[str, float] | None = None) -> float:
        """Toplam equity = bakiye + unrealized PnL (cross margin)."""
        return self.paper_balance + self.get_total_unrealized_pnl(prices)

    def get_total_maintenance_margin(self) -> float:
        """Tüm açık pozisyonların toplam maintenance margin'i."""
        total = 0.0
        for pos in self.get_open_positions():
            notional = pos.entry_price * pos.amount
            total += notional * SCALP_MAINTENANCE_RATE
        return total

    def calculate_liquidation_price(self, pos: Position) -> float | None:
        """Cross margin likidasyon fiyatı hesaplar.

        Liq fiyatı = fiyat noktası ki equity = maintenance margin olsun.
        equity = balance + unrealized_pnl
        Tek pozisyon için: balance + (price - entry) * amount = maint_margin
        """
        if pos.status != PositionStatus.OPEN:
            return None

        notional = pos.entry_price * pos.amount
        maint_margin = notional * SCALP_MAINTENANCE_RATE

        # Diğer pozisyonların unrealized PnL'ini de hesaba kat
        # (şimdilik 0 kabul — max 1 pozisyon)
        available = self.paper_balance - maint_margin

        if pos.amount <= 0:
            return None

        if pos.side == Side.BUY:
            # balance + (liq - entry) * amount = 0
            # liq = entry - balance / amount
            liq = pos.entry_price - available / pos.amount
        else:
            # balance + (entry - liq) * amount = 0
            # liq = entry + balance / amount
            liq = pos.entry_price + available / pos.amount

        return max(liq, 0.0)

    def check_liquidation(self, prices: dict[str, float]) -> list[Position]:
        """Cross margin likidasyon kontrolü.

        Equity ≤ maintenance margin → tüm pozisyonlar tasfiye.
        """
        open_positions = self.get_open_positions()
        if not open_positions:
            return []

        equity = self.get_equity(prices)
        maint_margin = self.get_total_maintenance_margin()

        if equity <= maint_margin:
            logger.critical(
                f"[SCALP] LİKİDASYON! Equity: ${equity:.2f} ≤ "
                f"Maintenance: ${maint_margin:.2f} — TÜM POZİSYONLAR TASFİYE"
            )
            liquidated = []
            for pos in open_positions:
                price = prices.get(pos.symbol)
                if price is not None:
                    self.close_position(pos.position_id, price, PositionStatus.STOPPED)
                    liquidated.append(pos)
            return liquidated

        return []

    # ── Pozisyon Yönetimi ──────────────────────────────────────

    def get_open_positions(self) -> list[Position]:
        return [p for p in self.positions if p.status == PositionStatus.OPEN]

    def can_open_position(self) -> bool:
        open_count = len(self.get_open_positions())
        if open_count >= SCALP_MAX_POSITIONS:
            logger.debug(f"[SCALP] Maks pozisyon: {open_count}/{SCALP_MAX_POSITIONS}")
            return False
        if self.paper_balance < 20.0:
            logger.warning("[SCALP] Bakiye çok düşük, reset bekleniyor")
            return False
        return True

    def get_available_balance(self) -> float:
        """Cross margin: tüm bakiye kullanılabilir (initial margin düşülür)."""
        initial_margin = 0.0
        for pos in self.get_open_positions():
            notional = pos.entry_price * pos.amount
            initial_margin += notional / pos.leverage if pos.leverage > 0 else notional
        return max(self.paper_balance - initial_margin, 0.0)

    def calculate_position_size(
        self, entry_price: float, leverage: int
    ) -> float:
        """Risk bazlı pozisyon boyutu.

        Tek trade'de maks %3 risk ($200'da $6).
        Boyut = (bakiye × risk%) / SL_mesafesi
        Kaldıraç sadece margin gereksinimini düşürür, riski artırmaz.
        """
        available = self.get_available_balance()
        if entry_price <= 0 or available <= 0:
            return 0

        # Risk bazlı: maks kayıp = bakiye × %3
        risk_amount = available * SCALP_MAX_RISK_PCT  # $200'da $6
        sl_distance = entry_price * SCALP_SL_PCT  # %0.4 SL mesafesi

        if sl_distance <= 0:
            return 0

        # Boyut = risk / SL mesafesi (kaldıraçtan bağımsız)
        size = risk_amount / sl_distance

        # Margin kontrolü: notional / leverage <= available
        notional = size * entry_price
        max_notional = available * leverage
        if notional > max_notional:
            size = max_notional / entry_price

        logger.debug(
            f"[SCALP] Pozisyon boyutu: {size:.4f} | "
            f"Risk: ${risk_amount:.2f} | Notional: ${size * entry_price:.2f} | "
            f"Margin: ${size * entry_price / leverage:.2f}"
        )
        return size

    def calculate_sl_tp(
        self, entry_price: float, is_long: bool
    ) -> tuple[float, float]:
        """Scalp SL/TP hesaplar (dar aralık)."""
        if is_long:
            sl = entry_price * (1 - SCALP_SL_PCT)
            tp = entry_price * (1 + SCALP_TP_PCT)
        else:
            sl = entry_price * (1 + SCALP_SL_PCT)
            tp = entry_price * (1 - SCALP_TP_PCT)
        return sl, tp

    def open_position(
        self,
        exchange: ExchangeId,
        symbol: str,
        side: Side,
        entry_price: float,
        amount: float,
        stop_loss: float,
        take_profit: float,
        order_id: str = "",
        leverage: int = SCALP_DEFAULT_LEVERAGE,
    ) -> Optional[Position]:
        if not self.can_open_position():
            return None

        position = Position(
            position_id=f"S-{str(uuid.uuid4())[:6]}",
            exchange=exchange,
            symbol=symbol,
            side=side,
            entry_price=entry_price,
            amount=amount,
            stop_loss=stop_loss,
            take_profit=take_profit,
            status=PositionStatus.OPEN,
            order_id=order_id,
            opened_at=datetime.now(timezone.utc).isoformat(),
            leverage=leverage,
        )
        self.positions.append(position)

        # Likidasyon fiyatı hesapla
        liq_price = self.calculate_liquidation_price(position)

        notional = entry_price * amount
        margin = notional / leverage if leverage > 0 else notional
        self.save_state()

        logger.info(
            f"[SCALP] POZİSYON AÇILDI | {position.position_id} | "
            f"{side.value} {symbol} @ {entry_price} | "
            f"Notional: ${notional:.2f} | Margin: ${margin:.2f} | "
            f"SL: {stop_loss} TP: {take_profit} | "
            f"Liq: {liq_price:.6f} | {leverage}x CROSS"
        )
        return position

    def close_position(
        self,
        position_id: str,
        exit_price: float,
        reason: PositionStatus = PositionStatus.CLOSED,
    ) -> Optional[Position]:
        position = self._find_position(position_id)
        if position is None or position.status != PositionStatus.OPEN:
            return None

        # PnL hesapla
        if position.side == Side.BUY:
            gross_pnl = (exit_price - position.entry_price) * position.amount
        else:
            gross_pnl = (position.entry_price - exit_price) * position.amount

        # Komisyon (giriş + çıkış)
        entry_notional = position.entry_price * position.amount
        exit_notional = exit_price * position.amount
        commission = (entry_notional + exit_notional) * SCALP_TAKER_FEE
        net_pnl = gross_pnl - commission

        position.exit_price = exit_price
        position.pnl = net_pnl
        position.commission = commission
        position.status = reason
        position.closed_at = datetime.now(timezone.utc).isoformat()

        # Bakiye ve günlük PnL güncelle
        self.paper_balance += net_pnl
        self.daily_pnl.realized_pnl += net_pnl
        self.daily_pnl.total_commission += commission
        self.daily_pnl.trade_count += 1

        self.save_state()

        logger.info(
            f"[SCALP] POZİSYON KAPATILDI | {position_id} | "
            f"Çıkış: {exit_price} | Brüt: {gross_pnl:+.2f} | "
            f"Komisyon: {commission:.2f} | Net: {net_pnl:+.2f} | "
            f"Neden: {reason.value} | Bakiye: ${self.paper_balance:.2f}"
        )

        self._check_kill_switch()
        return position

    def check_stop_levels(self, symbol: str, current_price: float) -> list[Position]:
        """SL/TP kontrolü."""
        triggered: list[Position] = []
        for pos in self.get_open_positions():
            if pos.symbol != symbol:
                continue
            if pos.side == Side.BUY:
                if current_price <= pos.stop_loss:
                    self.close_position(pos.position_id, current_price, PositionStatus.STOPPED)
                    triggered.append(pos)
                elif current_price >= pos.take_profit:
                    self.close_position(pos.position_id, current_price, PositionStatus.TARGET)
                    triggered.append(pos)
            else:
                if current_price >= pos.stop_loss:
                    self.close_position(pos.position_id, current_price, PositionStatus.STOPPED)
                    triggered.append(pos)
                elif current_price <= pos.take_profit:
                    self.close_position(pos.position_id, current_price, PositionStatus.TARGET)
                    triggered.append(pos)
        return triggered

    def close_all_positions(self, current_prices: dict[str, float]) -> int:
        closed = 0
        for pos in self.get_open_positions():
            price = current_prices.get(pos.symbol)
            if price is not None:
                self.close_position(pos.position_id, price, PositionStatus.STOPPED)
                closed += 1
        return closed

    def get_pnl_summary(self) -> dict:
        return {
            "date": self.daily_pnl.date,
            "realized_pnl": round(self.daily_pnl.realized_pnl, 2),
            "total_commission": round(self.daily_pnl.total_commission, 2),
            "daily_loss_pct": round(self.daily_pnl.daily_loss_pct * 100, 2),
            "trade_count": self.daily_pnl.trade_count,
            "open_positions": len(self.get_open_positions()),
            "killed": self.killed,
            "paper_balance": round(self.paper_balance, 2),
        }

    # ── Yardımcılar ────────────────────────────────────────────

    def _find_position(self, position_id: str) -> Optional[Position]:
        for p in self.positions:
            if p.position_id == position_id:
                return p
        return None

    def _check_kill_switch(self) -> None:
        """Bakiye çok düşerse otomatik $200 ile yeniden başlat."""
        if self.paper_balance < 50.0:
            logger.critical(
                f"[SCALP] BAKIYE KRİTİK: ${self.paper_balance:.2f} — "
                f"$200 ile yeniden başlatılıyor!"
            )
            self.reset_balance()

    def reset_balance(self) -> None:
        """Bakiyeyi $200'a sıfırla, pozisyonları temizle."""
        self.positions = []
        self.paper_balance = SCALP_PAPER_BALANCE
        self.killed = False
        self.daily_pnl = DailyPnL(
            date=datetime.now(timezone.utc).strftime("%Y-%m-%d"),
            starting_balance=SCALP_PAPER_BALANCE,
        )
        self.save_state()
        logger.info(
            f"[SCALP] RESET: Bakiye ${SCALP_PAPER_BALANCE:.0f}, "
            f"tüm pozisyonlar temizlendi"
        )

from __future__ import annotations

"""
risk/risk_manager.py

Katı risk yönetimi motoru.
- Kill-switch: Günlük %5 kayıpta bot durur
- Maks 3 eşzamanlı pozisyon
- SL/TP seviye izleme
- Pozisyon durum koruma (state.json)
"""

import uuid
from datetime import datetime, timezone
from typing import Optional

from loguru import logger

from core.types import ExchangeId, Side
from database.state_manager import StateManager
from risk.position_sizer import calculate_position_size, calculate_take_profit
from risk.types import DailyPnL, Position, PositionStatus

# ── Sabitler ─────────────────────────────────────────────────────
MAX_OPEN_POSITIONS: int = 1
DAILY_LOSS_LIMIT: float = -0.05  # %5 günlük kayıp limiti (negatif)
TAKER_FEE: float = 0.0005  # Binance USDT-M taker: %0.05 (giriş + çıkış = %0.1)


class RiskManager:
    """Merkezi risk yönetimi sınıfı.

    Pozisyon açma/kapatma, SL/TP izleme, kill-switch ve
    state persistence işlemlerini yönetir.

    Attributes:
        positions: Aktif pozisyonlar listesi.
        daily_pnl: Günlük PnL takibi.
        killed: Kill-switch aktif mi.
        state_manager: state.json yöneticisi.
    """

    def __init__(self, state_manager: Optional[StateManager] = None) -> None:
        self.state_manager = state_manager or StateManager()
        self.positions: list[Position] = []
        self.daily_pnl: DailyPnL = DailyPnL(
            date=datetime.now(timezone.utc).strftime("%Y-%m-%d")
        )
        self.killed: bool = False

    # ── Durum Yükleme / Kaydetme ─────────────────────────────────

    def load_state(self) -> None:
        """state.json'dan mevcut pozisyonları ve PnL verisini yükler.

        Bot yeniden başladığında açık pozisyonlara tekrar bağlanır.
        """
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
                    leverage=p.get("leverage", 1),
                )
                self.positions.append(pos)
            except (KeyError, ValueError) as e:
                logger.warning(f"Pozisyon yüklenemedi: {e}")

        raw_pnl = state.get("daily_pnl", {})
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        if raw_pnl.get("date") == today:
            self.daily_pnl = DailyPnL(
                date=today,
                realized_pnl=raw_pnl.get("realized_pnl", 0.0),
                total_commission=raw_pnl.get("total_commission", 0.0),
                starting_balance=raw_pnl.get("starting_balance", 0.0),
                trade_count=raw_pnl.get("trade_count", 0),
            )
        else:
            self.daily_pnl = DailyPnL(date=today)

        self.killed = state.get("killed", False)

        open_count = len(self.get_open_positions())
        logger.info(
            f"State yüklendi: {open_count} açık pozisyon, "
            f"günlük PnL: {self.daily_pnl.realized_pnl:.2f}"
        )

    def save_state(self) -> None:
        """Mevcut durumu state.json'a kaydeder."""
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
            "killed": self.killed,
        }
        self.state_manager.save(state)

    # ── Pozisyon Yönetimi ────────────────────────────────────────

    def get_open_positions(self) -> list[Position]:
        """Sadece açık pozisyonları döndürür.

        Returns:
            Durumu OPEN olan pozisyonların listesi.
        """
        return [p for p in self.positions if p.status == PositionStatus.OPEN]

    def can_open_position(self) -> bool:
        """Yeni pozisyon açılıp açılamayacağını kontrol eder.

        Kill-switch aktifse veya maks pozisyon sayısına ulaşılmışsa False.

        Returns:
            True ise yeni pozisyon açılabilir.
        """
        if self.killed:
            logger.warning("KILL-SWITCH AKTİF — yeni pozisyon açılamaz")
            return False

        open_count = len(self.get_open_positions())
        if open_count >= MAX_OPEN_POSITIONS:
            logger.warning(
                f"Maks pozisyon sınırı: {open_count}/{MAX_OPEN_POSITIONS}"
            )
            return False

        return True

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
        leverage: int = 1,
    ) -> Optional[Position]:
        """Yeni pozisyon açar ve state'e kaydeder.

        Args:
            exchange: Pozisyonun açıldığı borsa.
            symbol: İşlem çifti.
            side: Yön (BUY/SELL).
            entry_price: Giriş fiyatı.
            amount: Miktar.
            stop_loss: SL fiyatı.
            take_profit: TP fiyatı.
            order_id: Borsa emir kimliği.

        Returns:
            Oluşturulan Position, veya None (açılamıyorsa).
        """
        if not self.can_open_position():
            return None

        position = Position(
            position_id=str(uuid.uuid4())[:8],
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
        self.save_state()

        logger.info(
            f"POZİSYON AÇILDI | {position.position_id} | "
            f"{exchange.value} {side.value} {amount} {symbol} @ {entry_price:.2f} | "
            f"SL: {stop_loss:.2f} TP: {take_profit:.2f}"
        )
        return position

    def close_position(
        self,
        position_id: str,
        exit_price: float,
        reason: PositionStatus = PositionStatus.CLOSED,
    ) -> Optional[Position]:
        """Pozisyonu kapatır, PnL hesaplar ve state'e kaydeder.

        Args:
            position_id: Kapatılacak pozisyon kimliği.
            exit_price: Çıkış fiyatı.
            reason: Kapanış nedeni (CLOSED, STOPPED, TARGET).

        Returns:
            Kapatılan Position, veya None (bulunamazsa).
        """
        position = self._find_position(position_id)
        if position is None:
            logger.warning(f"Pozisyon bulunamadı: {position_id}")
            return None

        if position.status != PositionStatus.OPEN:
            logger.warning(f"Pozisyon zaten kapalı: {position_id}")
            return None

        # PnL hesapla
        if position.side == Side.BUY:
            gross_pnl = (exit_price - position.entry_price) * position.amount
        else:
            gross_pnl = (position.entry_price - exit_price) * position.amount

        # Komisyon: giriş + çıkış notional × taker fee
        entry_notional = position.entry_price * position.amount
        exit_notional = exit_price * position.amount
        commission = (entry_notional + exit_notional) * TAKER_FEE
        net_pnl = gross_pnl - commission

        position.exit_price = exit_price
        position.pnl = net_pnl
        position.commission = commission
        position.status = reason
        position.closed_at = datetime.now(timezone.utc).isoformat()

        # Günlük PnL güncelle (net)
        self.daily_pnl.realized_pnl += net_pnl
        self.daily_pnl.total_commission += commission
        self.daily_pnl.trade_count += 1

        self.save_state()

        logger.info(
            f"POZİSYON KAPATILDI | {position_id} | "
            f"Çıkış: {exit_price:.2f} | Brüt: {gross_pnl:+.2f} | "
            f"Komisyon: {commission:.2f} | Net: {net_pnl:+.2f} | "
            f"Neden: {reason.value}"
        )

        # Kill-switch kontrolü
        self._check_kill_switch()

        return position

    # ── SL/TP İzleme ─────────────────────────────────────────────

    def check_stop_levels(self, symbol: str, current_price: float) -> list[Position]:
        """Açık pozisyonların SL/TP seviyelerini kontrol eder.

        Args:
            symbol: İşlem çifti.
            current_price: Güncel piyasa fiyatı.

        Returns:
            SL veya TP'ye ulaşan pozisyonların listesi.
        """
        triggered: list[Position] = []

        for pos in self.get_open_positions():
            if pos.symbol != symbol:
                continue

            if pos.side == Side.BUY:
                if current_price <= pos.stop_loss:
                    self.close_position(
                        pos.position_id, current_price, PositionStatus.STOPPED
                    )
                    triggered.append(pos)
                elif current_price >= pos.take_profit:
                    self.close_position(
                        pos.position_id, current_price, PositionStatus.TARGET
                    )
                    triggered.append(pos)
            else:  # SELL (short)
                if current_price >= pos.stop_loss:
                    self.close_position(
                        pos.position_id, current_price, PositionStatus.STOPPED
                    )
                    triggered.append(pos)
                elif current_price <= pos.take_profit:
                    self.close_position(
                        pos.position_id, current_price, PositionStatus.TARGET
                    )
                    triggered.append(pos)

        return triggered

    # ── Kill-Switch ──────────────────────────────────────────────

    def _check_kill_switch(self) -> None:
        """Günlük kayıp %5'i aşarsa kill-switch'i aktifleştirir."""
        loss_pct = self.daily_pnl.daily_loss_pct
        if loss_pct <= DAILY_LOSS_LIMIT:
            self.killed = True
            self.save_state()
            logger.critical(
                f"KILL-SWITCH AKTİF! Günlük kayıp: {loss_pct:.2%} "
                f"(limit: {DAILY_LOSS_LIMIT:.2%})"
            )

    def close_all_positions(self, current_prices: dict[str, float]) -> int:
        """Tüm açık pozisyonları kapatır (acil durum).

        Args:
            current_prices: symbol → güncel fiyat eşlemesi.

        Returns:
            Kapatılan pozisyon sayısı.
        """
        closed = 0
        for pos in self.get_open_positions():
            price = current_prices.get(pos.symbol)
            if price is None:
                logger.warning(f"Fiyat bulunamadı: {pos.symbol} — atlaniyor")
                continue
            self.close_position(pos.position_id, price, PositionStatus.STOPPED)
            closed += 1

        logger.warning(f"ACİL KAPANIŞ: {closed} pozisyon kapatıldı")
        return closed

    def set_daily_starting_balance(self, balance: float) -> None:
        """Günün başlangıç bakiyesini ayarlar.

        Kill-switch yüzde hesabı için gereklidir.

        Args:
            balance: Başlangıç bakiyesi (USDT).
        """
        self.daily_pnl.starting_balance = balance
        self.save_state()
        logger.info(f"Günlük başlangıç bakiyesi: {balance:.2f} USDT")

    def reset_daily(self, new_balance: float) -> None:
        """Yeni gün için PnL ve kill-switch'i sıfırlar.

        Args:
            new_balance: Yeni günün başlangıç bakiyesi.
        """
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        self.daily_pnl = DailyPnL(date=today, starting_balance=new_balance)
        self.killed = False
        self.save_state()
        logger.info(f"Günlük sıfırlama: {today}, bakiye: {new_balance:.2f}")

    # ── Yardımcılar ──────────────────────────────────────────────

    def _find_position(self, position_id: str) -> Optional[Position]:
        """Pozisyon kimliğine göre arama yapar.

        Args:
            position_id: Aranan pozisyon kimliği.

        Returns:
            Bulunan Position veya None.
        """
        for p in self.positions:
            if p.position_id == position_id:
                return p
        return None

    def get_pnl_summary(self) -> dict:
        """Günlük PnL özeti — status.json exportu için.

        Returns:
            Günlük PnL verisi.
        """
        return {
            "date": self.daily_pnl.date,
            "realized_pnl": round(self.daily_pnl.realized_pnl, 2),
            "total_commission": round(self.daily_pnl.total_commission, 2),
            "daily_loss_pct": round(self.daily_pnl.daily_loss_pct * 100, 2),
            "trade_count": self.daily_pnl.trade_count,
            "open_positions": len(self.get_open_positions()),
            "killed": self.killed,
        }

from __future__ import annotations

"""
scalp/engine.py

Bağımsız scalp trading motoru.
Normal TradingEngine ile paylaşılan tek şey ExchangeManager'dır
(aynı WebSocket bağlantılarını kullanır, gereksiz yeniden bağlanma olmaz).

Farklar:
  - 1m timeframe (hızlı giriş-çıkış)
  - Yüksek kaldıraç (20x varsayılan)
  - Dar SL/TP (%0.3 / %0.6)
  - Hızlı döngü (20 saniye)
  - Ayrı bakiye ve state dosyası
"""

import asyncio
import time
from typing import Optional

from loguru import logger

from core.exchange_manager import ExchangeManager
from core.types import ExchangeId, Side
from risk.types import PositionStatus
from scalp.risk_manager import (
    ScalpRiskManager,
    SCALP_DEFAULT_LEVERAGE,
    SCALP_LEVERAGE_TIERS,
)
from scalp.strategies import (
    ScalpConsensus,
    ScalpSignal,
    build_scalp_strategies,
)
from risk.trade_memory import TradeMemory

# ── Sabitler ──────────────────────────────────────────────────────
SCALP_LOOP_INTERVAL: float = 15.0  # 15 saniyede bir analiz (5m mumlar)
SCALP_TIMEFRAME: str = "5m"  # 5 dakikalık mumlar
SCALP_CANDLE_LIMIT: int = 50  # Son 50 mum yeterli
SCALP_SL_TP_CHECK_INTERVAL: float = 1.0  # SL/TP kontrolü 1 saniyede bir (hızlı)


class ScalpEngine:
    """Bağımsız scalp trading motoru.

    Normal engine'den tamamen ayrı çalışır.
    Sadece ExchangeManager paylaşılır (aynı WebSocket bağlantıları).

    Attributes:
        exchange_manager: Paylaşılan borsa bağlantı yöneticisi.
        risk_manager: Scalp'a özel risk yöneticisi.
        consensus: Scalp strateji consensus motoru.
        symbols: Takip edilen semboller.
    """

    def __init__(
        self,
        exchange_manager: ExchangeManager,
        symbols: Optional[set[str]] = None,
        leverage: int = SCALP_DEFAULT_LEVERAGE,
    ) -> None:
        self.exchange_manager = exchange_manager
        self.primary_exchange = ExchangeId.BINANCE
        self.risk_manager = ScalpRiskManager()
        self.symbols: set[str] = symbols or set()
        self.leverage = leverage

        # Stratejiler
        self._strategies, self.consensus = build_scalp_strategies()

        # Durum
        self._running = asyncio.Event()
        self._analysis_cache: dict[str, dict] = {}
        self.auto_trade: bool = True

        # Shadow tracking — SL'den kapanan coinleri takip et (TP'ye gelir miydi?)
        self._shadow_positions: list[dict] = []

        # Cooldown — aynı coinde 3 dakika bekleme
        self._coin_cooldown: dict[str, float] = {}
        self.COIN_COOLDOWN_SECONDS: int = 180  # 3 dakika (scalp daha hızlı)

        # Trade hafızası — hatalardan öğrenme
        self.trade_memory = TradeMemory()

    async def start(self) -> None:
        """Scalp motorunu başlatır."""
        logger.info("[SCALP] Motor başlatılıyor...")

        # State yükle
        self.risk_manager.load_state()

        # Exchange_manager'ın hazır olmasını bekle (normal engine initialize eder)
        for _ in range(30):
            if self.exchange_manager.exchanges:
                break
            await asyncio.sleep(1.0)

        # Tickers dolana kadar bekle (normal engine ticker'ları başlatır)
        logger.info("[SCALP] Ticker verisi bekleniyor...")
        for _ in range(60):
            if len(self.exchange_manager.tickers) >= 5:
                break
            await asyncio.sleep(1.0)
        await asyncio.sleep(3.0)

        # Ticker'lardan coinleri al (normal engine zaten watch ediyor)
        if len(self.symbols) <= 2:
            for (ex_id, symbol) in self.exchange_manager.tickers:
                if ex_id == self.primary_exchange and ":USDT" in symbol:
                    self.symbols.add(symbol)

        # Ek volatil coinleri Binance'ten çek (top 75 hacim — cooldown ile çok coin lazım)
        await self._load_extra_volatile_coins(75)

        # Kaldıraç ayarla
        for symbol in self.symbols:
            try:
                await self.exchange_manager.set_leverage(
                    self.primary_exchange, symbol, self.leverage
                )
            except Exception as e:
                logger.debug(f"[SCALP] Kaldıraç ayarı: {symbol} — {e}")

        self._running.set()

        logger.info(
            f"[SCALP] Motor çalışıyor | "
            f"{len(self.symbols)} coin | {self.leverage}x kaldıraç | "
            f"Bakiye: ${self.risk_manager.paper_balance:.2f}"
        )

        # Task'ları başlat — ölürse yeniden başlat
        max_restarts = 20
        restart_count = 0

        while self._running.is_set() and restart_count < max_restarts:
            tasks = [
                asyncio.create_task(self._strategy_loop(), name="scalp_strategy"),
                asyncio.create_task(self._sl_tp_loop(), name="scalp_sl_tp"),
            ]

            try:
                results = await asyncio.gather(*tasks, return_exceptions=True)
                for i, r in enumerate(results):
                    if isinstance(r, Exception):
                        logger.error(f"[SCALP] Task hatası: {r}")
            except asyncio.CancelledError:
                break

            if not self._running.is_set():
                break

            restart_count += 1
            logger.warning(
                f"[SCALP] Task'lar durdu, yeniden başlatılıyor... "
                f"({restart_count}/{max_restarts})"
            )
            self.risk_manager.save_state()
            await asyncio.sleep(3.0)

        self.risk_manager.save_state()
        logger.info("[SCALP] Motor durduruldu.")

    async def _load_extra_volatile_coins(self, limit: int = 50) -> None:
        """Binance'ten en yüksek hacimli coinleri çekip volatil olanları ekler."""
        try:
            coins = await self.exchange_manager.fetch_top_volume_symbols(
                self.primary_exchange, quote="USDT", limit=limit,
            )
            added = 0
            for coin in coins:
                symbol = coin["symbol"]
                if ":" not in symbol:
                    symbol = symbol + ":USDT"
                if symbol not in self.symbols:
                    self.symbols.add(symbol)
                    # Ticker watcher başlat
                    try:
                        import asyncio
                        asyncio.create_task(
                            self.exchange_manager.watch_ticker(
                                self.primary_exchange, symbol
                            ),
                            name=f"scalp_ticker_{symbol}",
                        )
                    except Exception:
                        pass
                    added += 1
            logger.info(f"[SCALP] {added} ek coin eklendi (toplam: {len(self.symbols)})")
        except Exception as e:
            logger.warning(f"[SCALP] Ek coin yüklenemedi: {e}")

    async def stop(self) -> None:
        """Scalp motorunu durdurur."""
        self._running.clear()
        self.risk_manager.save_state()

    # ── Strateji Döngüsü ──────────────────────────────────────────

    async def _strategy_loop(self) -> None:
        """Ana scalp strateji döngüsü (20s aralık)."""
        await asyncio.sleep(3.0)  # İlk ticker verisi bekle

        while self._running.is_set():
            try:
                await asyncio.wait_for(
                    self._evaluate_all(),
                    timeout=120.0,
                )
            except asyncio.TimeoutError:
                logger.warning("[SCALP] Analiz zaman aşımı (120s)")
            except Exception as e:
                logger.error(f"[SCALP] Strateji hatası: {e}", exc_info=True)

            await asyncio.sleep(SCALP_LOOP_INTERVAL)

    async def _evaluate_all(self) -> None:
        """Tüm scalp sembollerini paralel analiz et."""

        async def _safe_eval(symbol: str):
            try:
                return await self._evaluate_symbol(symbol)
            except Exception as e:
                logger.error(f"[SCALP] Analiz hatası ({symbol}): {e}")
                return None

        symbols_list = list(self.symbols)
        results = await asyncio.gather(
            *[_safe_eval(s) for s in symbols_list]
        )
        candidates = [r for r in results if r is not None]

        analyzed = sum(1 for r in results if r is not None or True)  # tüm analiz edilen
        logger.info(
            f"[SCALP] Analiz: {len(symbols_list)} coin → "
            f"{len(candidates)} sinyal bulundu"
        )

        if not candidates:
            return

        # En güçlü sinyali seç
        candidates.sort(key=lambda c: c[2], reverse=True)
        best = candidates[0]
        symbol, signal, score, entry_price = best

        # Dinamik kaldıraç — sinyal gücüne göre
        leverage = SCALP_DEFAULT_LEVERAGE
        for min_score, lev in SCALP_LEVERAGE_TIERS:
            if score >= min_score:
                leverage = lev
                break

        logger.info(
            f"[SCALP] 🎯 EN İYİ: {signal.value} {symbol} "
            f"(skor: {score:.2f}) → {leverage}x"
        )

        if not self.auto_trade:
            return

        if not self.risk_manager.can_open_position():
            return

        # Cooldown kontrolü — son işlemden bekleme süresi
        cooldown_until = self._coin_cooldown.get(symbol, 0)
        if time.time() < cooldown_until:
            remaining = int(cooldown_until - time.time())
            logger.debug(f"[SCALP] ⏳ COOLDOWN {symbol}: {remaining}s kaldı")
            return

        # ── TradeMemory tavsiyesi ──
        advice = self.trade_memory.get_advice(symbol)
        if advice.should_skip:
            logger.warning(f"[SCALP] 🧠 HAFIZA: {symbol} atlanıyor — {advice.skip_reason}")
            return
        if advice.avoid_side:
            trade_side = "buy" if signal == ScalpSignal.LONG else "sell"
            if advice.avoid_side == trade_side:
                logger.info(f"[SCALP] 🧠 HAFIZA: {symbol} {trade_side} yönü önerilmiyor — {advice.note}")
                return

        # Aynı coinde zaten açık pozisyon var mı?
        existing = [
            p for p in self.risk_manager.get_open_positions()
            if p.symbol == symbol
        ]
        if existing:
            logger.debug(f"[SCALP] {symbol} zaten açık pozisyon var — atlanıyor")
            return

        # Kaldıraç ve boyut ayarı (hafıza tavsiyesi)
        if advice.leverage_cap < leverage:
            logger.info(f"[SCALP] 🧠 HAFIZA: {symbol} kaldıraç {leverage}x → {advice.leverage_cap}x")
            leverage = advice.leverage_cap

        await self._open_scalp_trade(symbol, signal, entry_price, leverage, advice.size_multiplier)

    async def _evaluate_symbol(
        self, symbol: str
    ) -> Optional[tuple[str, ScalpSignal, float, float]]:
        """Tek sembol için scalp analizi."""
        exchange = self.exchange_manager.exchanges.get(self.primary_exchange)
        if exchange is None:
            return None

        try:
            candles = await asyncio.wait_for(
                exchange.fetch_ohlcv(symbol, SCALP_TIMEFRAME, limit=SCALP_CANDLE_LIMIT),
                timeout=5.0,
            )
        except (asyncio.TimeoutError, Exception):
            return None

        if not candles or len(candles) < 20:
            return None

        candle_dicts = [
            {
                "timestamp": c[0],
                "open": c[1],
                "high": c[2],
                "low": c[3],
                "close": c[4],
                "volume": c[5],
            }
            for c in candles
        ]

        # Volatilite filtresi — son 15 mumun ATR/fiyat oranı %0.15'ten düşükse atla
        recent = candle_dicts[-15:]
        atr_sum = sum(c["high"] - c["low"] for c in recent)
        avg_atr = atr_sum / len(recent)
        last_price = recent[-1]["close"]
        vol_pct = (avg_atr / last_price * 100) if last_price > 0 else 0

        if vol_pct < 0.30:
            return None  # düşük volatilite, 5m scalp için uygun değil

        # Consensus çalıştır
        result = self.consensus.evaluate(candle_dicts)

        # Cache güncelle (dashboard için)
        ticker = self.exchange_manager.tickers.get(
            (self.primary_exchange, symbol)
        )
        price = ticker.last if ticker else candle_dicts[-1]["close"]

        self._analysis_cache[symbol] = {
            "symbol": symbol,
            "price": price,
            "signal": result.signal.value,
            "long_score": result.long_score,
            "short_score": result.short_score,
            "strategies": [
                {
                    "name": v.name,
                    "signal": v.signal.value,
                    "confidence": v.confidence,
                    "score": v.score,
                }
                for v in result.votes
            ],
            "timestamp": int(time.time() * 1000),
        }

        if result.signal == ScalpSignal.HOLD:
            return None

        score = max(result.long_score, result.short_score)
        entry = result.best_entry or price

        return (symbol, result.signal, score, entry)

    async def _open_scalp_trade(
        self, symbol: str, signal: ScalpSignal, entry_price: float,
        leverage: int = SCALP_DEFAULT_LEVERAGE,
        size_multiplier: float = 1.0,
    ) -> None:
        """Scalp pozisyonu açar (dinamik kaldıraç)."""
        is_long = signal == ScalpSignal.LONG
        side = Side.BUY if is_long else Side.SELL

        # Pozisyon boyutu
        size = self.risk_manager.calculate_position_size(entry_price, leverage)
        if size_multiplier < 1.0:
            old_size = size
            size *= size_multiplier
            logger.info(f"[SCALP] 🧠 HAFIZA: {symbol} boyut {old_size:.4f} → {size:.4f} (×{size_multiplier})")
        if size <= 0:
            logger.warning(f"[SCALP] Yetersiz bakiye — {symbol} atlanıyor")
            return

        # SL/TP
        sl, tp = self.risk_manager.calculate_sl_tp(entry_price, is_long)

        # Paper order
        order_id = f"SCALP-{int(time.time() * 1000) % 1000000:06d}"

        position = self.risk_manager.open_position(
            exchange=self.primary_exchange,
            symbol=symbol,
            side=side,
            entry_price=entry_price,
            amount=size,
            stop_loss=sl,
            take_profit=tp,
            order_id=order_id,
            leverage=leverage,
        )

        if position:
            logger.info(
                f"[SCALP] ✅ {signal.value} {symbol} | "
                f"Giriş: {entry_price} | SL: {sl} | TP: {tp} | "
                f"Boyut: {size} | {leverage}x"
            )

    # ── SL/TP İzleme ──────────────────────────────────────────────

    async def _sl_tp_loop(self) -> None:
        """Scalp pozisyonları için SL/TP + trailing + zaman limiti + shadow tracking."""
        from datetime import datetime, timezone
        from scalp.risk_manager import (
            SCALP_TRAILING_TRIGGER,
            SCALP_TRAILING_DISTANCE,
            SCALP_MAX_HOLD_SECONDS,
        )
        from risk.types import PositionStatus

        while self._running.is_set():
            now = datetime.now(timezone.utc)

            # Açık pozisyonları kopyala (iterate sırasında değişebilir)
            open_positions = list(self.risk_manager.get_open_positions())

            for pos in open_positions:
                ticker = self.exchange_manager.tickers.get(
                    (self.primary_exchange, pos.symbol)
                )
                if ticker is None:
                    continue

                current_price = ticker.last
                was_open = pos.status == PositionStatus.OPEN

                # 1) Zaman limiti — 3 dakikadan fazla açık kalırsa kapat
                if pos.opened_at:
                    try:
                        opened = datetime.fromisoformat(pos.opened_at)
                        elapsed = (now - opened).total_seconds()
                        if elapsed >= SCALP_MAX_HOLD_SECONDS:
                            logger.info(
                                f"[SCALP] ZAMAN LİMİTİ: {pos.symbol} "
                                f"{elapsed:.0f}s > {SCALP_MAX_HOLD_SECONDS}s — kapatılıyor"
                            )
                            self.risk_manager.close_position(
                                pos.position_id, current_price, PositionStatus.CLOSED
                            )
                            continue
                    except (ValueError, TypeError):
                        pass

                # 2) Trailing stop — kârı takip eden SL
                #    %0.3 kâra geçince trailing başlar
                #    SL, fiyatın %0.2 gerisinden takip eder
                #    Fiyat yükseldikçe SL de yükselir, asla geri gelmez
                if pos.side.value == "buy":
                    profit_pct = (current_price - pos.entry_price) / pos.entry_price
                    if profit_pct >= SCALP_TRAILING_TRIGGER:
                        # Trailing SL = mevcut fiyatın %0.2 altı
                        new_sl = current_price * (1 - SCALP_TRAILING_DISTANCE)
                        # SL sadece yukarı gider, asla aşağı inmez
                        if new_sl > pos.stop_loss:
                            old_sl = pos.stop_loss
                            pos.stop_loss = new_sl
                            locked_profit_pct = (new_sl - pos.entry_price) / pos.entry_price * 100
                            logger.info(
                                f"[SCALP] TRAILING: {pos.symbol} SL {old_sl:.6f} → {new_sl:.6f} "
                                f"(kâr: +{profit_pct*100:.2f}%, kilitli: +{locked_profit_pct:.2f}%)"
                            )
                            self.risk_manager.save_state()
                else:
                    profit_pct = (pos.entry_price - current_price) / pos.entry_price
                    if profit_pct >= SCALP_TRAILING_TRIGGER:
                        # Trailing SL = mevcut fiyatın %0.2 üstü
                        new_sl = current_price * (1 + SCALP_TRAILING_DISTANCE)
                        # SL sadece aşağı gider, asla yukarı çıkmaz
                        if new_sl < pos.stop_loss:
                            old_sl = pos.stop_loss
                            pos.stop_loss = new_sl
                            locked_profit_pct = (pos.entry_price - new_sl) / pos.entry_price * 100
                            logger.info(
                                f"[SCALP] TRAILING: {pos.symbol} SL {old_sl:.6f} → {new_sl:.6f} "
                                f"(kâr: +{profit_pct*100:.2f}%, kilitli: +{locked_profit_pct:.2f}%)"
                            )
                            self.risk_manager.save_state()

                # 3) Normal SL/TP kontrolü
                triggered = self.risk_manager.check_stop_levels(pos.symbol, current_price)

                # 4) Cooldown + TradeMemory + Shadow tracking
                for t_pos in triggered:
                    # TradeMemory'ye kaydet
                    was_sl = t_pos.status == PositionStatus.STOPPED
                    was_tp = t_pos.status == PositionStatus.CLOSED
                    self.trade_memory.record_trade(
                        symbol=t_pos.symbol,
                        pnl=t_pos.pnl,
                        commission=t_pos.commission,
                        was_sl=was_sl,
                        was_tp=was_tp,
                        side=t_pos.side.value,
                    )

                    # Cooldown: base + hafıza tavsiyesi
                    mem_advice = self.trade_memory.get_advice(t_pos.symbol)
                    total_cooldown = self.COIN_COOLDOWN_SECONDS + mem_advice.extra_cooldown
                    self._coin_cooldown[t_pos.symbol] = time.time() + total_cooldown
                    logger.info(
                        f"[SCALP] ⏳ Cooldown: {t_pos.symbol} → {total_cooldown}s | "
                        f"PnL: {t_pos.pnl:+.2f}"
                    )

                    if t_pos.status == PositionStatus.STOPPED and was_open:
                        self._shadow_positions.append({
                            "symbol": t_pos.symbol,
                            "side": t_pos.side.value,
                            "entry_price": t_pos.entry_price,
                            "take_profit": t_pos.take_profit,
                            "sl_exit_price": t_pos.exit_price,
                            "sl_time": now.isoformat(),
                            "would_tp": False,
                            "tp_reached_at": None,
                            "max_favorable": t_pos.exit_price,
                        })
                        logger.info(
                            f"[SCALP] 👁️ SHADOW: {t_pos.symbol} SL tetiklendi, "
                            f"TP {t_pos.take_profit} takibe alındı"
                        )

            # 5) Shadow pozisyonları kontrol et (TP'ye gelir miydi?)
            active_shadows = []
            for shadow in self._shadow_positions:
                if shadow["would_tp"]:
                    continue  # zaten sonuçlandı

                ticker = self.exchange_manager.tickers.get(
                    (self.primary_exchange, shadow["symbol"])
                )
                if ticker is None:
                    active_shadows.append(shadow)
                    continue

                price = ticker.last
                tp = shadow["take_profit"]

                # Max favorable fiyatı güncelle
                if shadow["side"] == "buy":
                    if price > shadow["max_favorable"]:
                        shadow["max_favorable"] = price
                    if price >= tp:
                        shadow["would_tp"] = True
                        shadow["tp_reached_at"] = now.isoformat()
                        logger.warning(
                            f"[SCALP] 👁️ SHADOW SONUÇ: {shadow['symbol']} "
                            f"SL'den çıktık ama fiyat TP'ye ULAŞTI! "
                            f"SL çıkış: {shadow['sl_exit_price']} → "
                            f"TP: {tp} | Maks: {shadow['max_favorable']}"
                        )
                else:  # sell
                    if price < shadow["max_favorable"]:
                        shadow["max_favorable"] = price
                    if price <= tp:
                        shadow["would_tp"] = True
                        shadow["tp_reached_at"] = now.isoformat()
                        logger.warning(
                            f"[SCALP] 👁️ SHADOW SONUÇ: {shadow['symbol']} "
                            f"SL'den çıktık ama fiyat TP'ye ULAŞTI! "
                            f"SL çıkış: {shadow['sl_exit_price']} → "
                            f"TP: {tp} | Maks: {shadow['max_favorable']}"
                        )

                # 5 dakikadan eski shadow'ları temizle
                try:
                    sl_time = datetime.fromisoformat(shadow["sl_time"])
                    if (now - sl_time).total_seconds() > 300:
                        if not shadow["would_tp"]:
                            logger.info(
                                f"[SCALP] 👁️ SHADOW SONUÇ: {shadow['symbol']} "
                                f"5dk geçti, TP'ye ULAŞMADI. "
                                f"SL doğru karardı. Maks: {shadow['max_favorable']}"
                            )
                        continue  # temizle
                except (ValueError, TypeError):
                    continue

                active_shadows.append(shadow)

            self._shadow_positions = active_shadows

            # 6) Cross margin likidasyon kontrolü
            prices = {}
            for pos in self.risk_manager.get_open_positions():
                ticker = self.exchange_manager.tickers.get(
                    (self.primary_exchange, pos.symbol)
                )
                if ticker:
                    prices[pos.symbol] = ticker.last
            if prices:
                self.risk_manager.check_liquidation(prices)

            await asyncio.sleep(SCALP_SL_TP_CHECK_INTERVAL)

    # ── Dashboard Verileri ─────────────────────────────────────────

    def _calc_unrealized_pnl(self, pos) -> float:
        """Açık pozisyon için anlık PnL hesaplar."""
        ticker = self.exchange_manager.tickers.get(
            (self.primary_exchange, pos.symbol)
        )
        if ticker is None:
            return 0.0
        current = ticker.last
        if pos.side.value == "buy":
            return (current - pos.entry_price) * pos.amount
        else:
            return (pos.entry_price - current) * pos.amount

    def get_status(self) -> dict:
        """Scalp dashboard için durum verisi."""
        open_positions = []
        total_unrealized = 0.0
        for p in self.risk_manager.get_open_positions():
            upnl = self._calc_unrealized_pnl(p)
            total_unrealized += upnl
            ticker = self.exchange_manager.tickers.get(
                (self.primary_exchange, p.symbol)
            )
            current_price = ticker.last if ticker else p.entry_price
            liq_price = self.risk_manager.calculate_liquidation_price(p)
            open_positions.append({
                "id": p.position_id,
                "symbol": p.symbol,
                "side": p.side.value,
                "entry_price": p.entry_price,
                "current_price": current_price,
                "amount": p.amount,
                "stop_loss": p.stop_loss,
                "take_profit": p.take_profit,
                "leverage": p.leverage,
                "opened_at": p.opened_at,
                "notional": round(p.entry_price * p.amount, 2),
                "margin": round(
                    p.entry_price * p.amount / p.leverage, 2
                ) if p.leverage > 0 else 0,
                "unrealized_pnl": round(upnl, 4),
                "liq_price": round(liq_price, 8) if liq_price else None,
            })

        pnl_summary = self.risk_manager.get_pnl_summary()
        pnl_summary["unrealized_pnl"] = round(total_unrealized, 4)

        return {
            "pnl": pnl_summary,
            "open_positions": open_positions,
            "analyses": self._analysis_cache,
            "auto_trade": self.auto_trade,
            "leverage": self.leverage,
            "symbols": list(self.symbols),
            "shadow_positions": self._shadow_positions,
            "config": {
                "leverage": self.leverage,
                "timeframe": SCALP_TIMEFRAME,
                "loop_interval": SCALP_LOOP_INTERVAL,
                "max_positions": 5,
            },
        }

    def get_recent_trades(self, count: int = 20) -> list[dict]:
        """Son scalp işlemleri."""
        closed = [
            p for p in self.risk_manager.positions
            if p.status != PositionStatus.OPEN
        ]
        recent = closed[-count:]
        return [
            {
                "id": p.position_id,
                "symbol": p.symbol,
                "side": p.side.value,
                "entry_price": p.entry_price,
                "exit_price": p.exit_price,
                "pnl": round(p.pnl, 2),
                "commission": round(p.commission, 2),
                "status": p.status.value,
                "opened_at": p.opened_at,
                "closed_at": p.closed_at,
                "leverage": p.leverage,
            }
            for p in recent
        ]

    def get_stats(self) -> dict:
        """Scalp istatistikleri."""
        closed = [
            p for p in self.risk_manager.positions
            if p.status != PositionStatus.OPEN
        ]
        if not closed:
            return {
                "total_trades": 0, "wins": 0, "losses": 0,
                "win_rate": 0.0, "total_pnl": 0.0,
                "avg_win": 0.0, "avg_loss": 0.0,
                "profit_factor": 0.0,
            }

        wins = [p for p in closed if p.pnl > 0]
        losses = [p for p in closed if p.pnl <= 0]
        total_win = sum(p.pnl for p in wins)
        total_loss = abs(sum(p.pnl for p in losses))

        return {
            "total_trades": len(closed),
            "wins": len(wins),
            "losses": len(losses),
            "win_rate": round(len(wins) / len(closed) * 100, 1),
            "total_pnl": round(sum(p.pnl for p in closed), 2),
            "avg_win": round(total_win / len(wins), 2) if wins else 0.0,
            "avg_loss": round(-total_loss / len(losses), 2) if losses else 0.0,
            "profit_factor": round(total_win / total_loss, 2) if total_loss > 0 else 999.99,
        }

    # ── Sembol Yönetimi ────────────────────────────────────────────

    def add_symbol(self, symbol: str) -> bool:
        if symbol in self.symbols:
            return False
        self.symbols.add(symbol)
        return True

    def remove_symbol(self, symbol: str) -> bool:
        if symbol not in self.symbols or len(self.symbols) <= 1:
            return False
        self.symbols.discard(symbol)
        return True

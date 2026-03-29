from __future__ import annotations

"""
core/engine.py

Ana ticaret motoru — event loop.
ExchangeManager, RiskManager ve strateji sınıflarını birleştirerek
otonom ticaret döngüsünü çalıştırır.

Akış:
  1. Borsalara bağlan, bakiye al, state yükle
  2. Ticker + orderbook verisi dinle
  3. Stratejileri çalıştır, sinyal üret
  4. Çapraz borsa spread + OBI doğrulaması
  5. Risk kontrolü (pozisyon boyutu, maks pozisyon, kill-switch)
  6. Emir gönder, SL/TP izle
  7. Dashboard verisini güncelle
"""

import asyncio
import time
from typing import Optional

from loguru import logger

from core.exchange_manager import ExchangeManager, OBI_MIN_RATIO
from core.types import ExchangeId, Side
from database.state_manager import StateManager
from risk.position_sizer import (
    calculate_auto_leverage,
    calculate_position_size,
    calculate_stop_loss,
    calculate_take_profit,
)
from risk.risk_manager import MAX_OPEN_POSITIONS, RiskManager
from risk.trade_memory import TradeMemory
from risk.types import PositionStatus
from strategies.base import BaseStrategy, Signal, StrategyResult
from strategies.consensus import ConsensusEngine
from utils.logger import decision_log

# ── Sabitler ─────────────────────────────────────────────────────
DEFAULT_SYMBOL: str = "BTC/USDT"
STRATEGY_LOOP_INTERVAL: float = 5.0  # saniye
CANDLE_FETCH_LIMIT: int = 150
STATUS_EXPORT_INTERVAL: float = 5.0  # saniye

# ── Timeframe Eşlemeleri ────────────────────────────────────────
# Analiz TF → bir üst timeframe (HTF trend filtresi için)
HTF_MAP: dict[str, str] = {
    "1m": "15m",
    "5m": "1h",
    "15m": "4h",
    "1h": "4h",
}


class TradingEngine:
    """Ana ticaret motoru.

    Tüm alt sistemleri (borsa, risk, strateji) koordine eder
    ve asenkron event loop içinde çalıştırır.

    Multi-symbol, futures ve spot desteği vardır.

    Attributes:
        symbol: Varsayılan (ilk) işlem çifti.
        symbols: Aktif sembol listesi.
        exchange_manager: Borsa bağlantı yöneticisi.
        risk_manager: Risk kontrol yöneticisi.
        strategies: Aktif strateji listesi.
        primary_exchange: Emir göndermek için kullanılan ana borsa.
        market_type: "spot" veya "future".
        leverage: Kaldıraç oranı (futures için).
    """

    def __init__(
        self,
        symbol: str = DEFAULT_SYMBOL,
        strategies: Optional[list[BaseStrategy]] = None,
        primary_exchange: ExchangeId = ExchangeId.BINANCE,
        consensus_engine: Optional[ConsensusEngine] = None,
        market_type: str = "future",
        leverage: int = 5,
        analysis_timeframe: str = "5m",
        entry_timeframe: str = "1m",
        auto_leverage: bool = True,
        max_leverage: int = 20,
    ) -> None:
        if market_type != "future":
            raise ValueError("Sadece futures işlem desteklenir. market_type='future' olmalı.")

        self.symbol = symbol
        self.symbols: list[str] = [symbol]
        self.primary_exchange = primary_exchange
        self.market_type = market_type
        self.leverage = leverage
        self.analysis_timeframe = analysis_timeframe
        self.entry_timeframe = entry_timeframe
        self.auto_leverage = auto_leverage
        self.max_leverage = max_leverage
        self.auto_trade = True  # Otomatik al/sat aktif

        self.exchange_manager = ExchangeManager(
            market_type=market_type,
            leverage=leverage,
        )
        self.risk_manager = RiskManager(StateManager())
        self.strategies: list[BaseStrategy] = strategies or []

        # Consensus motoru — varsa tek sinyal üretir, yoksa eski davranış
        self.consensus = consensus_engine

        self._running = asyncio.Event()
        self._status_data: dict = {}
        self._ticker_tasks: dict[str, asyncio.Task] = {}
        self._analysis_cache: dict[str, dict] = {}  # Strateji sonuçları cache
        self._coin_cooldown: dict[str, float] = {}  # symbol → cooldown bitiş zamanı
        self.COIN_COOLDOWN_SECONDS: int = 300  # 5 dakika cooldown
        self.trade_memory = TradeMemory()  # işlem hafızası — hatalardan öğrenir

    # ── Sembol Yönetimi ────────────────────────────────────────

    def add_symbol(self, symbol: str) -> bool:
        """Aktif sembol listesine yeni sembol ekler.

        Args:
            symbol: Eklenecek sembol (örn. "ETH/USDT:USDT").

        Returns:
            True ise eklendi, False ise zaten vardı.
        """
        if symbol in self.symbols:
            return False
        self.symbols.append(symbol)
        # Çalışıyorsa ticker watcher başlat
        # Futures modda sadece Binance (Coinbase futures desteklemiyor)
        if self._running.is_set():
            ticker_exchanges = (
                [self.primary_exchange]
                if self.market_type == "future"
                else list(self.exchange_manager.exchanges.keys())
            )
            for ex_id in ticker_exchanges:
                if ex_id not in self.exchange_manager.exchanges:
                    continue
                task = asyncio.create_task(
                    self.exchange_manager.watch_ticker(ex_id, symbol),
                    name=f"ticker_{ex_id.value}_{symbol}",
                )
                self._ticker_tasks[f"{ex_id.value}_{symbol}"] = task
        logger.info(f"Sembol eklendi: {symbol}")
        return True

    def remove_symbol(self, symbol: str) -> bool:
        """Aktif sembol listesinden sembol çıkarır.

        Args:
            symbol: Çıkarılacak sembol.

        Returns:
            True ise çıkarıldı, False ise bulunamadı.
        """
        if symbol not in self.symbols or len(self.symbols) <= 1:
            return False
        self.symbols.remove(symbol)
        # Ticker task'larını iptal et
        for ex_id in self.exchange_manager.exchanges:
            key = f"{ex_id.value}_{symbol}"
            task = self._ticker_tasks.pop(key, None)
            if task and not task.done():
                task.cancel()
        logger.info(f"Sembol çıkarıldı: {symbol}")
        return True

    async def auto_load_top_coins(self, limit: int = 10) -> list[str]:
        """Hacmi en yüksek coinleri otomatik yükler.

        Args:
            limit: Yüklenecek coin sayısı.

        Returns:
            Eklenen sembol listesi.
        """
        try:
            coins = await self.exchange_manager.fetch_top_volume_symbols(
                self.primary_exchange, quote="USDT", limit=limit,
            )
            added = []
            for coin in coins:
                symbol = coin["symbol"]
                # Futures sembol formatı: BTC/USDT → BTC/USDT:USDT
                if self.market_type == "future" and ":" not in symbol:
                    symbol = symbol + ":USDT"
                if self.add_symbol(symbol):
                    # Futures ayarları
                    try:
                        await self.exchange_manager.set_leverage(
                            self.primary_exchange, symbol, self.leverage
                        )
                        await self.exchange_manager.set_margin_mode(
                            self.primary_exchange, symbol, "isolated"
                        )
                    except Exception as e:
                        logger.warning(f"Futures ayarı ({symbol}): {e}")
                    added.append(symbol)
            logger.info(f"Top {limit} coin yüklendi: {added}")
            return added
        except Exception as e:
            logger.error(f"Top coin yükleme hatası: {e}")
            return []

    def get_config(self) -> dict:
        """Mevcut motor yapılandırmasını döndürür."""
        return {
            "symbols": list(self.symbols),
            "market_type": self.market_type,
            "leverage": self.leverage,
            "primary_exchange": self.primary_exchange.value,
            "running": self._running.is_set(),
            "strategy_count": len(self.strategies),
            "consensus_enabled": self.consensus is not None,
            "analysis_timeframe": self.analysis_timeframe,
            "entry_timeframe": self.entry_timeframe,
            "auto_leverage": self.auto_leverage,
            "max_leverage": self.max_leverage,
            "auto_trade": self.auto_trade,
            "mode": "PAPER" if self.exchange_manager.sandbox else "LIVE",
        }

    async def analyze_symbol(self, symbol: str) -> dict:
        """Tek sembol için anlık strateji analizi yapar (işlem açmaz).

        Args:
            symbol: Analiz edilecek sembol.

        Returns:
            Strateji sonuçları, consensus skoru ve fiyat bilgisi.
        """
        if self.primary_exchange not in self.exchange_manager.exchanges:
            return {"error": "Borsa bağlantısı yok"}

        try:
            candles = await self.exchange_manager.fetch_ohlcv(
                self.primary_exchange, symbol, "15m", limit=CANDLE_FETCH_LIMIT
            )
        except Exception as e:
            import traceback
            tb = traceback.format_exc()
            logger.error(f"Analiz OHLCV hatası ({symbol}): {tb}")
            return {"error": f"Mum verisi alınamadı: {e}"}

        candle_dicts = [
            {
                "timestamp": c[0], "open": c[1], "high": c[2],
                "low": c[3], "close": c[4], "volume": c[5],
            }
            for c in candles
        ]

        orderbook = None
        try:
            orderbook = await self.exchange_manager.fetch_orderbook(
                self.primary_exchange, symbol
            )
        except Exception:
            pass

        # Her stratejiyi çalıştır
        strategy_results = []
        for strategy in self.strategies:
            try:
                result = strategy.analyze(candle_dicts, orderbook)
                strategy_results.append({
                    "name": strategy.name,
                    "signal": result.signal.value,
                    "confidence": round(result.confidence, 3),
                    "reason": result.reason,
                    "entry_price": result.entry_price,
                })
            except Exception as e:
                strategy_results.append({
                    "name": strategy.name,
                    "signal": "ERROR",
                    "confidence": 0,
                    "reason": str(e),
                    "entry_price": None,
                })

        # Consensus sonucu
        consensus_data = None
        if self.consensus is not None:
            try:
                cr = self.consensus.evaluate(candle_dicts, orderbook)
                consensus_data = {
                    "signal": cr.signal.value,
                    "buy_score": round(cr.total_buy_score, 2),
                    "sell_score": round(cr.total_sell_score, 2),
                    "buy_threshold": cr.buy_threshold,
                    "sell_threshold": cr.sell_threshold,
                    "votes": [
                        {
                            "name": v.name, "signal": v.signal.value,
                            "confidence": round(v.confidence, 3),
                            "weight": v.weight, "score": round(v.score, 2),
                            "reason": v.reason,
                        }
                        for v in cr.votes
                    ],
                }
            except Exception:
                pass

        # Fiyat bilgisi
        last_candle = candle_dicts[-1] if candle_dicts else {}
        ticker = self.exchange_manager.tickers.get(
            (self.primary_exchange, symbol)
        )

        return {
            "symbol": symbol,
            "price": ticker.last if ticker else last_candle.get("close"),
            "change_24h": None,
            "strategies": strategy_results,
            "consensus": consensus_data,
            "candle": {
                "open": last_candle.get("open"),
                "high": last_candle.get("high"),
                "low": last_candle.get("low"),
                "close": last_candle.get("close"),
                "volume": last_candle.get("volume"),
            } if last_candle else None,
            "timestamp": int(time.time() * 1000),
        }

    # ── Ana Yaşam Döngüsü ────────────────────────────────────────

    async def start(self) -> None:
        """Motoru başlatır: bağlantılar, state, arka plan görevleri.

        Raises:
            ValueError: LIVE modda onay yoksa.
            Exception: Borsa bağlantı hatası.
        """
        logger.info("=" * 50)
        logger.info("TİCARET MOTORU BAŞLATILIYOR")
        logger.info(f"Mod: FUTURES | Analiz: {self.analysis_timeframe} → Giriş: {self.entry_timeframe}")
        logger.info(f"Oto-Kaldıraç: {'AÇIK (max ' + str(self.max_leverage) + 'x)' if self.auto_leverage else 'KAPALI (' + str(self.leverage) + 'x)'}")
        logger.info(f"Oto-Trade: {'AÇIK' if self.auto_trade else 'KAPALI'}")
        logger.info(f"Stratejiler: {[s.name for s in self.strategies]}")
        logger.info("=" * 50)

        # Borsa bağlantıları
        await self.exchange_manager.initialize()

        # Top 40 hacimli coinleri otomatik yükle (cooldown ile daha çok coin gerekli)
        await self.auto_load_top_coins(40)

        # Futures: kaldıraç ve margin ayarla
        if self.market_type == "future":
            for symbol in self.symbols:
                try:
                    await self.exchange_manager.set_leverage(
                        self.primary_exchange, symbol, self.leverage
                    )
                    await self.exchange_manager.set_margin_mode(
                        self.primary_exchange, symbol, "isolated"
                    )
                except Exception as e:
                    logger.warning(f"Futures ayarı ({symbol}): {e}")

        # State ve risk yükleme
        self.risk_manager.load_state()

        # Açık pozisyon coinlerini symbols listesine ekle (SL/TP monitor için kritik)
        for pos in self.risk_manager.get_open_positions():
            if pos.symbol not in self.symbols:
                self.symbols.append(pos.symbol)
                logger.info(f"Açık pozisyon coini eklendi: {pos.symbol}")
                # Ticker watcher başlat
                if self.market_type == "future":
                    task = asyncio.create_task(
                        self.exchange_manager.watch_ticker(self.primary_exchange, pos.symbol),
                        name=f"ticker_{self.primary_exchange.value}_{pos.symbol}",
                    )
                    self._ticker_tasks[f"{self.primary_exchange.value}_{pos.symbol}"] = task

        # Günlük bakiye ayarla
        balance = await self._get_total_balance()
        self.risk_manager.set_daily_starting_balance(balance)
        logger.info(f"Başlangıç bakiyesi: {balance:.2f} USDT")

        self._running.set()

        # Arka plan görevleri
        tasks = []

        # Her sembol için ticker watcher
        # Futures modda sadece Binance (Coinbase futures desteklemiyor)
        ticker_exchanges = (
            [self.primary_exchange]
            if self.market_type == "future"
            else list(self.exchange_manager.exchanges.keys())
        )
        for symbol in self.symbols:
            for ex_id in ticker_exchanges:
                if ex_id not in self.exchange_manager.exchanges:
                    continue
                task = asyncio.create_task(
                    self.exchange_manager.watch_ticker(ex_id, symbol),
                    name=f"ticker_{ex_id.value}_{symbol}",
                )
                tasks.append(task)
                self._ticker_tasks[f"{ex_id.value}_{symbol}"] = task

        tasks.extend([
            asyncio.create_task(
                self.exchange_manager.health_check_loop(),
                name="health_check",
            ),
            asyncio.create_task(
                self._strategy_loop(),
                name="strategy_loop",
            ),
            asyncio.create_task(
                self._sl_tp_monitor_loop(),
                name="sl_tp_monitor",
            ),
            asyncio.create_task(
                self._status_export_loop(),
                name="status_export",
            ),
        ])

        logger.info("Motor çalışıyor — durdurmak için Ctrl+C")

        MAX_RESTARTS = 10
        restart_count = 0

        while self._running.is_set() and restart_count < MAX_RESTARTS:
            try:
                results = await asyncio.gather(*tasks, return_exceptions=True)

                # Gather bitti — task'lar öldü mü kontrol et
                errors = [r for r in results if isinstance(r, Exception)]
                if errors:
                    for err in errors:
                        logger.error(f"Task hatası: {err}")

                if not self._running.is_set():
                    break

                # Tüm task'lar bittiyse yeniden başlat
                restart_count += 1
                logger.warning(
                    f"Tüm task'lar bitti — yeniden başlatılıyor "
                    f"({restart_count}/{MAX_RESTARTS})"
                )
                await asyncio.sleep(5.0)

                # Kritik task'ları yeniden oluştur
                tasks = [
                    asyncio.create_task(
                        self._strategy_loop(), name="strategy_loop"
                    ),
                    asyncio.create_task(
                        self._sl_tp_monitor_loop(), name="sl_tp_monitor"
                    ),
                    asyncio.create_task(
                        self._status_export_loop(), name="status_export"
                    ),
                    asyncio.create_task(
                        self.exchange_manager.health_check_loop(),
                        name="health_check",
                    ),
                ]

            except asyncio.CancelledError:
                logger.info("Motor görevleri iptal edildi")
                break

        await self.stop()

    async def stop(self) -> None:
        """Motoru düzgün şekilde durdurur."""
        logger.info("Motor durduruluyor...")
        self._running.clear()
        self.risk_manager.save_state()
        await self.exchange_manager.shutdown()
        logger.info("Motor durduruldu.")

    # ── Strateji Döngüsü ─────────────────────────────────────────

    async def _strategy_loop(self) -> None:
        """Ana strateji değerlendirme döngüsü.

        Her STRATEGY_LOOP_INTERVAL saniyede:
        1. Mum verisi al
        2. Emir defteri al
        3. Her stratejiyi çalıştır
        4. Sinyal doğrulama (spread, OBI, HTF)
        5. Geçerli sinyal varsa emir gönder
        """
        # İlk ticker verisinin gelmesini bekle
        await asyncio.sleep(5.0)

        while self._running.is_set():
            # Ölen ticker task'larını yeniden başlat
            self._restart_dead_ticker_tasks()

            try:
                await asyncio.wait_for(
                    self._evaluate_strategies(),
                    timeout=120.0,  # Tüm analiz döngüsü max 2 dakika
                )
            except asyncio.TimeoutError:
                logger.warning("Strateji döngüsü zaman aşımı — yeniden başlatılıyor")
            except Exception as e:
                logger.error(f"Strateji döngüsü hatası: {e}")

            await asyncio.sleep(STRATEGY_LOOP_INTERVAL)

    @staticmethod
    def _signal_display(signal: Signal) -> str:
        """BUY/SELL → LONG/SHORT gösterimi."""
        if signal == Signal.BUY:
            return "LONG"
        if signal == Signal.SELL:
            return "SHORT"
        return "HOLD"

    async def _evaluate_strategies(self) -> None:
        """Tüm semboller arasından en güçlü sinyali bulur ve tek işlem açar."""
        if self.risk_manager.killed:
            logger.debug("Kill-switch aktif — strateji değerlendirmesi atlandı")
            return

        can_trade = self.risk_manager.can_open_position()

        # Tüm sembollerden aday sinyalleri topla (paralel — pozisyon doluyken de analiz yap)
        candidates: list[tuple[str, "StrategyResult", list[dict], object, float]] = []

        async def _safe_evaluate(symbol: str):
            try:
                return await self._evaluate_symbol(symbol)
            except Exception as e:
                logger.error(f"Strateji hatası ({symbol}): {e}")
                return None

        results = await asyncio.gather(
            *[_safe_evaluate(s) for s in list(self.symbols)]
        )
        candidates = [r for r in results if r is not None]

        if not candidates:
            return

        # En yüksek skorlu sinyali seç (eşit skorda strateji sayısı çok olanı tercih et)
        def _candidate_sort_key(c):
            score = c[4]
            # Consensus'tan kaç strateji aynı yönde → tie-breaker
            cr = c[3]
            if cr is not None:
                buy_s = getattr(cr, "total_buy_score", 0)
                sell_s = getattr(cr, "total_sell_score", 0)
                agreement = max(buy_s, sell_s)
            else:
                agreement = 0
            return (score, agreement)
        candidates.sort(key=_candidate_sort_key, reverse=True)
        best = candidates[0]
        sym, result, candle_dicts, consensus_result, score = best

        logger.info(
            f"🏆 EN İYİ SİNYAL: {self._signal_display(result.signal)} {sym} "
            f"(skor: {score:.1f}) — {len(candidates)} aday arasından"
        )

        if not can_trade:
            logger.debug("Maks pozisyon sınırı — sinyal analiz edildi ama işlem açılmıyor")
            return

        await self._execute_signal(result, candle_dicts, sym, consensus_result)

    async def _evaluate_symbol(
        self, symbol: str,
    ) -> Optional[tuple[str, "StrategyResult", list[dict], object, float]]:
        """Tek sembol için strateji değerlendirmesi yapar.

        Sinyal varsa (symbol, result, candles, consensus, score) döndürür.
        Sinyal yoksa None döner. İşlem burada açılmaz — en iyi seçilsin diye
        üst fonksiyona bırakılır.
        """
        exchange = self.exchange_manager.exchanges.get(self.primary_exchange)
        if exchange is None:
            return None

        try:
            candles = await asyncio.wait_for(
                exchange.fetch_ohlcv(symbol, self.analysis_timeframe, limit=CANDLE_FETCH_LIMIT),
                timeout=10.0,
            )
        except asyncio.TimeoutError:
            logger.warning(f"Mum verisi zaman aşımı ({symbol})")
            return None
        except Exception as e:
            logger.error(f"Mum verisi alınamadı ({symbol}): {e}")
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

        orderbook = None
        try:
            orderbook = await asyncio.wait_for(
                self.exchange_manager.fetch_orderbook(self.primary_exchange, symbol),
                timeout=10.0,
            )
        except asyncio.TimeoutError:
            logger.warning(f"Emir defteri zaman aşımı ({symbol})")
        except Exception as e:
            logger.warning(f"Emir defteri alınamadı ({symbol}): {e}")

        # ── Consensus modu ────────────────────────────────────────
        if self.consensus is not None:
            consensus_result = self.consensus.evaluate(candle_dicts, orderbook)
            result = consensus_result.strategy_result
            score = max(
                consensus_result.total_buy_score,
                consensus_result.total_sell_score,
            )

            # Analiz sonuçlarını cache'le (dashboard için — votes'tan al, tekrar çalıştırma)
            ticker = self.exchange_manager.tickers.get(
                (self.primary_exchange, symbol)
            )
            self._analysis_cache[symbol] = {
                "symbol": symbol,
                "price": ticker.last if ticker else (candle_dicts[-1]["close"] if candle_dicts else None),
                "strategies": [
                    {"name": v.name, "signal": v.signal.value, "confidence": round(v.confidence, 3)}
                    for v in consensus_result.votes
                ],
                "consensus": {
                    "signal": self._signal_display(consensus_result.signal) if consensus_result.signal != Signal.HOLD else "HOLD",
                    "buy_score": round(consensus_result.total_buy_score, 2),
                    "sell_score": round(consensus_result.total_sell_score, 2),
                },
                "timestamp": int(time.time() * 1000),
            }

            if result is None or result.signal == Signal.HOLD:
                logger.info(
                    f"{symbol}: LONG={consensus_result.total_buy_score:.1f} "
                    f"SHORT={consensus_result.total_sell_score:.1f} → HOLD"
                )
                return None

            valid = await self._validate_signal(result, orderbook, symbol, score=score)
            if not valid:
                return None

            # LTF giriş doğrulaması (log-only, trade engellemiyor)
            ltf_ok = await self._check_ltf_entry(result.signal, symbol)
            if not ltf_ok:
                logger.info(
                    f"{symbol}: {self._signal_display(result.signal)} sinyali — "
                    f"LTF ({self.entry_timeframe}) mum yönü uyumsuz ama sinyal geçiriliyor"
                )

            if not self.auto_trade:
                return None

            logger.info(
                f"✓ {symbol}: {self._signal_display(result.signal)} aday "
                f"(skor: {score:.1f})"
            )
            return (symbol, result, candle_dicts, consensus_result, score)

        # ── Eski mod (consensus yok) ──────────────────────────────
        for strategy in self.strategies:
            result = strategy.analyze(candle_dicts, orderbook)

            if result.signal == Signal.HOLD:
                continue

            valid = await self._validate_signal(result, orderbook, symbol)
            if not valid:
                continue

            await self._execute_signal(result, candle_dicts, symbol)

    async def _validate_signal(
        self, result: StrategyResult, orderbook: Optional[dict],
        symbol: Optional[str] = None, score: float = 0.0,
    ) -> bool:
        """Sinyalin tüm doğrulama kontrollerinden geçip geçmediğini kontrol eder."""
        sym = symbol or self.symbol
        exchange_data = self._format_exchange_data()

        # 1. Çapraz borsa spread kontrolü (futures modda atla — tek borsa)
        if self.market_type != "future":
            if not self.exchange_manager.is_spread_valid(sym):
                decision_log(
                    signal=f"{result.strategy_name} {self._signal_display(result.signal)} {sym}",
                    exchange_data=exchange_data,
                    decision="RED",
                    reason="Çapraz borsa spread eşiği aşıldı",
                )
                return False

        # 2. OBI kontrolü
        if orderbook is not None:
            obi = self.exchange_manager.calculate_obi(orderbook)
            if obi < OBI_MIN_RATIO:
                decision_log(
                    signal=f"{result.strategy_name} {self._signal_display(result.signal)} {sym}",
                    exchange_data=exchange_data,
                    decision="RED",
                    reason=f"OBI çok düşük: {obi:.2f} < {OBI_MIN_RATIO}",
                )
                return False

        # 3. HTF trend filtresi — zayıf sinyallerde (skor <3.0) hard block
        htf_valid = await self._check_htf_trend(result.signal, sym)
        if not htf_valid:
            if score >= 3.0:
                logger.info(
                    f"HTF trend uyumsuz ({sym}) — güçlü sinyal ({score:.1f}) geçiriliyor"
                )
            else:
                decision_log(
                    signal=f"{result.strategy_name} {self._signal_display(result.signal)} {sym}",
                    exchange_data=exchange_data,
                    decision="RED",
                    reason=f"HTF trende karşı ve sinyal zayıf ({score:.1f} < 3.0)",
                )
                return False

        return True

    async def _check_htf_trend(
        self, signal: Signal, symbol: Optional[str] = None
    ) -> bool:
        """Üst zaman dilimi trend uyumluluğunu kontrol eder."""
        sym = symbol or self.symbol
        if self.primary_exchange not in self.exchange_manager.exchanges:
            return True

        htf = HTF_MAP.get(self.analysis_timeframe, "1h")

        try:
            exchange = self.exchange_manager.exchanges.get(self.primary_exchange)
            if exchange is None:
                return True
            htf_candles = await asyncio.wait_for(
                exchange.fetch_ohlcv(sym, htf, limit=24), timeout=10.0
            )
        except Exception:
            return True

        if len(htf_candles) < 2:
            return True

        prev_close = htf_candles[-2][4]
        curr_close = htf_candles[-1][4]
        htf_bullish = curr_close > prev_close

        if signal == Signal.BUY and not htf_bullish:
            return False
        if signal == Signal.SELL and htf_bullish:
            return False

        return True

    async def _check_ltf_entry(
        self, signal: Signal, symbol: str
    ) -> bool:
        """Giriş timeframe'inde momentum doğrulaması yapar.

        Son LTF mumu sinyal yönüyle aynı yönde mi kontrol eder.
        """
        if self.primary_exchange not in self.exchange_manager.exchanges:
            return True

        try:
            exchange = self.exchange_manager.exchanges.get(self.primary_exchange)
            if exchange is None:
                return True
            ltf_candles = await asyncio.wait_for(
                exchange.fetch_ohlcv(symbol, self.entry_timeframe, limit=3), timeout=10.0
            )
        except Exception:
            return True

        if len(ltf_candles) < 1:
            return True

        last = ltf_candles[-1]
        is_bullish = last[4] > last[1]  # close > open

        if signal == Signal.BUY and not is_bullish:
            return False
        if signal == Signal.SELL and is_bullish:
            return False

        return True

    async def _execute_signal(
        self, result: StrategyResult, candles: list[dict],
        symbol: Optional[str] = None,
        consensus_result: Optional[object] = None,
    ) -> None:
        """Doğrulanmış sinyali işleme dönüştürür."""
        sym = symbol or self.symbol
        new_side = Side.BUY if result.signal == Signal.BUY else Side.SELL

        # Cooldown kontrolü — son işlemden 5 dakika geçmeden aynı coinde trade açma
        import time as _time
        cooldown_until = self._coin_cooldown.get(sym, 0)
        if _time.time() < cooldown_until:
            remaining = int(cooldown_until - _time.time())
            logger.info(
                f"⏳ COOLDOWN {sym}: {remaining}s kaldı — atlanıyor"
            )
            return

        # ── TradeMemory tavsiyesi ──
        advice = self.trade_memory.get_advice(sym)
        if advice.should_skip:
            logger.warning(f"🧠 HAFIZA: {sym} atlanıyor — {advice.skip_reason}")
            return
        if advice.avoid_side and advice.avoid_side == new_side:
            logger.info(f"🧠 HAFIZA: {sym} {new_side} yönü önerilmiyor — {advice.note}")
            return
        if advice.extra_cooldown > 0:
            logger.info(f"🧠 HAFIZA: {sym} ek cooldown +{advice.extra_cooldown}s")

        # Aynı coinde aynı yönde açık pozisyon varsa → atla (tekrar açma)
        existing = [
            p for p in self.risk_manager.get_open_positions()
            if p.symbol == sym and p.side == new_side
        ]
        if existing:
            logger.debug(
                f"{sym}: Aynı yönde ({self._signal_display(result.signal)}) "
                f"açık pozisyon zaten var — atlanıyor"
            )
            return

        # Aynı coinde ters yönde açık pozisyon varsa → komisyon sonrası kârdaysa kapat
        COMMISSION_RATE = 0.001  # %0.1 komisyon (giriş + çıkış)
        opposite = [
            p for p in self.risk_manager.get_open_positions()
            if p.symbol == sym and p.side != new_side
        ]
        if opposite:
            pos = opposite[0]
            current_price = result.entry_price or candles[-1]["close"]
            # Brüt PnL
            if pos.side == Side.BUY:
                gross_pnl = (current_price - pos.entry_price) * pos.amount
            else:
                gross_pnl = (pos.entry_price - current_price) * pos.amount
            # Komisyon: giriş + çıkış
            notional = pos.entry_price * pos.amount
            commission = notional * COMMISSION_RATE * 2  # giriş + çıkış
            net_pnl = gross_pnl - commission

            if net_pnl > 0:
                # Komisyon sonrası kâr var → kapat ve ters yönde aç
                self.risk_manager.close_position(
                    pos.position_id, current_price, PositionStatus.CLOSED
                )
                logger.info(
                    f"SİNYAL DEĞİŞTİ | {sym}: {pos.side.value.upper()} kapatıldı | "
                    f"Brüt: {gross_pnl:+.2f} Komisyon: -{commission:.2f} Net: {net_pnl:+.2f}"
                )
                # Devam et, yeni yönde pozisyon açılacak (aşağıda)
            else:
                logger.info(
                    f"{sym}: Sinyal değişti ama komisyon sonrası zarar "
                    f"(Net: {net_pnl:+.2f}) — pozisyon tutuluyor"
                )
                return

        exchange_data = self._format_exchange_data()
        raw_balance = await self._get_total_balance()
        # Açık pozisyonların kullandığı marjini düş
        used_margin = sum(
            p.entry_price * p.amount / max(p.leverage, 1)
            for p in self.risk_manager.get_open_positions()
        )
        balance = max(raw_balance - used_margin, 0)
        if balance <= 0:
            logger.warning(f"Yetersiz bakiye — kullanılabilir: {balance:.2f} (marjin: {used_margin:.2f})")
            return
        entry_price = result.entry_price or candles[-1]["close"]

        atr = self._calculate_atr(candles, period=14)
        is_long = result.signal == Signal.BUY

        if result.stop_loss:
            stop_loss = result.stop_loss
        else:
            stop_loss = calculate_stop_loss(entry_price, is_long, atr, candles=candles)

        if result.take_profit:
            take_profit = result.take_profit
        else:
            take_profit = calculate_take_profit(
                entry_price, stop_loss, candles=candles, is_long=is_long, atr=atr
            )

        # ── Otomatik kaldıraç belirleme ──────────────────────────
        if self.auto_leverage and consensus_result is not None:
            raw_score = max(
                getattr(consensus_result, "total_buy_score", 0),
                getattr(consensus_result, "total_sell_score", 0),
            )
            # Consensus score tipik 1.5-4.0 arası, 3.0+ çok güçlü sinyal
            # Normalize: 1.5 → 0.5, 3.0 → 1.0, 4.5+ → 1.0
            confidence = min((raw_score - 0.5) / 3.0, 1.0)
            confidence = max(confidence, 0.3)

            trade_leverage = calculate_auto_leverage(
                atr=atr,
                price=entry_price,
                confidence=confidence,
                max_leverage=self.max_leverage,
            )

            # Borsada kaldıracı ayarla
            try:
                await self.exchange_manager.set_leverage(
                    self.primary_exchange, sym, trade_leverage,
                )
            except Exception as e:
                logger.warning(f"Kaldıraç ayarlanamadı ({sym}): {e}")
                trade_leverage = self.leverage
        else:
            trade_leverage = self.leverage

        # ── TradeMemory: kaldıraç limiti ──
        if advice.leverage_cap < trade_leverage:
            logger.info(f"🧠 HAFIZA: {sym} kaldıraç {trade_leverage}x → {advice.leverage_cap}x")
            trade_leverage = advice.leverage_cap

        # Pozisyon boyutu: iki kısıtın minimumu
        # 1) %2 risk kuralı (gerçek bakiye üzerinden)
        risk_size = calculate_position_size(balance, entry_price, stop_loss)

        # 2) Margin kısıtı: her pozisyon max bakiye/3 margin kullanabilir
        max_margin_per_trade = balance / MAX_OPEN_POSITIONS
        max_notional = max_margin_per_trade * trade_leverage
        margin_size = max_notional / entry_price if entry_price > 0 else 0

        size = min(risk_size, margin_size) if risk_size > 0 else 0

        # ── TradeMemory: pozisyon boyutu ve SL ayarı ──
        if advice.size_multiplier < 1.0:
            old_size = size
            size *= advice.size_multiplier
            logger.info(f"🧠 HAFIZA: {sym} boyut {old_size:.4f} → {size:.4f} (×{advice.size_multiplier})")
        if advice.sl_multiplier > 1.0:
            sl_dist = abs(entry_price - stop_loss)
            new_dist = sl_dist * advice.sl_multiplier
            if is_long:
                stop_loss = entry_price - new_dist
            else:
                stop_loss = entry_price + new_dist
            logger.info(f"🧠 HAFIZA: {sym} SL genişletildi ×{advice.sl_multiplier} → {stop_loss:.6f}")

        direction = self._signal_display(result.signal)

        if size <= 0:
            decision_log(
                signal=f"{result.strategy_name} {direction} {sym}",
                exchange_data=exchange_data,
                decision="RED",
                reason="Pozisyon boyutu hesaplanamadı",
            )
            return

        side = Side.BUY if is_long else Side.SELL

        try:
            order = await self.exchange_manager.place_limit_order(
                self.primary_exchange, sym, side, size, entry_price,
            )

            self.risk_manager.open_position(
                exchange=self.primary_exchange,
                symbol=sym,
                side=side,
                entry_price=entry_price,
                amount=size,
                stop_loss=stop_loss,
                take_profit=take_profit,
                order_id=order.order_id,
                leverage=trade_leverage,
            )

            decision_log(
                signal=f"{result.strategy_name} {direction} {sym}",
                exchange_data=exchange_data,
                decision=direction,
                reason=(
                    f"{result.reason} | Boyut: {size:.6f} | "
                    f"SL: {stop_loss:.2f} TP: {take_profit:.2f} | Kaldıraç: {trade_leverage}x"
                ),
            )

        except Exception as e:
            logger.error(f"Emir gönderme hatası ({sym}): {e}")
            decision_log(
                signal=f"{result.strategy_name} {direction} {sym}",
                exchange_data=exchange_data,
                decision="RED",
                reason=f"Emir hatası: {e}",
            )

    # ── Ticker Task Yeniden Başlatma ──────────────────────────────

    def _restart_dead_ticker_tasks(self) -> None:
        """Ölen ticker task'larını tespit edip yeniden başlatır."""
        ticker_exchanges = (
            [self.primary_exchange]
            if self.market_type == "future"
            else list(self.exchange_manager.exchanges.keys())
        )
        for symbol in list(self.symbols):
            for ex_id in ticker_exchanges:
                key = f"{ex_id.value}_{symbol}"
                task = self._ticker_tasks.get(key)
                if task is None or task.done():
                    if task is not None:
                        logger.warning(f"Ticker task öldü, yeniden başlatılıyor: {key}")
                    new_task = asyncio.create_task(
                        self.exchange_manager.watch_ticker(ex_id, symbol),
                        name=f"ticker_{key}",
                    )
                    self._ticker_tasks[key] = new_task

    # ── SL/TP İzleme ─────────────────────────────────────────────

    async def _sl_tp_monitor_loop(self) -> None:
        """Tüm açık pozisyonlar için SL/TP + trailing stop izler.

        Sadece self.symbols değil, açık pozisyonların coinlerini de kontrol eder.
        Trailing stop aşamaları (normal engine — 15m analiz):
          Aşama 1: %0.8 kâr → breakeven + komisyon buffer (%0.20)
          Aşama 2: %1.2 kâr → %0.5 gerisinden takip (kâr kilitlensin)
          Aşama 3: %1.8 kâr → %0.3 gerisinden agresif takip
        """
        best_prices: dict[str, float] = {}
        COMMISSION_BUFFER = 0.002  # %0.20 komisyon buffer (giriş + çıkış)

        while self._running.is_set():
            # Açık pozisyonların coinlerini de dahil et
            monitor_symbols = set(self.symbols)
            for pos in self.risk_manager.get_open_positions():
                monitor_symbols.add(pos.symbol)

            for symbol in monitor_symbols:
                ticker = self.exchange_manager.tickers.get(
                    (self.primary_exchange, symbol)
                )
                if ticker is None:
                    continue

                current_price = ticker.last

                # Trailing stop: kâr yönünde SL'i sürükle
                for pos in self.risk_manager.get_open_positions():
                    if pos.symbol != symbol:
                        continue

                    pid = pos.position_id
                    is_long = pos.side == Side.BUY

                    # En iyi fiyatı güncelle
                    if pid not in best_prices:
                        best_prices[pid] = current_price
                    else:
                        if is_long:
                            best_prices[pid] = max(best_prices[pid], current_price)
                        else:
                            best_prices[pid] = min(best_prices[pid], current_price)

                    best = best_prices[pid]
                    if is_long:
                        profit_distance = best - pos.entry_price
                    else:
                        profit_distance = pos.entry_price - best

                    profit_pct = profit_distance / pos.entry_price if pos.entry_price > 0 else 0

                    # Aşama 1: %0.8 kâr → breakeven + komisyon buffer
                    # SL'i entry değil, entry + %0.20 buffer'a koy (komisyonu karşılasın)
                    if profit_pct >= 0.008:
                        buffer = pos.entry_price * COMMISSION_BUFFER
                        if is_long:
                            be_sl = pos.entry_price + buffer  # komisyon üstü
                            if pos.stop_loss < be_sl:
                                old_sl = pos.stop_loss
                                pos.stop_loss = be_sl
                                self.risk_manager.save_state()
                                logger.info(
                                    f"🔒 TRAILING → BE+ {symbol} | "
                                    f"SL: {old_sl:.6f} → {be_sl:.6f} (komisyon korumalı)"
                                )
                        else:
                            be_sl = pos.entry_price - buffer  # komisyon üstü
                            if pos.stop_loss > be_sl:
                                old_sl = pos.stop_loss
                                pos.stop_loss = be_sl
                                self.risk_manager.save_state()
                                logger.info(
                                    f"🔒 TRAILING → BE+ {symbol} | "
                                    f"SL: {old_sl:.6f} → {be_sl:.6f} (komisyon korumalı)"
                                )

                    # Aşama 2: %1.2 kâr → %0.5 gerisinden takip
                    if profit_pct >= 0.012:
                        trail_dist = best * 0.005
                        if is_long:
                            new_sl = best - trail_dist
                            if new_sl > pos.stop_loss:
                                old_sl = pos.stop_loss
                                pos.stop_loss = new_sl
                                self.risk_manager.save_state()
                                locked_pct = (new_sl - pos.entry_price) / pos.entry_price * 100
                                logger.info(
                                    f"📈 TRAILING ↑ {symbol} | "
                                    f"SL: {old_sl:.6f} → {new_sl:.6f} "
                                    f"(kilitli: +{locked_pct:.2f}%)"
                                )
                        else:
                            new_sl = best + trail_dist
                            if new_sl < pos.stop_loss:
                                old_sl = pos.stop_loss
                                pos.stop_loss = new_sl
                                self.risk_manager.save_state()
                                locked_pct = (pos.entry_price - new_sl) / pos.entry_price * 100
                                logger.info(
                                    f"📉 TRAILING ↓ {symbol} | "
                                    f"SL: {old_sl:.6f} → {new_sl:.6f} "
                                    f"(kilitli: +{locked_pct:.2f}%)"
                                )

                    # Aşama 3: %1.8 kâr → %0.3 gerisinden agresif takip
                    if profit_pct >= 0.018:
                        trail_dist = best * 0.003
                        if is_long:
                            new_sl = best - trail_dist
                            if new_sl > pos.stop_loss:
                                old_sl = pos.stop_loss
                                pos.stop_loss = new_sl
                                self.risk_manager.save_state()
                                locked_pct = (new_sl - pos.entry_price) / pos.entry_price * 100
                                logger.info(
                                    f"🚀 AGRESİF TRAIL ↑ {symbol} | "
                                    f"SL: {old_sl:.6f} → {new_sl:.6f} "
                                    f"(kilitli: +{locked_pct:.2f}%)"
                                )
                        else:
                            new_sl = best + trail_dist
                            if new_sl < pos.stop_loss:
                                old_sl = pos.stop_loss
                                pos.stop_loss = new_sl
                                self.risk_manager.save_state()
                                locked_pct = (pos.entry_price - new_sl) / pos.entry_price * 100
                                logger.info(
                                    f"🚀 AGRESİF TRAIL ↓ {symbol} | "
                                    f"SL: {old_sl:.6f} → {new_sl:.6f} "
                                    f"(kilitli: +{locked_pct:.2f}%)"
                                )

                # SL/TP kontrol
                triggered = self.risk_manager.check_stop_levels(
                    symbol, current_price
                )
                for pos in triggered:
                    best_prices.pop(pos.position_id, None)

                    # TradeMemory'ye kaydet
                    was_sl = pos.status == PositionStatus.STOPPED
                    was_tp = pos.status == PositionStatus.CLOSED
                    self.trade_memory.record_trade(
                        symbol=symbol,
                        pnl=pos.pnl,
                        commission=pos.commission,
                        was_sl=was_sl,
                        was_tp=was_tp,
                        side=pos.side.value,
                    )

                    # Cooldown: base + hafıza tavsiyesi
                    mem_advice = self.trade_memory.get_advice(symbol)
                    total_cooldown = self.COIN_COOLDOWN_SECONDS + mem_advice.extra_cooldown
                    self._coin_cooldown[symbol] = time.time() + total_cooldown
                    logger.warning(
                        f"⚡ SL/TP TETİKLENDİ: {pos.position_id} ({symbol}) | "
                        f"Durum: {pos.status.value} | PnL: {pos.pnl:+.2f} | "
                        f"Cooldown: {total_cooldown}s"
                    )

            await asyncio.sleep(1.0)

    # ── Status Export ─────────────────────────────────────────────

    async def _status_export_loop(self) -> None:
        """Her 5 saniyede status.json verisini günceller."""
        while self._running.is_set():
            self._status_data = {
                "pnl_tracker": self.risk_manager.get_pnl_summary(),
                "exchange_health": self.exchange_manager.get_health_snapshot(),
                "trade_history": self._get_recent_trades(10),
                "timestamp": int(time.time() * 1000),
            }
            await asyncio.sleep(STATUS_EXPORT_INTERVAL)

    def get_status(self) -> dict:
        """Güncel dashboard verisi — interface modülü tarafından kullanılır.

        Returns:
            status.json formatında veri.
        """
        return self._status_data

    # ── Yardımcılar ──────────────────────────────────────────────

    async def _get_total_balance(self) -> float:
        """Ana borsadaki toplam USDT bakiyesini döndürür.

        Returns:
            USDT bakiyesi. Hata durumunda 0.0.
        """
        try:
            balances = await self.exchange_manager.fetch_balance(
                self.primary_exchange
            )
            return balances.get("USDT", 0.0)
        except Exception as e:
            logger.error(f"Bakiye alınamadı: {e}")
            return 0.0

    def _format_exchange_data(self) -> str:
        """Log için borsa verisi özet stringi oluşturur.

        Returns:
            "BIN:69935.53 CB:69947.04" formatında string.
        """
        parts = []
        for ex_id in [ExchangeId.BINANCE, ExchangeId.COINBASE]:
            ticker = self.exchange_manager.tickers.get((ex_id, self.symbol))
            if ticker:
                prefix = "BIN" if ex_id == ExchangeId.BINANCE else "CB"
                parts.append(f"{prefix}:{ticker.last:.2f}")
        return " ".join(parts) if parts else "veri yok"

    def _get_recent_trades(self, count: int) -> list[dict]:
        """Son N işlemi döndürür.

        Args:
            count: Döndürülecek işlem sayısı.

        Returns:
            İşlem bilgileri listesi.
        """
        closed = [
            p for p in self.risk_manager.positions
            if p.status != "open"
        ]
        recent = closed[-count:]
        return [
            {
                "id": p.position_id,
                "symbol": p.symbol,
                "side": p.side.value if hasattr(p.side, "value") else p.side,
                "entry": p.entry_price,
                "exit": p.exit_price,
                "pnl": round(p.pnl, 2),
                "status": p.status.value if hasattr(p.status, "value") else p.status,
            }
            for p in recent
        ]

    @staticmethod
    def _calculate_atr(candles: list[dict], period: int = 14) -> float:
        """Average True Range hesaplar.

        Args:
            candles: OHLCV mum verileri.
            period: ATR periyodu.

        Returns:
            ATR değeri. Yetersiz veri varsa son mumun aralığı.
        """
        if len(candles) < 2:
            if candles:
                return candles[-1]["high"] - candles[-1]["low"]
            return 0.0

        true_ranges = []
        for i in range(1, len(candles)):
            high = candles[i]["high"]
            low = candles[i]["low"]
            prev_close = candles[i - 1]["close"]
            tr = max(
                high - low,
                abs(high - prev_close),
                abs(low - prev_close),
            )
            true_ranges.append(tr)

        if len(true_ranges) < period:
            return sum(true_ranges) / len(true_ranges) if true_ranges else 0.0

        return sum(true_ranges[-period:]) / period

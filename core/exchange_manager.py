from __future__ import annotations

"""
core/exchange_manager.py

Binance ve Coinbase borsalarına asenkron WebSocket bağlantısı sağlayan
merkezi borsa yöneticisi. ccxt.pro kütüphanesi üzerinden gerçek zamanlı
fiyat akışı, emir defteri, bakiye sorgulama ve limit emir yerleştirme
işlemlerini yönetir.

Sorumluluklar:
  - Kalıcı WebSocket bağlantılarını yönetir
  - Gerçek zamanlı ticker ve orderbook verisi akışı sağlar
  - Çapraz borsa spread doğrulaması yapar
  - Kayma önleyici limit emir yerleştirir
  - Borsa sağlık durumunu (ping latency) izler
  - Sandbox / Live mod geçişi kontrol eder
"""

import asyncio
import os
import time
from typing import Optional

import ccxt.async_support as ccxt_async
import ccxt.pro as ccxtpro
from ccxt import (
    AuthenticationError,
    ExchangeNotAvailable,
    InsufficientFunds,
    InvalidOrder,
    NetworkError,
    RequestTimeout,
)
from dotenv import load_dotenv
from loguru import logger

from core.types import ExchangeHealth, ExchangeId, OrderResult, Side, Ticker

load_dotenv()

# ── Sabitler ─────────────────────────────────────────────────────
SPREAD_THRESHOLD: float = 0.0005  # %0.05 maks çapraz borsa spread
LIMIT_OFFSET: float = 0.0001  # %0.01 limit emir fiyat ofseti
OBI_MIN_RATIO: float = 0.15  # min alıcı/satıcı hacim oranı (0.3 çok katıydı)
RECONNECT_DELAY: float = 5.0  # yeniden bağlanma bekleme süresi (sn)
MAX_RECONNECT_ATTEMPTS: int = 10
HEALTH_PING_INTERVAL: float = 30.0  # sağlık kontrolü aralığı (sn)


class ExchangeManager:
    """Çoklu borsa bağlantılarını yöneten asenkron merkezi sınıf.

    Spot ve futures piyasalarını destekler. Futures modunda kaldıraç
    ayarı ve margin tipi yönetimi yapar.

    Attributes:
        exchanges: ExchangeId → ccxt.pro borsa instance eşlemesi.
        tickers: (ExchangeId, symbol) → son Ticker snapshot eşlemesi.
        health: ExchangeId → ExchangeHealth eşlemesi.
        market_type: Piyasa tipi (sadece "future" desteklenir).
        leverage: Kaldıraç oranı (futures için).
    """

    def __init__(
        self,
        market_type: str = "future",
        leverage: int = 5,
    ) -> None:
        if market_type != "future":
            raise ValueError("Sadece futures işlem desteklenir. market_type='future' olmalı.")
        self.exchanges: dict[ExchangeId, ccxtpro.Exchange] = {}
        self.tickers: dict[tuple[ExchangeId, str], Ticker] = {}
        self.health: dict[ExchangeId, ExchangeHealth] = {}
        self.market_type = market_type  # "spot" veya "future"
        self.leverage = leverage
        self.sandbox: bool = False  # initialize() içinde ayarlanır
        self._rest_instances: dict[ExchangeId, ccxt_async.Exchange] = {}
        self._running: asyncio.Event = asyncio.Event()

    # ── Yaşam Döngüsü ───────────────────────────────────────────

    async def initialize(self) -> None:
        """Borsa instance'larını oluşturur, sandbox/live modunu ayarlar.

        MODE=PAPER ise sandbox aktifleştirilir.
        MODE=LIVE ise LIVE_CONFIRM=YES kontrolü yapılır.

        Raises:
            ValueError: MODE=LIVE olup LIVE_CONFIRM ayarlanmamışsa.
            AuthenticationError: API kimlik bilgileri geçersizse.
            NetworkError: Borsaya bağlanılamazsa.
        """
        mode = os.getenv("MODE", "PAPER").upper()
        if mode == "LIVE":
            confirm = os.getenv("LIVE_CONFIRM", "")
            if confirm != "YES":
                raise ValueError(
                    "MODE=LIVE aktif ancak LIVE_CONFIRM=YES ayarlanmamış. "
                    "Canlı işlem için .env dosyasında LIVE_CONFIRM=YES olmalı."
                )
            logger.warning(">>> CANLI MOD AKTİF — Gerçek emirler gönderilecek <<<")

        sandbox = mode == "PAPER"
        self.sandbox = sandbox

        # Coinbase CDP API key'i: \n escape'lerini gerçek newline'a çevir
        coinbase_secret = os.getenv("COINBASE_API_SECRET", "")
        coinbase_secret = coinbase_secret.replace("\\n", "\n")

        exchange_configs: dict[ExchangeId, dict] = {
            ExchangeId.BINANCE: {
                "apiKey": os.getenv("BINANCE_API_KEY", ""),
                "secret": os.getenv("BINANCE_API_SECRET", ""),
            },
            ExchangeId.COINBASE: {
                "apiKey": os.getenv("COINBASE_API_KEY", ""),
                "secret": coinbase_secret,
            },
        }

        for ex_id, creds in exchange_configs.items():
            # Futures modda Binance için binanceusdm (USDT-M) class kullan
            if self.market_type == "future" and ex_id == ExchangeId.BINANCE:
                exchange_class_name = "binanceusdm"
            else:
                exchange_class_name = ex_id.value
            cls = getattr(ccxtpro, exchange_class_name)

            # Paper futures: API key gönderme — gerçek emir yok,
            # sadece public veri (fiyat, ticker, orderbook) gerekli
            if sandbox and self.market_type == "future":
                instance: ccxtpro.Exchange = cls({
                    "enableRateLimit": True,
                })
                logger.info(
                    f"{ex_id.value} ({exchange_class_name}): PAPER FUTURES — "
                    f"gerçek fiyat verisi, emirler simüle edilecek"
                )
            else:
                instance = cls(
                    {
                        **creds,
                        "enableRateLimit": True,
                    }
                )
                if sandbox:
                    try:
                        instance.set_sandbox_mode(True)
                        logger.info(f"{ex_id.value}: sandbox modu AKTİF")
                    except Exception:
                        logger.warning(
                            f"{ex_id.value}: sandbox desteklenmiyor — "
                            f"sadece veri okuma modunda çalışacak"
                        )

            try:
                await instance.load_markets()
                self.exchanges[ex_id] = instance
                self.health[ex_id] = ExchangeHealth(
                    exchange=ex_id,
                    ping_ms=0.0,
                    connected=True,
                    last_heartbeat=int(time.time() * 1000),
                )
                logger.info(
                    f"{ex_id.value}: başlatıldı, "
                    f"{len(instance.markets)} market yüklendi"
                )
            except AuthenticationError:
                logger.error(f"{ex_id.value}: kimlik doğrulama başarısız")
                if not sandbox:
                    raise
                logger.warning(f"{ex_id.value}: paper modda auth hatası — atlanıyor")
            except (NetworkError, ExchangeNotAvailable) as e:
                logger.error(f"{ex_id.value}: başlatma hatası — {e}")
                if sandbox:
                    logger.warning(f"{ex_id.value}: paper modda ağ hatası — atlanıyor")
                else:
                    raise
            except Exception as e:
                logger.error(f"{ex_id.value}: beklenmeyen başlatma hatası — {e}")
                if sandbox:
                    logger.warning(f"{ex_id.value}: paper modda hata — atlanıyor")
                else:
                    raise

    async def shutdown(self) -> None:
        """Tüm WebSocket ve REST bağlantılarını düzgün şekilde kapatır."""
        self._running.clear()
        for ex_id, exchange in self.exchanges.items():
            try:
                await exchange.close()
                logger.info(f"{ex_id.value}: bağlantı kapatıldı")
            except Exception as e:
                logger.warning(f"{ex_id.value}: kapatma hatası — {e}")
        for ex_id, rest in self._rest_instances.items():
            try:
                await rest.close()
            except Exception:
                pass
        self._rest_instances.clear()

    # ── Gerçek Zamanlı Veri Akışı ────────────────────────────────

    async def watch_ticker(self, exchange_id: ExchangeId, symbol: str) -> None:
        """Tek borsa için sürekli ticker izleme döngüsü.

        WebSocket üzerinden anlık fiyat verisini alır ve self.tickers'ı
        günceller. Bağlantı koparsa otomatik yeniden bağlanır.

        Args:
            exchange_id: İzlenecek borsa.
            symbol: İşlem çifti (örn. "BTC/USDT").

        Raises:
            KeyError: exchange_id başlatılmamışsa.
        """
        exchange = self.exchanges.get(exchange_id)
        if exchange is None:
            logger.warning(f"{exchange_id.value}: borsa bağlı değil, ticker izleme atlanıyor ({symbol})")
            return
        attempts = 0
        self._running.set()
        logger.debug(f"{exchange_id.value}: ticker izleme başlatılıyor ({symbol})")

        while self._running.is_set():
            try:
                raw = await exchange.watch_ticker(symbol)
                last = raw.get("last")
                bid = raw.get("bid")
                ask = raw.get("ask")
                if last is None:
                    continue
                self.tickers[(exchange_id, symbol)] = Ticker(
                    exchange=exchange_id,
                    symbol=symbol,
                    bid=float(bid) if bid is not None else float(last),
                    ask=float(ask) if ask is not None else float(last),
                    last=float(last),
                    timestamp=int(raw.get("timestamp") or 0),
                )
                attempts = 0
            except (NetworkError, RequestTimeout, ExchangeNotAvailable) as e:
                attempts += 1
                logger.warning(
                    f"{exchange_id.value} ticker yeniden bağlanma "
                    f"({attempts}/{MAX_RECONNECT_ATTEMPTS}): {e}"
                )
                if attempts >= MAX_RECONNECT_ATTEMPTS:
                    self.health[exchange_id].connected = False
                    logger.error(
                        f"{exchange_id.value}: maks yeniden bağlanma aşıldı"
                    )
                    break
                await asyncio.sleep(RECONNECT_DELAY)
            except Exception as e:
                logger.warning(
                    f"{exchange_id.value}: ticker izleme hatası ({symbol}): "
                    f"{type(e).__name__}: {e}"
                )
                break

    async def watch_tickers_all(self, symbol: str) -> None:
        """Tüm borsalarda paralel ticker izleme başlatır.

        Args:
            symbol: İzlenecek işlem çifti.
        """
        tasks = [
            asyncio.create_task(self.watch_ticker(ex_id, symbol))
            for ex_id in self.exchanges
        ]
        await asyncio.gather(*tasks, return_exceptions=True)

    # ── OHLCV ─────────────────────────────────────────────────────

    async def fetch_ohlcv(
        self, exchange_id: ExchangeId, symbol: str,
        timeframe: str = "15m", limit: int = 100,
    ) -> list:
        """REST üzerinden OHLCV mum verisi alır.

        ccxt.pro exchange'leri aiohttp session'ı task-bound kullandığı için
        FastAPI handler'lardan çağrıldığında sorun çıkar. Bu yüzden
        ayrı bir ccxt.async_support exchange instance'ı kullanılır.

        Args:
            exchange_id: Hedef borsa.
            symbol: İşlem çifti.
            timeframe: Zaman dilimi.
            limit: Mum sayısı.

        Returns:
            ccxt OHLCV listesi.
        """
        # Cache'li REST instance kullan (her çağrıda yeni oluşturma)
        rest = await self._get_rest_instance(exchange_id)
        return await rest.fetch_ohlcv(symbol, timeframe, limit=limit)

    async def _get_rest_instance(self, exchange_id: ExchangeId) -> ccxt_async.Exchange:
        """Cache'li REST exchange instance döndürür."""
        if exchange_id in self._rest_instances:
            return self._rest_instances[exchange_id]

        if self.market_type == "future" and exchange_id == ExchangeId.BINANCE:
            exchange_class = getattr(ccxt_async, "binanceusdm")
        else:
            exchange_class = getattr(ccxt_async, exchange_id.value)

        rest_config = {"enableRateLimit": True}
        pro_exchange = self.exchanges.get(exchange_id)
        if pro_exchange and getattr(pro_exchange, "apiKey", None):
            rest_config["apiKey"] = pro_exchange.apiKey
            rest_config["secret"] = pro_exchange.secret

        rest = exchange_class(rest_config)
        if (self.sandbox) and self.market_type != "future":
            try:
                rest.set_sandbox_mode(True)
            except Exception:
                pass
        await rest.load_markets()
        self._rest_instances[exchange_id] = rest
        logger.info(f"REST instance oluşturuldu: {exchange_id.value}")
        return rest

    # ── Emir Defteri ─────────────────────────────────────────────

    async def fetch_orderbook(
        self, exchange_id: ExchangeId, symbol: str, limit: int = 20
    ) -> dict:
        """WebSocket üzerinden emir defteri snapshot'ı alır.

        Args:
            exchange_id: Hedef borsa.
            symbol: İşlem çifti.
            limit: Alınacak derinlik seviyesi.

        Returns:
            ccxt orderbook dict — 'bids' ve 'asks' anahtarlarıyla.

        Raises:
            NetworkError: Bağlantı hatası durumunda.
        """
        exchange = self.exchanges[exchange_id]
        try:
            return await exchange.watch_order_book(symbol, limit)
        except (NetworkError, RequestTimeout) as e:
            logger.error(
                f"{exchange_id.value} emir defteri hatası ({symbol}): {e}"
            )
            raise

    def calculate_obi(self, orderbook: dict, levels: int = 5) -> float:
        """Orderbook Imbalance (OBI) oranını hesaplar.

        Alıcı hacminin satıcı hacmine oranını döndürür.
        Değer > 1.0 → alım baskısı, < 1.0 → satış baskısı.

        Args:
            orderbook: ccxt orderbook dict.
            levels: Hesaba katılacak üst seviye sayısı.

        Returns:
            OBI oranı (bid_volume / ask_volume).
        """
        bids = orderbook.get("bids", [])[:levels]
        asks = orderbook.get("asks", [])[:levels]
        bid_vol = sum(b[1] for b in bids) if bids else 0.0
        ask_vol = sum(a[1] for a in asks) if asks else 1.0
        return bid_vol / ask_vol if ask_vol > 0 else 0.0

    # ── Çapraz Borsa Doğrulama ───────────────────────────────────

    def get_cross_exchange_spread(self, symbol: str) -> Optional[float]:
        """Binance ve Coinbase orta fiyatları arasındaki spread'i hesaplar.

        Args:
            symbol: İşlem çifti.

        Returns:
            Oran olarak mutlak spread (örn. 0.0003 = %0.03),
            veya her iki borsadan veri yoksa None.
        """
        binance = self.tickers.get((ExchangeId.BINANCE, symbol))
        coinbase = self.tickers.get((ExchangeId.COINBASE, symbol))
        if binance is None or coinbase is None:
            return None
        mid_b = (binance.bid + binance.ask) / 2
        mid_c = (coinbase.bid + coinbase.ask) / 2
        if mid_b == 0 or mid_c == 0:
            return None
        avg = (mid_b + mid_c) / 2
        return abs(mid_b - mid_c) / avg

    def is_spread_valid(self, symbol: str) -> bool:
        """Çapraz borsa spread'inin %0.05 eşiğinin altında olup olmadığını kontrol eder.

        Args:
            symbol: İşlem çifti.

        Returns:
            True → spread geçerli, False → spread aşıldı veya veri eksik.
        """
        spread = self.get_cross_exchange_spread(symbol)
        if spread is None:
            logger.warning(f"Spread kontrolü başarısız: {symbol} için veri eksik")
            return False
        valid = spread < SPREAD_THRESHOLD
        if not valid:
            logger.info(
                f"Spread REDDEDİLDİ ({symbol}): {spread:.6f} "
                f">= {SPREAD_THRESHOLD}"
            )
        return valid

    # ── Emir Yerleştirme ─────────────────────────────────────────

    async def place_limit_order(
        self,
        exchange_id: ExchangeId,
        symbol: str,
        side: Side,
        amount: float,
        reference_price: float,
    ) -> OrderResult:
        """Kayma önleyici %0.01 fiyat ofseti ile limit emir gönderir.

        BUY emirleri referans fiyatın hafif üstüne,
        SELL emirleri hafif altına yerleştirilir.

        Args:
            exchange_id: Hedef borsa.
            symbol: İşlem çifti.
            side: Emir yönü (BUY/SELL).
            amount: İşlem miktarı.
            reference_price: Ofset hesabı için güncel piyasa fiyatı.

        Returns:
            OrderResult — borsa onay bilgisi.

        Raises:
            InsufficientFunds: Bakiye yetersizse.
            InvalidOrder: Emir parametreleri reddedilirse.
            NetworkError: Bağlantı hatası.
        """
        if side == Side.BUY:
            price = reference_price * (1 + LIMIT_OFFSET)
        else:
            price = reference_price * (1 - LIMIT_OFFSET)

        # Paper futures: gerçek emir göndermeden simüle et
        if self.sandbox and self.market_type == "future":
            import uuid
            order = OrderResult(
                exchange=exchange_id,
                order_id=f"PAPER-{uuid.uuid4().hex[:12]}",
                symbol=symbol,
                side=side,
                price=price,
                amount=amount,
                status="filled",
            )
            direction = "LONG" if side == Side.BUY else "SHORT"
            logger.info(
                f"[PAPER] EMİR SİMÜLE | {exchange_id.value} | {direction} "
                f"{amount:.6f} {symbol} @ {price:.2f}"
            )
            return order

        exchange = self.exchanges[exchange_id]
        try:
            result = await exchange.create_limit_order(
                symbol, side.value, amount, price
            )
            order = OrderResult(
                exchange=exchange_id,
                order_id=str(result.get("id", "")),
                symbol=symbol,
                side=side,
                price=price,
                amount=amount,
                status=str(result.get("status", "unknown")),
            )
            logger.info(
                f"EMİR GÖNDERİLDİ | {exchange_id.value} | {side.value} "
                f"{amount} {symbol} @ {price:.2f}"
            )
            return order
        except InsufficientFunds as e:
            logger.error(f"Yetersiz bakiye ({exchange_id.value}): {e}")
            raise
        except InvalidOrder as e:
            logger.error(f"Geçersiz emir ({exchange_id.value}): {e}")
            raise
        except (NetworkError, RequestTimeout) as e:
            logger.error(f"Emir gönderme ağ hatası: {e}")
            raise

    # ── Bakiye ───────────────────────────────────────────────────

    async def fetch_balance(self, exchange_id: ExchangeId) -> dict[str, float]:
        """Borsadaki serbest bakiyeleri sorgular.

        Args:
            exchange_id: Hedef borsa.

        Returns:
            Para birimi → serbest bakiye eşlemesi (örn. {"USDT": 1500.0}).

        Raises:
            NetworkError: Bağlantı hatası.
        """
        # Paper futures: simüle edilmiş bakiye döndür
        if self.sandbox and self.market_type == "future":
            paper_balance = float(os.getenv("PAPER_BALANCE", "200"))
            logger.debug(f"[PAPER] Simüle bakiye: {paper_balance} USDT")
            return {"USDT": paper_balance}

        exchange = self.exchanges[exchange_id]
        try:
            raw = await exchange.fetch_balance()
            free: dict = raw.get("free", {})
            return {k: float(v) for k, v in free.items() if float(v) > 0}
        except (NetworkError, RequestTimeout) as e:
            logger.error(f"Bakiye sorgulama hatası ({exchange_id.value}): {e}")
            raise

    # ── Sağlık İzleme ───────────────────────────────────────────

    async def ping(self, exchange_id: ExchangeId) -> float:
        """Borsaya gidiş-dönüş gecikmesini ölçer.

        Args:
            exchange_id: Hedef borsa.

        Returns:
            Gecikme (milisaniye). Hata durumunda -1.0.
        """
        exchange = self.exchanges[exchange_id]
        start = time.monotonic()
        try:
            await exchange.fetch_time()
            latency = (time.monotonic() - start) * 1000
            self.health[exchange_id] = ExchangeHealth(
                exchange=exchange_id,
                ping_ms=latency,
                connected=True,
                last_heartbeat=int(time.time() * 1000),
            )
            return latency
        except (NetworkError, RequestTimeout) as e:
            self.health[exchange_id].connected = False
            logger.warning(f"Ping başarısız ({exchange_id.value}): {e}")
            return -1.0

    async def health_check_loop(self) -> None:
        """Periyodik olarak tüm borsalara ping atar.

        self._running temizlenene kadar HEALTH_PING_INTERVAL aralıkla çalışır.
        """
        self._running.set()
        while self._running.is_set():
            for ex_id in self.exchanges:
                latency = await self.ping(ex_id)
                if latency >= 0:
                    logger.debug(f"{ex_id.value} ping: {latency:.1f}ms")
            await asyncio.sleep(HEALTH_PING_INTERVAL)

    def get_health_snapshot(self) -> dict[str, dict]:
        """Tüm borsaların sağlık verisi — status.json exportu için.

        Returns:
            Borsa adı → {ping_ms, connected, last_heartbeat} eşlemesi.
        """
        return {
            ex_id.value: {
                "ping_ms": h.ping_ms,
                "connected": h.connected,
                "last_heartbeat": h.last_heartbeat,
            }
            for ex_id, h in self.health.items()
        }

    # ── Futures Desteği ───────────────────────────────────────

    async def set_leverage(
        self, exchange_id: ExchangeId, symbol: str, leverage: int
    ) -> bool:
        """Futures kaldıraç oranını ayarlar.

        Args:
            exchange_id: Hedef borsa.
            symbol: İşlem çifti.
            leverage: Kaldıraç oranı (1-125).

        Returns:
            True ise başarılı.
        """
        exchange = self.exchanges.get(exchange_id)
        if exchange is None:
            return False

        # Paper futures: gerçek API çağrısı yapmadan simüle et
        if self.sandbox and self.market_type == "future":
            self.leverage = leverage
            logger.info(
                f"[PAPER] Kaldıraç ayarlandı: {exchange_id.value} {symbol} → {leverage}x"
            )
            return True

        try:
            await exchange.set_leverage(leverage, symbol)
            self.leverage = leverage
            logger.info(
                f"Kaldıraç ayarlandı: {exchange_id.value} {symbol} → {leverage}x"
            )
            return True
        except Exception as e:
            logger.error(f"Kaldıraç ayarlama hatası: {e}")
            return False

    async def set_margin_mode(
        self, exchange_id: ExchangeId, symbol: str, margin_mode: str = "isolated"
    ) -> bool:
        """Margin modunu ayarlar (cross/isolated).

        Args:
            exchange_id: Hedef borsa.
            symbol: İşlem çifti.
            margin_mode: "cross" veya "isolated".

        Returns:
            True ise başarılı.
        """
        exchange = self.exchanges.get(exchange_id)
        if exchange is None:
            return False

        # Paper futures: gerçek API çağrısı yapmadan simüle et
        if self.sandbox and self.market_type == "future":
            logger.info(
                f"[PAPER] Margin modu: {exchange_id.value} {symbol} → {margin_mode}"
            )
            return True

        try:
            await exchange.set_margin_mode(margin_mode, symbol)
            logger.info(
                f"Margin modu: {exchange_id.value} {symbol} → {margin_mode}"
            )
            return True
        except Exception as e:
            # Bazı borsalarda zaten o modda olunca hata verir
            logger.warning(f"Margin modu ayarı: {e}")
            return False

    # ── Top Volume Coinler ────────────────────────────────────

    async def fetch_top_volume_symbols(
        self, exchange_id: ExchangeId, quote: str = "USDT", limit: int = 10
    ) -> list[dict]:
        """Hacim sıralamasına göre en yüksek N coini döndürür.

        Args:
            exchange_id: Hedef borsa.
            quote: Karşı para birimi (varsayılan USDT).
            limit: Döndürülecek coin sayısı.

        Returns:
            [{symbol, volume_24h, last_price, change_pct}, ...] listesi.
        """
        if exchange_id not in self.exchanges:
            return []

        # REST instance kullan (ccxt.pro session sorunu önlenir)
        if self.market_type == "future" and exchange_id == ExchangeId.BINANCE:
            exchange_class = getattr(ccxt_async, "binanceusdm")
        else:
            exchange_class = getattr(ccxt_async, exchange_id.value)
        rest = exchange_class({"enableRateLimit": True})
        try:
            tickers = await rest.fetch_tickers()
        except Exception as e:
            logger.error(f"Tickers alınamadı: {e}")
            return []
        finally:
            await rest.close()

        # Quote para birimine göre filtrele
        # Futures: BTC/USDT:USDT, Spot: BTC/USDT
        spot_suffix = f"/{quote}"
        futures_suffix = f"/{quote}:{quote}"
        filtered = []
        for sym, t in tickers.items():
            # Futures sembol ise öncelikli kabul et
            if futures_suffix in sym:
                pass
            elif sym.endswith(spot_suffix) and ":" not in sym:
                pass
            else:
                continue
            vol = t.get("quoteVolume") or 0
            if vol <= 0:
                continue
            filtered.append({
                "symbol": sym,
                "volume_24h": float(vol),
                "last_price": float(t.get("last") or 0),
                "change_pct": float(t.get("percentage") or 0),
            })

        # Hacme göre sırala
        filtered.sort(key=lambda x: x["volume_24h"], reverse=True)
        return filtered[:limit]

from __future__ import annotations

"""
main.py

Kriptobot giriş noktası.
Trading engine + Web dashboard birlikte çalıştırır.

Kullanım:
  python main.py           # Engine + Dashboard (port 8080)
  python main.py --no-web  # Sadece engine (dashboard yok)
"""

import asyncio
import signal
import sys
import threading

import uvicorn
from loguru import logger

from core.engine import TradingEngine
from interface.web import app, set_engine, set_scalp_engine
from scalp.engine import ScalpEngine
from strategies.bollinger import BollingerStrategy
from strategies.consensus import ConsensusEngine
from strategies.ema_cross import EMACrossStrategy
from strategies.linear_regression import LinearRegressionStrategy
from strategies.macd import MACDStrategy
from strategies.orderbook_imbalance import OrderbookImbalanceStrategy
from strategies.rsi import RSIStrategy
from strategies.volume_spike import VolumeSpikeStrategy
from strategies.vwap import VWAPStrategy

DASHBOARD_PORT = 8080

# ── Strateji Ağırlıkları ──────────────────────────────────────────
# Her strateji bir puan verir: weight × confidence
# Toplam puan eşiği geçerse (BUY≥3.0 veya SELL≥3.0) işlem açılır.
#
# Ağırlık mantığı:
#   Trend (EMA, MACD)        → 1.5  (trend teyidi güçlü)
#   Mean Reversion (LR, BB)  → 1.0  (geri dönüş sinyalleri)
#   Momentum (RSI)           → 1.2  (aşırı alım/satım)
#   Hacim (OBI, VWAP, VolS)  → 0.8  (destek göstergesi)
STRATEGY_WEIGHTS = {
    "EMA_CROSS": 1.5,
    "MACD": 1.5,
    "LIN_REG": 1.0,
    "BOLL": 1.0,
    "RSI": 1.2,
    "OBI": 0.8,
    "VWAP": 0.8,
    "VOL_SPIKE": 0.8,
}

BUY_THRESHOLD = 2.0
SELL_THRESHOLD = 2.0


def build_engine() -> TradingEngine:
    """Strateji listesi, consensus motoru ve TradingEngine oluşturur.

    8 strateji consensus motoruna ağırlıklarıyla eklenir.
    Toplam puan eşiği geçince (BUY≥4.5 / SELL≥4.5) işlem açılır.
    Multi-timeframe: 5m analiz → 1m giriş. Kaldıraç otomatik.

    Returns:
        Yapılandırılmış TradingEngine instance.
    """
    # Tüm stratejiler
    all_strategies = [
        EMACrossStrategy(fast_period=9, slow_period=21),
        MACDStrategy(fast_period=12, slow_period=26, signal_period=9),
        LinearRegressionStrategy(period=100, std_multiplier=2.0),
        BollingerStrategy(period=20, std_dev=2.0),
        RSIStrategy(period=14, overbought=70, oversold=30),
        OrderbookImbalanceStrategy(buy_threshold=1.5, sell_threshold=0.6),
        VWAPStrategy(deviation_pct=0.5),
        VolumeSpikeStrategy(lookback=20, spike_multiplier=2.0),
    ]

    # Consensus motoru
    consensus = ConsensusEngine(
        buy_threshold=BUY_THRESHOLD,
        sell_threshold=SELL_THRESHOLD,
    )
    for strategy in all_strategies:
        weight = STRATEGY_WEIGHTS.get(strategy.name, 1.0)
        consensus.add_strategy(strategy, weight)

    engine = TradingEngine(
        symbol="BTC/USDT:USDT",
        strategies=all_strategies,
        consensus_engine=consensus,
        market_type="future",
        leverage=5,
        analysis_timeframe="15m",
        entry_timeframe="5m",
        auto_leverage=True,
        max_leverage=20,
    )

    return engine


def build_scalp_engine(exchange_manager) -> ScalpEngine:
    """Scalp engine oluşturur (normal engine'den tamamen bağımsız).

    Normal engine'in exchange_manager'ını paylaşır (aynı WebSocket bağlantıları).
    Kendi bakiyesi ($200), stratejileri ve state dosyası var.
    """
    # Normal engine ile aynı coinleri takip et
    scalp = ScalpEngine(
        exchange_manager=exchange_manager,
        symbols=None,  # start() içinde default atanır
        leverage=20,
    )
    return scalp


async def run_with_dashboard() -> None:
    """Engine + Scalp Engine + Web Dashboard birlikte çalıştırır.

    Uvicorn ayrı thread'de çalışır — ccxt.pro WebSocket döngülerinin
    ana event loop'u meşgul etmesi dashboard'u bloke etmesin diye.
    """
    engine = build_engine()
    set_engine(engine)

    # Uvicorn'u ayrı thread'de başlat (kendi event loop'unda)
    config = uvicorn.Config(
        app,
        host="0.0.0.0",
        port=DASHBOARD_PORT,
        log_level="warning",
    )
    server = uvicorn.Server(config)

    web_thread = threading.Thread(
        target=server.run,
        name="dashboard-thread",
        daemon=True,
    )
    web_thread.start()
    logger.info(f"Dashboard: http://localhost:{DASHBOARD_PORT}")
    logger.info(f"Scalp Dashboard: http://localhost:{DASHBOARD_PORT}/scalp")

    # Normal engine başlat → exchange_manager hazır olsun
    # Sonra scalp engine'i de başlat (aynı exchange_manager paylaşılır)
    scalp_engine = build_scalp_engine(engine.exchange_manager)

    # Scalp'a normal engine'in coinlerini de ekle
    for symbol in engine.symbols:
        scalp_engine.add_symbol(symbol)

    set_scalp_engine(scalp_engine)

    # Her iki engine'i paralel çalıştır — ölürse yeniden başlat
    max_restarts = 20
    restart_count = 0

    while restart_count < max_restarts:
        results = await asyncio.gather(
            engine.start(),
            scalp_engine.start(),
            return_exceptions=True,
        )

        # Eğer hata varsa logla
        for i, r in enumerate(results):
            name = "Normal Engine" if i == 0 else "Scalp Engine"
            if isinstance(r, Exception):
                logger.error(f"[MAIN] {name} hata ile durdu: {r}")

        restart_count += 1
        logger.warning(
            f"[MAIN] Engine'ler durdu, yeniden başlatılıyor... "
            f"({restart_count}/{max_restarts})"
        )
        await asyncio.sleep(5.0)


async def run_engine_only() -> None:
    """Sadece engine çalıştırır (dashboard yok)."""
    engine = build_engine()

    loop = asyncio.get_event_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(
            sig,
            lambda: asyncio.create_task(engine.stop()),
        )

    await engine.start()


def main() -> None:
    """Senkron giriş noktası."""
    no_web = "--no-web" in sys.argv

    logger.info("Kriptobot başlatılıyor...")

    try:
        if no_web:
            logger.info("Mod: Sadece Engine (dashboard kapalı)")
            asyncio.run(run_engine_only())
        else:
            logger.info(f"Mod: Engine + Dashboard (port {DASHBOARD_PORT})")
            asyncio.run(run_with_dashboard())
    except KeyboardInterrupt:
        logger.info("Kullanıcı tarafından durduruldu.")
    except Exception as e:
        logger.critical(f"Kritik hata: {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()

"""
utils/logger.py

Loguru tabanlı merkezi loglama yapılandırması.
Karar defteri formatı: [ZAMAN] [SINYAL] [BORSA_VERISI] [KARAR] [NEDEN]
"""

import sys

from loguru import logger

# Varsayılan loguru handler'ını kaldır
logger.remove()

# Konsol çıktısı — INFO ve üzeri
logger.add(
    sys.stderr,
    level="INFO",
    format=(
        "<green>{time:YYYY-MM-DD HH:mm:ss.SSS}</green> | "
        "<level>{level: <8}</level> | "
        "<cyan>{name}</cyan>:<cyan>{function}</cyan>:<cyan>{line}</cyan> | "
        "<level>{message}</level>"
    ),
)

# Dosya çıktısı — DEBUG ve üzeri, rotasyonlu
logger.add(
    "logs/bot.log",
    level="DEBUG",
    rotation="10 MB",
    retention="7 days",
    compression="zip",
    format=(
        "{time:YYYY-MM-DD HH:mm:ss.SSS} | "
        "{level: <8} | "
        "{name}:{function}:{line} | "
        "{message}"
    ),
)


def decision_log(
    signal: str,
    exchange_data: str,
    decision: str,
    reason: str,
) -> None:
    """
    Botun verdiği kararları standart formatta loglar.

    Args:
        signal: Sinyal bilgisi (örn. "EMA_CROSS_UP BTC/USDT").
        exchange_data: Borsa verisi özeti (örn. "BIN:67450.2 CB:67448.8").
        decision: Karar (AL / SAT / RED).
        reason: Kararın nedeni.

    Returns:
        None
    """
    logger.info(
        f"[SINYAL: {signal}] "
        f"[BORSA: {exchange_data}] "
        f"[KARAR: {decision}] "
        f"[NEDEN: {reason}]"
    )

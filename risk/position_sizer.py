from __future__ import annotations

"""
risk/position_sizer.py

%2 kuralına dayalı pozisyon boyutu hesaplayıcısı.
Formül: Boyut = (Kasa * Risk%) / (Giriş_Fiyatı - Stop_Loss_Fiyatı)
"""

from loguru import logger

# ── Sabitler ─────────────────────────────────────────────────────
DEFAULT_RISK_PCT: float = 0.02  # Tek işlemde maks risk: %2
MIN_POSITION_SIZE: float = 0.00001  # Minimum pozisyon miktarı


def calculate_position_size(
    balance: float,
    entry_price: float,
    stop_loss_price: float,
    risk_pct: float = DEFAULT_RISK_PCT,
) -> float:
    """Pozisyon boyutunu %2 kuralına göre hesaplar.

    Formül: Boyut = (Kasa * Risk%) / |Giriş - StopLoss|

    Args:
        balance: Toplam kullanılabilir bakiye (USDT).
        entry_price: Planlanan giriş fiyatı.
        stop_loss_price: Stop-loss fiyatı.
        risk_pct: Risk yüzdesi (varsayılan %2 = 0.02).

    Returns:
        Hesaplanan pozisyon miktarı (coin cinsinden).
        Geçersiz girdi durumunda 0.0.

    Examples:
        >>> calculate_position_size(10000, 70000, 69300)
        0.02857...
        # 10000 * 0.02 = 200 USDT risk / 700 USDT fark = 0.2857 coin
    """
    if balance <= 0:
        logger.warning("Pozisyon hesaplanamadı: bakiye <= 0")
        return 0.0

    if entry_price <= 0 or stop_loss_price <= 0:
        logger.warning("Pozisyon hesaplanamadı: fiyat <= 0")
        return 0.0

    price_diff = abs(entry_price - stop_loss_price)
    if price_diff == 0:
        logger.warning("Pozisyon hesaplanamadı: giriş ve SL fiyatı aynı")
        return 0.0

    risk_amount = balance * risk_pct
    size = risk_amount / price_diff

    if size < MIN_POSITION_SIZE:
        logger.warning(
            f"Hesaplanan boyut çok küçük: {size:.8f} < {MIN_POSITION_SIZE}"
        )
        return 0.0

    logger.debug(
        f"Pozisyon boyutu: {size:.6f} | "
        f"Risk: {risk_amount:.2f} USDT | "
        f"Fark: {price_diff:.2f} | "
        f"Bakiye: {balance:.2f}"
    )
    return size


def calculate_risk_amount(
    balance: float,
    risk_pct: float = DEFAULT_RISK_PCT,
) -> float:
    """Tek işlemde riske edilecek maksimum tutarı hesaplar.

    Args:
        balance: Toplam kullanılabilir bakiye (USDT).
        risk_pct: Risk yüzdesi (varsayılan %2).

    Returns:
        Riske edilecek tutar (USDT).
    """
    if balance <= 0:
        return 0.0
    return balance * risk_pct


def calculate_stop_loss(
    entry_price: float,
    is_long: bool,
    atr: float,
    multiplier: float = 1.5,
    candles: list[dict] | None = None,
) -> float:
    """Akıllı SL: Destek/direnç + ATR ile stop-loss hesaplar.

    Öncelik sırası:
    1. Son N mumdan swing low/high bul (yapısal destek/direnç)
    2. Swing seviyesinin altına/üstüne ATR×0.3 buffer ekle
    3. Swing bulunamazsa fallback: ATR × multiplier

    Args:
        entry_price: Giriş fiyatı.
        is_long: True ise long, False ise short.
        atr: Average True Range değeri.
        multiplier: Fallback ATR çarpanı.
        candles: OHLCV mum verileri (dict listesi: open, high, low, close).

    Returns:
        Stop-loss fiyatı.
    """
    atr_sl = entry_price - atr * multiplier if is_long else entry_price + atr * multiplier
    buffer = atr * 0.3  # Swing seviyesinin biraz dışı

    if not candles or len(candles) < 10:
        return atr_sl

    lookback = min(len(candles), 30)
    recent = candles[-lookback:]

    if is_long:
        # LONG: Son N mumun en düşük dibi = destek
        swing_low = min(c["low"] for c in recent)
        # Destek altına buffer kadar SL koy
        struct_sl = swing_low - buffer

        # Çok uzak olmasın — max ATR×3 mesafe
        min_sl = entry_price - atr * 3
        struct_sl = max(struct_sl, min_sl)

        # Çok yakın olmasın — min ATR×0.5 mesafe
        max_sl = entry_price - atr * 0.5
        struct_sl = min(struct_sl, max_sl)

        sl = struct_sl
    else:
        # SHORT: Son N mumun en yüksek tepe = direnç
        swing_high = max(c["high"] for c in recent)
        struct_sl = swing_high + buffer

        max_sl = entry_price + atr * 3
        struct_sl = min(struct_sl, max_sl)

        min_sl = entry_price + atr * 0.5
        struct_sl = max(struct_sl, min_sl)

        sl = struct_sl

    # Hard limit: SL entry'den max %3.0 uzakta olabilir (15m+5m timeframe için)
    max_sl_distance = entry_price * 0.03
    if abs(entry_price - sl) > max_sl_distance:
        if is_long:
            sl = entry_price - max_sl_distance
        else:
            sl = entry_price + max_sl_distance

    logger.debug(
        f"Akıllı SL: {'LONG' if is_long else 'SHORT'} | "
        f"ATR SL: {atr_sl:.6f} | Yapısal SL: {sl:.6f} | "
        f"Mesafe: {abs(entry_price - sl) / entry_price * 100:.2f}%"
    )
    return sl


def calculate_take_profit(
    entry_price: float,
    stop_loss_price: float,
    rr_ratio: float = 2.0,
    candles: list[dict] | None = None,
    is_long: bool = True,
    atr: float = 0.0,
) -> float:
    """Akıllı TP: Direnç/destek + R:R oranı ile take-profit hesaplar.

    Öncelik sırası:
    1. R:R oranı ile temel TP hesapla (min 1:2)
    2. Son mumlardan swing high/low bul (hedef seviye)
    3. Bollinger üst/alt band hesapla
    4. En yakın gerçekçi hedefi seç

    Args:
        entry_price: Giriş fiyatı.
        stop_loss_price: Stop-loss fiyatı.
        rr_ratio: Risk/Ödül oranı (varsayılan 2.0).
        candles: OHLCV mum verileri.
        is_long: Yön.
        atr: ATR değeri.

    Returns:
        Take-profit fiyatı.
    """
    risk_distance = abs(entry_price - stop_loss_price)
    # Temel R:R TP
    if entry_price > stop_loss_price:
        rr_tp = entry_price + (risk_distance * rr_ratio)
    else:
        rr_tp = entry_price - (risk_distance * rr_ratio)

    if not candles or len(candles) < 20:
        return rr_tp

    lookback = min(len(candles), 50)
    recent = candles[-lookback:]
    closes = [c["close"] for c in recent]

    # Bollinger Band (20, 2.0)
    bb_period = min(20, len(closes))
    bb_closes = closes[-bb_period:]
    bb_mean = sum(bb_closes) / len(bb_closes)
    bb_std = (sum((c - bb_mean) ** 2 for c in bb_closes) / len(bb_closes)) ** 0.5
    bb_upper = bb_mean + bb_std * 2
    bb_lower = bb_mean - bb_std * 2

    candidates = [rr_tp]

    if is_long:
        # Hedefler: swing high, Bollinger üst
        swing_high = max(c["high"] for c in recent)
        if swing_high > entry_price:
            candidates.append(swing_high)
        if bb_upper > entry_price:
            candidates.append(bb_upper)
        # En az 1:1.5 R:R olan en yakın hedefi seç
        min_tp = entry_price + risk_distance * 1.5
        valid = [c for c in candidates if c >= min_tp]
        tp = min(valid) if valid else rr_tp
    else:
        swing_low = min(c["low"] for c in recent)
        if swing_low < entry_price:
            candidates.append(swing_low)
        if bb_lower < entry_price:
            candidates.append(bb_lower)
        max_tp = entry_price - risk_distance * 1.5
        valid = [c for c in candidates if c <= max_tp]
        tp = max(valid) if valid else rr_tp

    logger.debug(
        f"Akıllı TP: {'LONG' if is_long else 'SHORT'} | "
        f"R:R TP: {rr_tp:.6f} | Seçilen TP: {tp:.6f} | "
        f"Hedef: {abs(tp - entry_price) / entry_price * 100:.2f}%"
    )
    return tp


def calculate_auto_leverage(
    atr: float,
    price: float,
    confidence: float,
    max_leverage: int = 20,
    min_leverage: int = 10,
) -> int:
    """Volatilite ve consensus güvenine göre otomatik kaldıraç hesaplar.

    Düşük volatilite + yüksek güven → yüksek kaldıraç
    Yüksek volatilite + düşük güven → düşük kaldıraç

    Args:
        atr: Average True Range değeri.
        price: Güncel fiyat.
        confidence: Consensus güven skoru (0.0 - 1.0).
        max_leverage: Maksimum kaldıraç.
        min_leverage: Minimum kaldıraç.

    Returns:
        Hesaplanan kaldıraç oranı (int).
    """
    if price <= 0 or atr <= 0:
        return min_leverage

    vol_pct = atr / price * 100

    if vol_pct < 0.5:
        base_lev = 20
    elif vol_pct < 1.5:
        base_lev = 15
    else:
        base_lev = 10

    # Güven ile ölçekle (minimum 0.6 güven etkisi)
    effective_confidence = max(confidence, 0.6)
    final_lev = int(base_lev * effective_confidence)

    result = max(min_leverage, min(final_lev, max_leverage))

    logger.debug(
        f"Oto-kaldıraç: vol={vol_pct:.2f}% base={base_lev} "
        f"conf={confidence:.2f} → {result}x"
    )
    return result

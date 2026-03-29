from __future__ import annotations

"""
scalp/strategies.py

Scalp trading stratejileri — 1m timeframe, hızlı giriş-çıkış.

Stratejiler:
  1. RSI Scalp      — RSI aşırı bölge + mum teyidi
  2. EMA Micro      — 3/8 EMA kesişim + momentum teyidi
  3. BB Squeeze     — Bollinger sıkışma + kırılım
  4. VWAP Deviation — VWAP'tan sapma → ortalamaya dönüş
  5. Momentum Burst — Anlık fiyat ivmesi + hacim teyidi
  6. Volume Pop     — Hacim patlaması + yön
  7. Candle Pattern — Pin bar, engulfing → dönüş sinyali
"""

from dataclasses import dataclass
from enum import Enum
from typing import Optional

import statistics


class ScalpSignal(str, Enum):
    """Scalp sinyal türleri."""
    LONG = "LONG"
    SHORT = "SHORT"
    HOLD = "HOLD"


@dataclass
class ScalpResult:
    """Bir scalp stratejisinin sonucu."""
    signal: ScalpSignal
    confidence: float  # 0.0 - 1.0
    reason: str
    entry_price: Optional[float] = None
    strategy_name: str = ""


# ── RSI Scalp ──────────────────────────────────────────────────────

class RSIScalpStrategy:
    """RSI aşırı bölge + mum teyidi.

    RSI < 25 + son mum bullish → LONG
    RSI > 75 + son mum bearish → SHORT
    Sadece RSI yetmez, mum teyidi şart (false signal azalt).
    """

    name = "RSI_SCALP"

    def __init__(self, period: int = 7, oversold: float = 25.0, overbought: float = 75.0):
        self.period = period
        self.oversold = oversold
        self.overbought = overbought

    def analyze(self, candles: list[dict]) -> ScalpResult:
        if len(candles) < self.period + 2:
            return ScalpResult(ScalpSignal.HOLD, 0.0, "Yetersiz veri", strategy_name=self.name)

        closes = [c["close"] for c in candles]
        rsi = self._rsi(closes, self.period)
        if rsi is None:
            return ScalpResult(ScalpSignal.HOLD, 0.0, "RSI hesaplanamadı", strategy_name=self.name)

        price = closes[-1]
        last_candle = candles[-1]
        is_bullish = last_candle["close"] > last_candle["open"]
        is_bearish = last_candle["close"] < last_candle["open"]

        # Aşırı satım + bullish mum teyidi → LONG
        if rsi <= self.oversold and is_bullish:
            conf = min((self.oversold - rsi) / self.oversold, 1.0)
            return ScalpResult(
                ScalpSignal.LONG, max(conf, 0.4),
                f"RSI aşırı satım: {rsi:.1f} + bullish mum",
                entry_price=price, strategy_name=self.name,
            )

        # Aşırı alım + bearish mum teyidi → SHORT
        if rsi >= self.overbought and is_bearish:
            conf = min((rsi - self.overbought) / (100 - self.overbought), 1.0)
            return ScalpResult(
                ScalpSignal.SHORT, max(conf, 0.4),
                f"RSI aşırı alım: {rsi:.1f} + bearish mum",
                entry_price=price, strategy_name=self.name,
            )

        return ScalpResult(ScalpSignal.HOLD, 0.0, f"RSI nötr: {rsi:.1f}", strategy_name=self.name)

    @staticmethod
    def _rsi(closes: list[float], period: int) -> Optional[float]:
        if len(closes) < period + 1:
            return None
        changes = [closes[i] - closes[i - 1] for i in range(1, len(closes))]
        gains = [max(c, 0) for c in changes[:period]]
        losses = [abs(min(c, 0)) for c in changes[:period]]
        avg_gain = sum(gains) / period
        avg_loss = sum(losses) / period
        for c in changes[period:]:
            avg_gain = (avg_gain * (period - 1) + max(c, 0)) / period
            avg_loss = (avg_loss * (period - 1) + abs(min(c, 0))) / period
        if avg_loss == 0:
            return 100.0
        rs = avg_gain / avg_loss
        return 100 - (100 / (1 + rs))


# ── EMA Micro Cross ───────────────────────────────────────────────

class EMAMicroStrategy:
    """3/8 EMA kesişim + momentum teyidi.

    Sadece yeni kesişimlerde sinyal verir.
    Momentum teyidi: kesişim yönünde son mum gövdesi büyük olmalı.
    """

    name = "EMA_MICRO"

    def __init__(self, fast: int = 3, slow: int = 8):
        self.fast = fast
        self.slow = slow

    def analyze(self, candles: list[dict]) -> ScalpResult:
        if len(candles) < self.slow + 2:
            return ScalpResult(ScalpSignal.HOLD, 0.0, "Yetersiz veri", strategy_name=self.name)

        closes = [c["close"] for c in candles]
        fast_ema = self._ema(closes, self.fast)
        slow_ema = self._ema(closes, self.slow)
        price = closes[-1]

        if len(fast_ema) < 2 or len(slow_ema) < 2:
            return ScalpResult(ScalpSignal.HOLD, 0.0, "EMA hesaplanamadı", strategy_name=self.name)

        curr_fast, prev_fast = fast_ema[-1], fast_ema[-2]
        curr_slow, prev_slow = slow_ema[-1], slow_ema[-2]

        # Son mum gövde büyüklüğü (momentum teyidi)
        last = candles[-1]
        body_pct = abs(last["close"] - last["open"]) / last["open"] * 100 if last["open"] > 0 else 0

        # Yukarı kesişim → LONG (gövde teyidi: son mum bullish + body > 0.05%)
        if prev_fast <= prev_slow and curr_fast > curr_slow:
            gap = abs(curr_fast - curr_slow) / curr_slow if curr_slow > 0 else 0
            conf = min(gap * 500, 1.0)
            if last["close"] > last["open"] and body_pct > 0.05:
                conf = min(conf + 0.2, 1.0)
            return ScalpResult(
                ScalpSignal.LONG, max(conf, 0.3),
                f"EMA {self.fast}/{self.slow} yukarı kesişim",
                entry_price=price, strategy_name=self.name,
            )

        # Aşağı kesişim → SHORT
        if prev_fast >= prev_slow and curr_fast < curr_slow:
            gap = abs(curr_slow - curr_fast) / curr_slow if curr_slow > 0 else 0
            conf = min(gap * 500, 1.0)
            if last["close"] < last["open"] and body_pct > 0.05:
                conf = min(conf + 0.2, 1.0)
            return ScalpResult(
                ScalpSignal.SHORT, max(conf, 0.3),
                f"EMA {self.fast}/{self.slow} aşağı kesişim",
                entry_price=price, strategy_name=self.name,
            )

        return ScalpResult(ScalpSignal.HOLD, 0.0, "EMA kesişim yok", strategy_name=self.name)

    @staticmethod
    def _ema(data: list[float], period: int) -> list[float]:
        if len(data) < period:
            return []
        k = 2 / (period + 1)
        ema_vals = [sum(data[:period]) / period]
        for price in data[period:]:
            ema_vals.append(price * k + ema_vals[-1] * (1 - k))
        return ema_vals


# ── Bollinger Squeeze ──────────────────────────────────────────────

class BBSqueezeStrategy:
    """Bollinger Band sıkışma + kırılım.

    BB daralır (squeeze) → kırılım yönünde gir.
    Kırılım teyidi: son 2 mum aynı yönde olmalı.
    """

    name = "BB_SQUEEZE"

    def __init__(self, period: int = 15, std_dev: float = 2.0, squeeze_threshold: float = 0.003):
        self.period = period
        self.std_dev = std_dev
        self.squeeze_threshold = squeeze_threshold

    def analyze(self, candles: list[dict]) -> ScalpResult:
        if len(candles) < self.period + 2:
            return ScalpResult(ScalpSignal.HOLD, 0.0, "Yetersiz veri", strategy_name=self.name)

        closes = [c["close"] for c in candles]
        price = closes[-1]

        sma = sum(closes[-self.period:]) / self.period
        std = statistics.stdev(closes[-self.period:])
        upper = sma + self.std_dev * std
        lower = sma - self.std_dev * std
        bb_width = (upper - lower) / sma if sma > 0 else 0

        # Son 2 mum teyidi
        last2_bullish = all(c["close"] > c["open"] for c in candles[-2:])
        last2_bearish = all(c["close"] < c["open"] for c in candles[-2:])

        # Üst band kırılımı + bullish teyit → LONG
        if price > upper and last2_bullish:
            conf = min((price - upper) / (upper - sma) if (upper - sma) > 0 else 0, 1.0)
            if bb_width < self.squeeze_threshold:
                conf = min(conf + 0.3, 1.0)
            return ScalpResult(
                ScalpSignal.LONG, max(conf, 0.3),
                f"BB üst kırılım (width: {bb_width:.4f})",
                entry_price=price, strategy_name=self.name,
            )

        # Alt band kırılımı + bearish teyit → SHORT
        if price < lower and last2_bearish:
            conf = min((lower - price) / (sma - lower) if (sma - lower) > 0 else 0, 1.0)
            if bb_width < self.squeeze_threshold:
                conf = min(conf + 0.3, 1.0)
            return ScalpResult(
                ScalpSignal.SHORT, max(conf, 0.3),
                f"BB alt kırılım (width: {bb_width:.4f})",
                entry_price=price, strategy_name=self.name,
            )

        return ScalpResult(ScalpSignal.HOLD, 0.0, f"BB nötr (width: {bb_width:.4f})", strategy_name=self.name)


# ── VWAP Deviation ────────────────────────────────────────────────

class VWAPDeviationStrategy:
    """VWAP'tan sapma → ortalamaya dönüş (mean reversion).

    Fiyat VWAP'ın %0.3+ altına düşerse → LONG (ortalamaya dönüş)
    Fiyat VWAP'ın %0.3+ üstüne çıkarsa → SHORT (ortalamaya dönüş)
    Scalp'ta çok etkili — fiyat her zaman VWAP'a döner.
    """

    name = "VWAP_DEV"

    def __init__(self, deviation_pct: float = 0.3):
        self.deviation_pct = deviation_pct / 100  # %0.3

    def analyze(self, candles: list[dict]) -> ScalpResult:
        if len(candles) < 10:
            return ScalpResult(ScalpSignal.HOLD, 0.0, "Yetersiz veri", strategy_name=self.name)

        # VWAP hesapla (tüm mumlar üzerinden)
        total_pv = 0.0
        total_vol = 0.0
        for c in candles:
            typical = (c["high"] + c["low"] + c["close"]) / 3
            vol = c["volume"]
            total_pv += typical * vol
            total_vol += vol

        if total_vol == 0:
            return ScalpResult(ScalpSignal.HOLD, 0.0, "Hacim yok", strategy_name=self.name)

        vwap = total_pv / total_vol
        price = candles[-1]["close"]
        deviation = (price - vwap) / vwap if vwap > 0 else 0

        # Son mum dönüş sinyali (teyit)
        last = candles[-1]
        is_bullish = last["close"] > last["open"]
        is_bearish = last["close"] < last["open"]

        # Fiyat VWAP altında + bullish mum → LONG (ortalamaya dönüş)
        if deviation < -self.deviation_pct and is_bullish:
            conf = min(abs(deviation) / (self.deviation_pct * 3), 1.0)
            return ScalpResult(
                ScalpSignal.LONG, max(conf, 0.3),
                f"VWAP altı sapma: {deviation:.3%} + dönüş mumu",
                entry_price=price, strategy_name=self.name,
            )

        # Fiyat VWAP üstünde + bearish mum → SHORT (ortalamaya dönüş)
        if deviation > self.deviation_pct and is_bearish:
            conf = min(abs(deviation) / (self.deviation_pct * 3), 1.0)
            return ScalpResult(
                ScalpSignal.SHORT, max(conf, 0.3),
                f"VWAP üstü sapma: {deviation:.3%} + dönüş mumu",
                entry_price=price, strategy_name=self.name,
            )

        return ScalpResult(
            ScalpSignal.HOLD, 0.0,
            f"VWAP sapma: {deviation:.3%}",
            strategy_name=self.name,
        )


# ── Momentum Burst ─────────────────────────────────────────────────

class MomentumBurstStrategy:
    """Anlık fiyat ivmesi + hacim teyidi.

    Son 3 mumda güçlü tek yönlü hareket + hacim ortalamanın üstünde.
    """

    name = "MOMENTUM"

    def __init__(self, lookback: int = 3, min_move_pct: float = 0.2):
        self.lookback = lookback
        self.min_move_pct = min_move_pct  # %0.2 minimum hareket

    def analyze(self, candles: list[dict]) -> ScalpResult:
        if len(candles) < self.lookback + 10:
            return ScalpResult(ScalpSignal.HOLD, 0.0, "Yetersiz veri", strategy_name=self.name)

        recent = candles[-self.lookback:]
        price = recent[-1]["close"]
        start_price = candles[-(self.lookback + 1)]["close"]

        if start_price == 0:
            return ScalpResult(ScalpSignal.HOLD, 0.0, "Geçersiz fiyat", strategy_name=self.name)

        pct_change = (price - start_price) / start_price * 100

        # Hacim teyidi: son 3 mum hacmi > ortalama hacim
        avg_vol = sum(c["volume"] for c in candles[-15:-3]) / 12
        recent_vol = sum(c["volume"] for c in recent) / self.lookback
        vol_ok = recent_vol > avg_vol * 1.2 if avg_vol > 0 else False

        # Tüm mumlar aynı yönde mi?
        bullish_count = sum(1 for c in recent if c["close"] > c["open"])
        bearish_count = sum(1 for c in recent if c["close"] < c["open"])

        # Yukarı momentum + hacim teyidi
        if pct_change >= self.min_move_pct and bullish_count >= self.lookback - 1 and vol_ok:
            conf = min(abs(pct_change) / 0.5, 1.0)
            return ScalpResult(
                ScalpSignal.LONG, conf,
                f"Yukarı momentum: %{pct_change:.2f} + hacim teyidi",
                entry_price=price, strategy_name=self.name,
            )

        # Aşağı momentum + hacim teyidi
        if pct_change <= -self.min_move_pct and bearish_count >= self.lookback - 1 and vol_ok:
            conf = min(abs(pct_change) / 0.5, 1.0)
            return ScalpResult(
                ScalpSignal.SHORT, conf,
                f"Aşağı momentum: %{pct_change:.2f} + hacim teyidi",
                entry_price=price, strategy_name=self.name,
            )

        return ScalpResult(
            ScalpSignal.HOLD, 0.0,
            f"Momentum yok: %{pct_change:.2f}",
            strategy_name=self.name,
        )


# ── Volume Pop ─────────────────────────────────────────────────────

class VolumePopStrategy:
    """Hacim patlaması + yönlü mum + gövde büyüklüğü teyidi.

    Hacim 3x spike + mum gövdesi > %0.1 → güçlü sinyal.
    """

    name = "VOL_POP"

    def __init__(self, lookback: int = 15, spike_multiplier: float = 3.0):
        self.lookback = lookback
        self.spike_multiplier = spike_multiplier

    def analyze(self, candles: list[dict]) -> ScalpResult:
        if len(candles) < self.lookback + 1:
            return ScalpResult(ScalpSignal.HOLD, 0.0, "Yetersiz veri", strategy_name=self.name)

        volumes = [c["volume"] for c in candles[-(self.lookback + 1):-1]]
        avg_vol = sum(volumes) / len(volumes) if volumes else 0

        if avg_vol == 0:
            return ScalpResult(ScalpSignal.HOLD, 0.0, "Hacim verisi yok", strategy_name=self.name)

        current = candles[-1]
        current_vol = current["volume"]
        ratio = current_vol / avg_vol

        if ratio < self.spike_multiplier:
            return ScalpResult(
                ScalpSignal.HOLD, 0.0,
                f"Hacim normal: {ratio:.1f}x",
                strategy_name=self.name,
            )

        # Mum gövde büyüklüğü teyidi
        body_pct = abs(current["close"] - current["open"]) / current["open"] * 100 if current["open"] > 0 else 0
        if body_pct < 0.1:  # Çok küçük gövde → doji, güvenilmez
            return ScalpResult(
                ScalpSignal.HOLD, 0.0,
                f"Hacim spike ({ratio:.1f}x) ama doji",
                strategy_name=self.name,
            )

        conf = min(ratio / 6.0, 1.0)
        price = current["close"]
        is_bullish = current["close"] > current["open"]

        if is_bullish:
            return ScalpResult(
                ScalpSignal.LONG, conf,
                f"Hacim patlaması ({ratio:.1f}x) + bullish",
                entry_price=price, strategy_name=self.name,
            )
        else:
            return ScalpResult(
                ScalpSignal.SHORT, conf,
                f"Hacim patlaması ({ratio:.1f}x) + bearish",
                entry_price=price, strategy_name=self.name,
            )


# ── Candle Pattern ────────────────────────────────────────────────

class CandlePatternStrategy:
    """Mum formasyonları ile dönüş tespiti.

    Pin Bar: Uzun fitil + küçük gövde → dönüş sinyali
    Engulfing: Önceki mumu tamamen yutan mum → güçlü dönüş
    """

    name = "CANDLE_PAT"

    def analyze(self, candles: list[dict]) -> ScalpResult:
        if len(candles) < 3:
            return ScalpResult(ScalpSignal.HOLD, 0.0, "Yetersiz veri", strategy_name=self.name)

        curr = candles[-1]
        prev = candles[-2]
        price = curr["close"]

        # Mum metrikleri
        curr_body = abs(curr["close"] - curr["open"])
        curr_range = curr["high"] - curr["low"]
        curr_upper_wick = curr["high"] - max(curr["close"], curr["open"])
        curr_lower_wick = min(curr["close"], curr["open"]) - curr["low"]

        prev_body = abs(prev["close"] - prev["open"])

        if curr_range == 0:
            return ScalpResult(ScalpSignal.HOLD, 0.0, "Düz mum", strategy_name=self.name)

        body_ratio = curr_body / curr_range

        # ── Bullish Pin Bar: uzun alt fitil, küçük gövde, son mum bullish
        if (body_ratio < 0.35 and
                curr_lower_wick > curr_body * 2.0 and
                curr["close"] > curr["open"]):
            conf = min(curr_lower_wick / curr_range, 0.9)
            return ScalpResult(
                ScalpSignal.LONG, max(conf, 0.4),
                f"Bullish pin bar (fitil: {curr_lower_wick/curr_range:.0%})",
                entry_price=price, strategy_name=self.name,
            )

        # ── Bearish Pin Bar: uzun üst fitil, küçük gövde, son mum bearish
        if (body_ratio < 0.35 and
                curr_upper_wick > curr_body * 2.0 and
                curr["close"] < curr["open"]):
            conf = min(curr_upper_wick / curr_range, 0.9)
            return ScalpResult(
                ScalpSignal.SHORT, max(conf, 0.4),
                f"Bearish pin bar (fitil: {curr_upper_wick/curr_range:.0%})",
                entry_price=price, strategy_name=self.name,
            )

        # ── Bullish Engulfing: önceki bearish + mevcut bullish, mevcut gövde > önceki
        if (prev["close"] < prev["open"] and
                curr["close"] > curr["open"] and
                curr_body > prev_body * 1.2):
            conf = min(curr_body / (prev_body * 2) if prev_body > 0 else 0.5, 0.9)
            return ScalpResult(
                ScalpSignal.LONG, max(conf, 0.4),
                "Bullish engulfing",
                entry_price=price, strategy_name=self.name,
            )

        # ── Bearish Engulfing: önceki bullish + mevcut bearish, mevcut gövde > önceki
        if (prev["close"] > prev["open"] and
                curr["close"] < curr["open"] and
                curr_body > prev_body * 1.2):
            conf = min(curr_body / (prev_body * 2) if prev_body > 0 else 0.5, 0.9)
            return ScalpResult(
                ScalpSignal.SHORT, max(conf, 0.4),
                "Bearish engulfing",
                entry_price=price, strategy_name=self.name,
            )

        return ScalpResult(ScalpSignal.HOLD, 0.0, "Pattern yok", strategy_name=self.name)


# ── Scalp Consensus ────────────────────────────────────────────────

# Strateji ağırlıkları — önem sırasına göre puanlanmış
# Tier 1 (Ana sinyaller — yüksek ağırlık):
#   VWAP sapma ve RSI: Fiyatın nerede olduğunu gösterir, en güvenilir
# Tier 2 (Teyit sinyalleri — orta ağırlık):
#   Momentum ve Candle Pattern: Yön teyidi sağlar
# Tier 3 (Destek sinyalleri — düşük ağırlık):
#   EMA, BB, Volume: Ek filtreleme
SCALP_WEIGHTS = {
    "VWAP_DEV": 2.0,    # Tier 1: VWAP mean reversion — scalp'ın kralı
    "RSI_SCALP": 1.8,   # Tier 1: RSI aşırı bölge — çok güvenilir
    "MOMENTUM": 1.5,    # Tier 2: Momentum — yön teyidi
    "CANDLE_PAT": 1.5,  # Tier 2: Mum formasyonu — dönüş teyidi
    "VOL_POP": 1.2,     # Tier 3: Hacim patlaması — filtreleme
    "EMA_MICRO": 1.0,   # Tier 3: EMA kesişim — trend teyidi
    "BB_SQUEEZE": 1.0,  # Tier 3: BB kırılım — volatilite
}


@dataclass
class ScalpVote:
    """Tek bir scalp stratejisinin oyu."""
    name: str
    signal: ScalpSignal
    confidence: float
    weight: float
    score: float
    reason: str


@dataclass
class ScalpConsensusResult:
    """Scalp consensus sonucu."""
    signal: ScalpSignal
    long_score: float
    short_score: float
    votes: list[ScalpVote]
    best_entry: Optional[float] = None


class ScalpConsensus:
    """Scalp strateji consensus motoru.

    7 stratejinin ağırlıklı puanlarını toplar.
    Minimum 3 stratejinin aynı yöne oy vermesi gerekir.
    """

    def __init__(self, threshold: float = 2.5):
        self.threshold = threshold
        self.strategies: list[tuple] = []

    def add(self, strategy, weight: float = 1.0):
        self.strategies.append((strategy, weight))

    def evaluate(self, candles: list[dict]) -> ScalpConsensusResult:
        votes: list[ScalpVote] = []
        long_score = 0.0
        short_score = 0.0
        best_entry = None
        best_conf = -1.0

        for strategy, weight in self.strategies:
            result = strategy.analyze(candles)
            score = weight * result.confidence

            if result.signal == ScalpSignal.LONG:
                long_score += score
            elif result.signal == ScalpSignal.SHORT:
                short_score += score

            if result.confidence > best_conf and result.entry_price is not None:
                best_conf = result.confidence
                best_entry = result.entry_price

            votes.append(ScalpVote(
                name=strategy.name,
                signal=result.signal,
                confidence=round(result.confidence, 3),
                weight=weight,
                score=round(score, 3),
                reason=result.reason,
            ))

        # Karar — minimum 3 stratejinin aynı yöne oy vermesi + threshold 2.5
        # + consensus clarity: kazanan skor, kaybedenden en az 0.5 puan yüksek olmalı
        long_voters = sum(1 for v in votes if v.signal == ScalpSignal.LONG)
        short_voters = sum(1 for v in votes if v.signal == ScalpSignal.SHORT)

        signal = ScalpSignal.HOLD

        # Consensus clarity — sinyaller birbirine çok yakınsa HOLD
        min_clarity = 0.5  # kazanan skor en az 0.5 puan fark olmalı
        if long_score >= self.threshold and long_score > short_score and long_voters >= 3:
            if (long_score - short_score) >= min_clarity:
                signal = ScalpSignal.LONG
        elif short_score >= self.threshold and short_score > long_score and short_voters >= 3:
            if (short_score - long_score) >= min_clarity:
                signal = ScalpSignal.SHORT

        return ScalpConsensusResult(
            signal=signal,
            long_score=round(long_score, 3),
            short_score=round(short_score, 3),
            votes=votes,
            best_entry=best_entry,
        )


def build_scalp_strategies() -> tuple[list, ScalpConsensus]:
    """Tüm scalp stratejilerini ve consensus motorunu oluşturur."""
    strategies = [
        RSIScalpStrategy(period=7, oversold=25, overbought=75),
        EMAMicroStrategy(fast=3, slow=8),
        BBSqueezeStrategy(period=15, std_dev=2.0, squeeze_threshold=0.003),
        VWAPDeviationStrategy(deviation_pct=0.3),
        MomentumBurstStrategy(lookback=3, min_move_pct=0.2),
        VolumePopStrategy(lookback=15, spike_multiplier=3.0),
        CandlePatternStrategy(),
    ]

    consensus = ScalpConsensus(threshold=2.0)
    for s in strategies:
        weight = SCALP_WEIGHTS.get(s.name, 1.0)
        consensus.add(s, weight)

    return strategies, consensus

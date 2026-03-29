from __future__ import annotations

"""
interface/web.py

FastAPI web sunucusu + WebSocket gerçek zamanlı veri akışı.
Intelligence Desk dashboard'u için backend API sağlar.
"""

import asyncio
import json
import math
import time
from pathlib import Path
from typing import Any

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse
from loguru import logger
from pydantic import BaseModel

from interface.trade_analyzer import TradeAnalyzer

TEMPLATES_DIR = Path(__file__).parent / "templates"

app = FastAPI(title="Kriptobot Intelligence Desk")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# Global referanslar — engine başladığında set edilir
_engine = None
_scalp_engine = None
_analyzer = TradeAnalyzer()


def set_engine(engine: Any) -> None:
    """TradingEngine referansını ayarlar."""
    global _engine
    _engine = engine


def set_scalp_engine(scalp_engine: Any) -> None:
    """ScalpEngine referansını ayarlar."""
    global _scalp_engine
    _scalp_engine = scalp_engine


# ── HTML Sayfa ───────────────────────────────────────────────────


@app.get("/", response_class=HTMLResponse)
async def index():
    """Ana dashboard sayfası."""
    template_path = TEMPLATES_DIR / "dashboard.html"
    return template_path.read_text(encoding="utf-8")


# ── REST API ─────────────────────────────────────────────────────


@app.get("/api/status")
async def get_status():
    """Anlık durum verisi."""
    if _engine is None:
        return {"error": "Engine başlatılmadı"}

    _analyzer.update(_engine.risk_manager.positions)

    return {
        "pnl_tracker": _engine.risk_manager.get_pnl_summary(),
        "exchange_health": _engine.exchange_manager.get_health_snapshot(),
        "tickers": _get_tickers(),
        "stats": _analyzer.get_stats(),
        "open_positions": _get_open_positions(),
        "timestamp": int(time.time() * 1000),
    }


@app.get("/api/trades")
async def get_trades():
    """Son işlemler ve istatistikler."""
    if _engine is None:
        return {"error": "Engine başlatılmadı"}

    _analyzer.update(_engine.risk_manager.positions)

    return {
        "stats": _analyzer.get_stats(),
        "recent": _analyzer.get_recent_trades(20),
        "loss_insights": _analyzer.get_loss_insights(),
    }


@app.get("/api/consensus")
async def get_consensus():
    """Consensus puan tablosu."""
    if _engine is None or _engine.consensus is None:
        return {"error": "Consensus motoru aktif değil"}

    return _engine.consensus.get_scoreboard()


@app.get("/api/orderbook")
async def get_orderbook():
    """Emir defteri özeti."""
    if _engine is None:
        return {"error": "Engine başlatılmadı"}

    try:
        ob = await _engine.exchange_manager.fetch_orderbook(
            _engine.primary_exchange, _engine.symbol, limit=10
        )
        obi = _engine.exchange_manager.calculate_obi(ob, levels=10)
        bids = ob.get("bids", [])[:10]
        asks = ob.get("asks", [])[:10]
        bid_vol = sum(b[1] for b in bids)
        ask_vol = sum(a[1] for a in asks)
        return {
            "obi": round(obi, 4),
            "bid_volume": round(bid_vol, 4),
            "ask_volume": round(ask_vol, 4),
            "bid_pct": round(bid_vol / (bid_vol + ask_vol) * 100, 1) if (bid_vol + ask_vol) > 0 else 50,
            "ask_pct": round(ask_vol / (bid_vol + ask_vol) * 100, 1) if (bid_vol + ask_vol) > 0 else 50,
        }
    except Exception as e:
        return {"error": str(e)}


# ── Pydantic Modeller ─────────────────────────────────────────────


class SymbolRequest(BaseModel):
    symbol: str


class LeverageRequest(BaseModel):
    leverage: int


class TopVolumeRequest(BaseModel):
    limit: int = 10
    quote: str = "USDT"


class ClosePositionRequest(BaseModel):
    position_id: str


# ── Kontrol API ───────────────────────────────────────────────────


@app.get("/api/config")
async def get_config():
    """Motor yapılandırmasını döndürür."""
    if _engine is None:
        return {"error": "Engine başlatılmadı"}
    return _engine.get_config()


@app.post("/api/symbols/add")
async def add_symbol(req: SymbolRequest):
    """Aktif sembol listesine yeni sembol ekler."""
    if _engine is None:
        return {"error": "Engine başlatılmadı"}

    symbol = req.symbol.upper()
    added = _engine.add_symbol(symbol)
    if not added:
        return {"error": f"{symbol} zaten aktif"}

    # Futures ise kaldıraç ve margin ayarla
    if _engine.market_type == "future":
        try:
            await _engine.exchange_manager.set_leverage(
                _engine.primary_exchange, symbol, _engine.leverage
            )
            await _engine.exchange_manager.set_margin_mode(
                _engine.primary_exchange, symbol, "isolated"
            )
        except Exception as e:
            logger.warning(f"Futures ayarı başarısız ({symbol}): {e}")

    return {"ok": True, "symbols": list(_engine.symbols)}


@app.post("/api/symbols/remove")
async def remove_symbol(req: SymbolRequest):
    """Sembolü aktif listeden çıkarır."""
    if _engine is None:
        return {"error": "Engine başlatılmadı"}

    symbol = req.symbol.upper()
    removed = _engine.remove_symbol(symbol)
    if not removed:
        return {"error": f"{symbol} çıkarılamadı (bulunamadı veya son sembol)"}
    return {"ok": True, "symbols": list(_engine.symbols)}


@app.get("/api/top-volume")
async def get_top_volume(limit: int = 10, quote: str = "USDT"):
    """Hacmi en yüksek coinleri döndürür."""
    if _engine is None:
        return {"error": "Engine başlatılmadı"}

    try:
        coins = await _engine.exchange_manager.fetch_top_volume_symbols(
            _engine.primary_exchange, quote=quote, limit=limit,
        )
        return {"coins": coins}
    except Exception as e:
        return {"error": str(e)}


@app.post("/api/leverage")
async def set_leverage(req: LeverageRequest):
    """Kaldıraç oranını değiştirir."""
    if _engine is None:
        return {"error": "Engine başlatılmadı"}

    if req.leverage < 1 or req.leverage > 125:
        return {"error": "Kaldıraç 1-125 arasında olmalı"}

    _engine.leverage = req.leverage
    _engine.exchange_manager.leverage = req.leverage

    # Tüm aktif semboller için kaldıracı güncelle
    errors = []
    for symbol in _engine.symbols:
        try:
            await _engine.exchange_manager.set_leverage(
                _engine.primary_exchange, symbol, req.leverage
            )
        except Exception as e:
            errors.append(f"{symbol}: {e}")

    if errors:
        return {"ok": True, "leverage": req.leverage, "warnings": errors}
    return {"ok": True, "leverage": req.leverage}


@app.post("/api/positions/close")
async def close_position(req: ClosePositionRequest):
    """Açık pozisyonu manuel kapatır."""
    if _engine is None:
        return {"error": "Engine başlatılmadı"}

    pos = None
    for p in _engine.risk_manager.get_open_positions():
        if p.position_id == req.position_id:
            pos = p
            break

    if pos is None:
        return {"error": f"Pozisyon bulunamadı: {req.position_id}"}

    # Güncel fiyatı al
    ticker = _engine.exchange_manager.tickers.get(
        (_engine.primary_exchange, pos.symbol)
    )
    if ticker is None:
        return {"error": f"Ticker verisi yok: {pos.symbol}"}

    exit_price = ticker.last
    _engine.risk_manager.close_position(pos.position_id, exit_price)
    logger.info(f"Pozisyon manuel kapatıldı: {pos.position_id} @ {exit_price}")

    return {
        "ok": True,
        "position_id": pos.position_id,
        "exit_price": exit_price,
        "symbol": pos.symbol,
    }


@app.get("/api/performance")
async def get_performance():
    """Strateji bazlı performans verileri."""
    if _engine is None:
        return {"error": "Engine başlatılmadı"}

    closed = [
        p for p in _engine.risk_manager.positions
        if hasattr(p, "status") and (
            (hasattr(p.status, "value") and p.status.value != "open")
            or (not hasattr(p.status, "value") and p.status != "open")
        )
    ]

    # Strateji bazlı istatistikler
    strategy_stats: dict = {}
    for p in closed:
        name = getattr(p, "strategy_name", "unknown")
        if name not in strategy_stats:
            strategy_stats[name] = {
                "name": name,
                "total": 0,
                "wins": 0,
                "losses": 0,
                "pnl": 0.0,
            }
        s = strategy_stats[name]
        s["total"] += 1
        if p.pnl >= 0:
            s["wins"] += 1
        else:
            s["losses"] += 1
        s["pnl"] += p.pnl

    for s in strategy_stats.values():
        s["pnl"] = round(s["pnl"], 2)
        s["win_rate"] = round(s["wins"] / s["total"] * 100, 1) if s["total"] > 0 else 0

    # Equity curve (bakiye zaman serisi)
    equity_curve = []
    balance = _engine.risk_manager.daily_pnl.starting_balance
    for p in sorted(closed, key=lambda x: getattr(x, "closed_at", 0)):
        balance += p.pnl
        equity_curve.append({
            "time": getattr(p, "closed_at", 0),
            "balance": round(balance, 2),
            "pnl": round(p.pnl, 2),
        })

    return {
        "strategies": list(strategy_stats.values()),
        "equity_curve": equity_curve,
        "total_pnl": round(sum(p.pnl for p in closed), 2),
        "total_trades": len(closed),
    }


@app.post("/api/positions/close-all")
async def close_all_positions():
    """Tüm açık pozisyonları kapatır."""
    if _engine is None:
        return {"error": "Engine başlatılmadı"}

    open_pos = _engine.risk_manager.get_open_positions()
    if not open_pos:
        return {"ok": True, "closed": 0, "message": "Açık pozisyon yok"}

    # Güncel fiyatları topla
    current_prices: dict = {}
    for pos in open_pos:
        ticker = _engine.exchange_manager.tickers.get(
            (_engine.primary_exchange, pos.symbol)
        )
        if ticker is not None:
            current_prices[pos.symbol] = ticker.last
        else:
            # Ticker yoksa fetch dene
            try:
                candles = await _engine.exchange_manager.fetch_ohlcv(
                    _engine.primary_exchange, pos.symbol, "1m", limit=1
                )
                if candles:
                    current_prices[pos.symbol] = candles[-1][4]  # close price
            except Exception:
                pass

    closed = _engine.risk_manager.close_all_positions(current_prices)
    return {"ok": True, "closed": closed}


@app.post("/api/auto-load-coins")
async def auto_load_coins(limit: int = 10):
    """Top hacimli coinleri otomatik yükler."""
    if _engine is None:
        return {"error": "Engine başlatılmadı"}

    added = await _engine.auto_load_top_coins(limit)
    return {"ok": True, "added": added, "symbols": list(_engine.symbols)}


@app.post("/api/auto-trade")
async def toggle_auto_trade():
    """Otomatik al/sat modunu aç/kapat."""
    if _engine is None:
        return {"error": "Engine başlatılmadı"}

    _engine.auto_trade = not _engine.auto_trade
    return {"ok": True, "auto_trade": _engine.auto_trade}


@app.get("/api/analyze-all")
async def analyze_all():
    """Tüm aktif semboller için analiz (cache'den — strateji döngüsü günceller)."""
    if _engine is None:
        return {"error": "Engine başlatılmadı"}

    return {"analyses": _engine._analysis_cache}


@app.get("/api/analyze/{symbol:path}")
async def analyze_symbol(symbol: str):
    """Tek sembol için anlık strateji analizi."""
    if _engine is None:
        return {"error": "Engine başlatılmadı"}

    try:
        result = await _engine.analyze_symbol(symbol)
        return result
    except Exception as e:
        return {"error": str(e)}


@app.get("/control", response_class=HTMLResponse)
async def control_panel():
    """Bot kontrol paneli sayfası."""
    template_path = TEMPLATES_DIR / "control.html"
    return template_path.read_text(encoding="utf-8")


# ── WebSocket (Gerçek Zamanlı) ───────────────────────────────────


@app.websocket("/ws")
async def websocket_endpoint(ws: WebSocket):
    """WebSocket üzerinden gerçek zamanlı veri akışı (1sn aralık)."""
    await ws.accept()
    logger.info("Dashboard WebSocket bağlantısı kuruldu")

    try:
        while True:
            if _engine is not None:
                _analyzer.update(_engine.risk_manager.positions)
                data = {
                    "type": "update",
                    "tickers": _get_tickers(),
                    "pnl": _engine.risk_manager.get_pnl_summary(),
                    "health": _engine.exchange_manager.get_health_snapshot(),
                    "stats": _analyzer.get_stats(),
                    "open_positions": _get_open_positions(),
                    "consensus": (
                        _engine.consensus.get_scoreboard()
                        if _engine.consensus else None
                    ),
                    "config": _engine.get_config(),
                    "analyses": _engine._analysis_cache,
                    "timestamp": int(time.time() * 1000),
                }
                await ws.send_text(json.dumps(data, default=_safe_json))
            await asyncio.sleep(1)
    except WebSocketDisconnect:
        logger.info("Dashboard WebSocket bağlantısı kapandı")
    except Exception as e:
        logger.warning(f"WebSocket hatası: {e}")


def _safe_json(obj: Any) -> Any:
    """JSON serialize edilemeyen değerleri güvenli hale getirir (inf, nan)."""
    if isinstance(obj, float):
        if math.isinf(obj) or math.isnan(obj):
            return 0.0
    return str(obj)


# ── Yardımcılar ──────────────────────────────────────────────────


def _get_tickers() -> dict:
    """Mevcut ticker verilerini formatlar.

    Dashboard BTC fiyatını gösterir. Tüm sembol ticker'ları ayrı dict'te.
    """
    if _engine is None:
        return {}

    result = {}
    all_tickers = {}
    for (ex_id, symbol), ticker in _engine.exchange_manager.tickers.items():
        ex_name = ex_id.value
        all_tickers.setdefault(ex_name, {})[symbol] = {
            "bid": ticker.bid,
            "ask": ticker.ask,
            "last": ticker.last,
            "timestamp": ticker.timestamp,
        }
        # Dashboard header: ana sembol (BTC) fiyatını göster
        if symbol == _engine.symbol:
            result[ex_name] = {
                "symbol": symbol,
                "bid": ticker.bid,
                "ask": ticker.ask,
                "last": ticker.last,
                "timestamp": ticker.timestamp,
            }

    # Ana sembol ticker'ı yoksa, herhangi birini göster
    for ex_name, syms in all_tickers.items():
        if ex_name not in result and syms:
            first_sym = next(iter(syms))
            t = syms[first_sym]
            result[ex_name] = {"symbol": first_sym, **t}

    result["all"] = all_tickers
    return result


def _get_open_positions() -> list[dict]:
    """Açık pozisyonları formatlar."""
    if _engine is None:
        return []

    return [
        {
            "id": p.position_id,
            "exchange": p.exchange.value,
            "symbol": p.symbol,
            "side": p.side.value,
            "entry_price": p.entry_price,
            "amount": p.amount,
            "stop_loss": p.stop_loss,
            "take_profit": p.take_profit,
            "order_id": p.order_id,
            "opened_at": p.opened_at,
            "leverage": p.leverage,
            "notional": round(p.entry_price * p.amount, 2),
            "margin": round(p.entry_price * p.amount / p.leverage, 2) if p.leverage > 0 else 0,
        }
        for p in _engine.risk_manager.get_open_positions()
    ]


# ══════════════════════════════════════════════════════════════════
# SCALP — Tamamen ayrı endpoint'ler
# ══════════════════════════════════════════════════════════════════


@app.get("/scalp", response_class=HTMLResponse)
async def scalp_page():
    """Scalp dashboard sayfası (ayrı ekran)."""
    template_path = TEMPLATES_DIR / "scalp_dashboard.html"
    return template_path.read_text(encoding="utf-8")


@app.websocket("/ws/scalp")
async def scalp_websocket(ws: WebSocket):
    """Scalp WebSocket — gerçek zamanlı veri akışı (2sn aralık)."""
    await ws.accept()
    logger.info("[SCALP] WebSocket bağlantısı kuruldu")

    try:
        while True:
            if _scalp_engine is not None:
                status = _scalp_engine.get_status()
                status["type"] = "scalp_update"
                status["stats"] = _scalp_engine.get_stats()
                status["recent_trades"] = _scalp_engine.get_recent_trades(20)
                status["symbols"] = list(_scalp_engine.symbols)
                await ws.send_text(json.dumps(status, default=_safe_json))
            await asyncio.sleep(2)
    except WebSocketDisconnect:
        logger.info("[SCALP] WebSocket bağlantısı kapandı")
    except Exception as e:
        logger.warning(f"[SCALP] WebSocket hatası: {e}")


@app.post("/api/scalp/auto-trade")
async def scalp_toggle_auto_trade():
    """Scalp otomatik al/sat modunu aç/kapat."""
    if _scalp_engine is None:
        return {"error": "Scalp engine başlatılmadı"}
    _scalp_engine.auto_trade = not _scalp_engine.auto_trade
    return {"ok": True, "auto_trade": _scalp_engine.auto_trade}


@app.post("/api/scalp/positions/close")
async def scalp_close_position(req: ClosePositionRequest):
    """Scalp pozisyonunu manuel kapatır."""
    if _scalp_engine is None:
        return {"error": "Scalp engine başlatılmadı"}

    pos = None
    for p in _scalp_engine.risk_manager.get_open_positions():
        if p.position_id == req.position_id:
            pos = p
            break

    if pos is None:
        return {"error": f"Pozisyon bulunamadı: {req.position_id}"}

    ticker = _scalp_engine.exchange_manager.tickers.get(
        (_scalp_engine.primary_exchange, pos.symbol)
    )
    if ticker is None:
        return {"error": f"Ticker verisi yok: {pos.symbol}"}

    _scalp_engine.risk_manager.close_position(pos.position_id, ticker.last)
    return {"ok": True, "position_id": pos.position_id, "exit_price": ticker.last}


@app.post("/api/scalp/positions/close-all")
async def scalp_close_all():
    """Tüm scalp pozisyonlarını kapatır."""
    if _scalp_engine is None:
        return {"error": "Scalp engine başlatılmadı"}

    current_prices: dict = {}
    for pos in _scalp_engine.risk_manager.get_open_positions():
        ticker = _scalp_engine.exchange_manager.tickers.get(
            (_scalp_engine.primary_exchange, pos.symbol)
        )
        if ticker is not None:
            current_prices[pos.symbol] = ticker.last

    closed = _scalp_engine.risk_manager.close_all_positions(current_prices)
    return {"ok": True, "closed": closed}

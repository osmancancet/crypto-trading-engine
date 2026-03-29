<div align="center">

# Crypto Trading Engine

**Multi-strategy consensus-based cryptocurrency trading bot with real-time dashboard, risk management, and scalping engine.**

![Python](https://img.shields.io/badge/Python-3776AB?style=for-the-badge&logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-009688?style=for-the-badge&logo=fastapi&logoColor=white)
![CCXT](https://img.shields.io/badge/CCXT-000000?style=for-the-badge&logo=bitcoin&logoColor=white)

</div>

---

## Overview

A sophisticated cryptocurrency trading engine that uses a **consensus voting system** across 8 independent technical analysis strategies to make trading decisions. The bot supports both Binance and Coinbase exchanges, includes a real-time web dashboard, Telegram notifications, and comprehensive risk management.

> **Disclaimer:** This project is for educational and research purposes. Use at your own risk. Always test with paper trading before using real funds.

---

## Architecture

```
┌─────────────────────────────────────────────┐
│                  Main Engine                 │
├─────────────┬───────────────┬───────────────┤
│  Consensus  │   Scalping    │     Risk      │
│   Engine    │    Engine     │   Manager     │
├─────────────┴───────────────┴───────────────┤
│              8 Strategies                    │
│  Bollinger │ EMA Cross │ MACD │ RSI │ VWAP  │
│  Stochastic │ Volume │ Support/Resistance    │
├─────────────────────────────────────────────┤
│           Exchange Manager (CCXT)            │
│         Binance  │  Coinbase                │
├─────────────────────────────────────────────┤
│  Web Dashboard (FastAPI) │ Telegram Bot     │
└─────────────────────────────────────────────┘
```

## Key Features

- **Consensus Voting** — 8 strategies vote independently; trades execute only when consensus threshold is met
- **Multi-Exchange** — Binance and Coinbase support via CCXT
- **Scalping Engine** — Separate high-frequency trading module with its own risk parameters
- **Risk Management** — Position sizing, stop-loss, take-profit, max drawdown limits
- **Web Dashboard** — Real-time FastAPI dashboard with trade history and performance analytics
- **Telegram Alerts** — Instant notifications for trades, signals, and errors
- **State Persistence** — JSON-based state management for crash recovery
- **Backtesting** — Historical data analysis for strategy validation

## Strategies

| Strategy | Signal Type |
|----------|-------------|
| Bollinger Bands | Mean reversion |
| EMA Crossover | Trend following |
| MACD | Momentum |
| RSI | Overbought/Oversold |
| VWAP | Volume-weighted levels |
| Stochastic | Momentum oscillator |
| Volume Analysis | Volume breakouts |
| Support/Resistance | Key price levels |

## Getting Started

```bash
# Clone
git clone https://github.com/osmancancet/crypto-trading-engine.git
cd crypto-trading-engine

# Install dependencies
pip install -r requirements.txt

# Configure environment
cp .env.example .env
# Edit .env with your exchange API keys

# Run (paper trading mode)
python main.py

# Run with web dashboard
python main.py --dashboard
```

## Tech Stack

- **Python 3.10+** — Core language
- **CCXT** — Unified exchange API
- **FastAPI + Uvicorn** — Web dashboard
- **Pandas / NumPy** — Data analysis
- **python-dotenv** — Environment management

---

## Related Publication

> *"Hybrid Approaches to Price Prediction in Cryptocurrency Markets: Machine Learning and Technical Analysis"*

---

<div align="center">

**Built by [Osman Can Cetlenbik](https://github.com/osmancancet)**

</div>

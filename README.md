# Automated Trading Bot

Python-based crypto market analysis and paper-simulation foundation.

> This repository currently runs in simulation mode only. It does not connect to an exchange, submit orders, or manage real funds.

## Features

- FastAPI application and health endpoint
- Deterministic synthetic market candles for development
- SMA and RSI indicator calculations
- Historical-candle SMA crossover backtesting with next-candle execution
- Fee, slippage, drawdown, win-rate, and equity-curve reporting
- Persistent backtest result history
- Fee-aware portfolio scenario simulation
- Optional Groq-powered market commentary
- SQLAlchemy persistence for simulation results
- SQLite for local development; PostgreSQL through `DATABASE_URL`
- Railway-compatible Docker deployment

## Requirements

- Python 3.11+
- Optional: Groq API key for AI commentary
- Optional: PostgreSQL database

## Local setup

```bash
python -m venv .venv
```

Windows:

```powershell
.venv\Scripts\Activate.ps1
```

macOS/Linux:

```bash
source .venv/bin/activate
```

Install dependencies and configure environment:

```bash
pip install -r requirements.txt
cp .env.example .env
```

On Windows PowerShell, use `Copy-Item .env.example .env`.

Start the API:

```bash
uvicorn app.main:app --reload
```

Open `http://127.0.0.1:8000/docs` for the API documentation.

## Environment variables

| Variable | Required | Description |
|---|---|---|
| `DATABASE_URL` | No | Defaults to local SQLite |
| `GROQ_API_KEY` | No | Enables AI market commentary |
| `GROQ_MODEL` | No | Groq model identifier |

Never commit a real API key or production database URL.

## API

- `GET /health` — application health
- `GET /api/market/demo` — synthetic demo candles
- `POST /api/market/indicators` — calculate SMA and RSI for supplied candles
- `POST /api/backtests` — run and save an educational historical backtest
- `GET /api/backtests` — list recent backtests
- `POST /api/simulations` — run and save a fee-aware scenario
- `GET /api/simulations` — list recent scenarios
- `POST /api/analysis` — explain supplied market metrics with Groq

The demo market data is generated locally and is not live exchange data. The backtest accepts caller-supplied historical candles and uses a simple long-only SMA crossover as an educational example. Signals are evaluated at candle close and simulated at the following candle open. Fees and slippage are configurable assumptions, not exact venue costs. Backtest results are historical simulations, not forecasts or evidence of future performance.

## Tests

```bash
pytest
```

## Current scope

No exchange adapters, API-key permissions, order placement, deposits, withdrawals, or real-money execution are included. Any future work should preserve a simulation-first boundary and require separate safety and compliance review before expanding scope.

# Automated Trading Bot

Python-based crypto market analysis and paper-simulation foundation.

> This repository currently runs in simulation mode only. It does not connect to an exchange account, submit orders, or manage real funds. The public OHLC adapter retrieves market data only.

## Features

- FastAPI application and health endpoint
- Deterministic synthetic market candles for development
- Public Kraken OHLC market-data retrieval
- UTC candle normalization, duplicate removal, and missing-interval reporting
- Persistent market-candle storage with duplicate protection
- SMA, EMA, RSI, MACD, Bollinger Bands, and ATR calculations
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
- `GET /api/market/ohlc?pair=XBTUSD&interval=60&limit=300` — fetch public Kraken OHLC data and save completed candles
- `GET /api/market/candles?pair=XBTUSD&interval=60&limit=300` — read saved candles from the database
- `POST /api/market/indicators` — calculate SMA, RSI, MACD, Bollinger Bands, and ATR
- `POST /api/backtests` — run and save an educational historical backtest
- `GET /api/backtests` — list recent backtests
- `POST /api/simulations` — run and save a fee-aware scenario
- `GET /api/simulations` — list recent scenarios
- `POST /api/analysis` — explain supplied market metrics and optional technical indicators with Groq
- `GET /api/analysis/history` — list saved analyses, optionally filtered by symbol
- `GET /api/analysis/history/{id}` — retrieve one saved analysis
- `GET /api/analysis/compare?first_id=1&second_id=2` — compare two saved analyses for the same symbol
- `GET /api/analysis/history/{id}/market-check?interval=60` — compare a saved analysis price with the latest stored public OHLC close

The demo market data is generated locally and is not live exchange data. The Kraken adapter uses its public OHLC endpoint and does not require an API key. It returns completed candles in UTC, separates the current uncommitted candle, removes duplicate timestamps, and reports gaps. A gap may mean that no trades occurred during an interval; it is not automatically proof of missing provider data. Kraken's OHLC endpoint is limited to its most recent 720 intervals.

Completed Kraken candles are stored by symbol, interval, and timestamp. A database uniqueness constraint prevents duplicate records. The cache endpoint reads the latest saved candles in chronological order. Existing records are retained rather than silently overwritten.

The indicator endpoint returns null values until each indicator has enough historical candles to initialize. The Groq analysis endpoint accepts optional SMA, RSI, MACD, Bollinger Band, and ATR values under the indicators field; omitted or null values are not sent to the model. Successful analyses are persisted with their input market snapshot, indicator values, model identifier, and generated explanation. History can be filtered by symbol and compared by record ID. The market-check endpoint compares the saved price with the latest public candle already stored for that symbol; it compares prices only and does not independently validate the AI explanation. EMA is initialized with an SMA seed, MACD uses the configured fast/slow EMAs and signal EMA, Bollinger Bands use population standard deviation, and ATR uses Wilder smoothing. Indicator values are descriptive calculations, not trading instructions.

The backtest accepts caller-supplied historical candles and uses a simple long-only SMA crossover as an educational example. Signals are evaluated at candle close and simulated at the following candle open. Fees and slippage are configurable assumptions, not exact venue costs. Backtest results are historical simulations, not forecasts or evidence of future performance.

## Tests

```bash
pytest
```

## Current scope

The public market-data adapter is read-only. No exchange account authentication, private account access, API-key permissions, order placement, deposits, withdrawals, or real-money execution are included. Any future work should preserve a simulation-first boundary and require separate safety and compliance review before expanding scope.

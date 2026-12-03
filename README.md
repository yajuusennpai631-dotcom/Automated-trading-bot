# Automated Trading Bot

Python-based crypto market analysis and paper-simulation foundation.

> This repository currently runs in simulation mode only. It does not connect to an exchange, submit orders, or manage real funds.

## Features

- FastAPI application and health endpoint
- Deterministic synthetic market candles for development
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
- `POST /api/simulations` — run and save a fee-aware scenario
- `GET /api/simulations` — list recent scenarios
- `POST /api/analysis` — explain supplied market metrics with Groq

The demo market data is generated locally and is not live exchange data. The simulation endpoint models a single hypothetical price movement and exposure; it is not a trading strategy or a prediction.

## Tests

```bash
pytest
```

## Current scope

No exchange adapters, API-key permissions, order placement, deposits, withdrawals, or real-money execution are included. Any future work should preserve a simulation-first boundary and require separate safety and compliance review before expanding scope.

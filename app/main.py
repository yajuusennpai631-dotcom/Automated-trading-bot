import json
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from app import models
from app.database import Base, engine, get_db
from app.config import settings
from app.schemas import BacktestRequest, IndicatorsRequest, MarketAnalysisRequest, SavedSimulation, SimulationRequest
from app.services.ai_analyst import explain_market_metrics
from app.services.backtest import Candle, run_sma_backtest
from app.services.indicators import atr, bollinger_bands, macd, rsi, sma
from app.services.market_data import fetch_kraken_ohlc, generate_demo_candles
from app.services.market_storage import get_market_candles, save_market_candles
from app.services.simulation import simulate_scenario


@asynccontextmanager
async def lifespan(_: FastAPI):
    Base.metadata.create_all(bind=engine)
    yield


app = FastAPI(
    title="Automated Trading Bot",
    description="Market analysis and paper-simulation development platform.",
    version="0.1.0",
    lifespan=lifespan,
)


@app.get("/", response_class=HTMLResponse)
def dashboard():
    return """
    <!doctype html>
    <html lang="ja">
    <head>
      <meta charset="utf-8">
      <meta name="viewport" content="width=device-width, initial-scale=1">
      <title>Automated Trading Bot</title>
      <style>
        body{font-family:system-ui,sans-serif;max-width:900px;margin:48px auto;padding:0 20px;background:#101418;color:#eef2f5}
        main{background:#1b2229;border:1px solid #303a44;border-radius:14px;padding:24px}
        a{color:#8bd5ca}
        .tag{color:#8bd5ca;font-weight:700}
      </style>
    </head>
    <body>
      <main>
        <p class="tag">SIMULATION MODE</p>
        <h1>Automated Trading Bot</h1>
        <p>暗号資産の市場分析・仮想シミュレーション開発環境です。</p>
        <p>実際の取引所への接続や注文執行は行いません。</p>
        <ul>
          <li><a href="/docs">API documentation</a></li>
          <li><a href="/health">Health check</a></li>
          <li><a href="/api/market/demo">Demo market data</a></li>
        </ul>
      </main>
    </body>
    </html>
    """


@app.get("/health")
def health():
    return {"status": "ok", "mode": "simulation"}


@app.get("/api/market/demo")
def demo_market():
    return generate_demo_candles()


@app.get("/api/market/ohlc")
def market_ohlc(
    pair: str = Query(default="XBTUSD", min_length=3, max_length=20, pattern=r"^[A-Za-z0-9]+$"),
    interval: int = Query(default=60, ge=1),
    limit: int = Query(default=300, ge=1, le=720),
    db: Session = Depends(get_db),
):
    try:
        result = fetch_kraken_ohlc(pair=pair, interval=interval, limit=limit)
        result["saved_candle_count"] = save_market_candles(
            db=db,
            symbol=result["symbol"],
            interval_minutes=interval,
            candles=result["candles"],
            source=result["source"],
        )
        return result
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.get("/api/market/candles")
def stored_market_candles(
    pair: str = Query(default="XBTUSD", min_length=3, max_length=20, pattern=r"^[A-Za-z0-9]+$"),
    interval: int = Query(default=60, ge=1),
    limit: int = Query(default=300, ge=1, le=10000),
    db: Session = Depends(get_db),
):
    if interval not in {1, 5, 15, 30, 60, 240, 1440, 10080, 21600}:
        raise HTTPException(status_code=422, detail="unsupported Kraken OHLC interval")

    candles = get_market_candles(
        db=db,
        symbol=pair,
        interval_minutes=interval,
        limit=limit,
    )
    return {
        "symbol": pair.upper(),
        "source": "database",
        "interval_minutes": interval,
        "returned_candle_count": len(candles),
        "candles": candles,
        "real_orders_enabled": False,
    }


@app.post("/api/simulations", response_model=SavedSimulation)
def create_simulation(
    request: SimulationRequest,
    db: Session = Depends(get_db),
):
    result = simulate_scenario(**request.model_dump())
    record = models.SimulationRun(
        **result,
        fee_rate_pct=request.fee_rate_pct,
    )
    db.add(record)
    db.commit()
    db.refresh(record)
    return SavedSimulation(id=record.id, created_at=record.created_at, **result)


@app.get("/api/simulations", response_model=list[SavedSimulation])
def list_simulations(db: Session = Depends(get_db)):
    records = (
        db.query(models.SimulationRun)
        .order_by(models.SimulationRun.created_at.desc())
        .limit(50)
        .all()
    )
    return [
        SavedSimulation(
            id=record.id,
            created_at=record.created_at,
            initial_cash=record.initial_cash,
            invested_amount=record.invested_amount,
            exposure_pct=record.exposure_pct,
            price_change_pct=record.price_change_pct,
            entry_fee=record.entry_fee,
            exit_fee=record.exit_fee,
            ending_value=record.ending_value,
            profit_loss=record.profit_loss,
            profit_loss_pct=record.profit_loss_pct,
        )
        for record in records
    ]


@app.post("/api/analysis")
def analyze_market(request: MarketAnalysisRequest, db: Session = Depends(get_db)):
    payload = request.model_dump()
    indicators = {key: value for key, value in (payload["indicators"] or {}).items() if value is not None}
    payload["indicators"] = indicators
    try:
        explanation = explain_market_metrics(**payload)
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail="Groq API request failed") from exc

    record = models.AnalysisRecord(
        symbol=request.symbol.upper(), last_price=request.last_price,
        change_pct=request.change_pct, volume=request.volume,
        indicators_json=json.dumps(indicators, ensure_ascii=False, allow_nan=False),
        explanation=explanation, model_name=settings.groq_model,
    )
    db.add(record)
    db.commit()
    db.refresh(record)
    return {"id": record.id, "created_at": record.created_at, "symbol": record.symbol,
            "analysis_scope": "educational_market_explanation", "real_orders_enabled": False,
            "explanation": explanation}


def _analysis_record_response(record: models.AnalysisRecord):
    return {"id": record.id, "created_at": record.created_at, "symbol": record.symbol,
            "last_price": record.last_price, "change_pct": record.change_pct,
            "volume": record.volume, "indicators": json.loads(record.indicators_json),
            "model": record.model_name, "explanation": record.explanation}


@app.get("/api/analysis/history")
def list_analysis_history(symbol: str | None = Query(default=None, min_length=2, max_length=20),
                          limit: int = Query(default=50, ge=1, le=200),
                          db: Session = Depends(get_db)):
    query = db.query(models.AnalysisRecord)
    if symbol:
        query = query.filter(models.AnalysisRecord.symbol == symbol.upper())
    records = query.order_by(models.AnalysisRecord.created_at.desc(),
                             models.AnalysisRecord.id.desc()).limit(limit).all()
    return {"count": len(records), "items": [_analysis_record_response(item) for item in records],
            "real_orders_enabled": False}


@app.get("/api/analysis/history/{analysis_id}")
def get_analysis_history(analysis_id: int, db: Session = Depends(get_db)):
    record = db.query(models.AnalysisRecord).filter(models.AnalysisRecord.id == analysis_id).first()
    if record is None:
        raise HTTPException(status_code=404, detail="analysis record not found")
    return _analysis_record_response(record)


@app.get("/api/analysis/compare")
def compare_analysis_history(first_id: int = Query(ge=1), second_id: int = Query(ge=1),
                            db: Session = Depends(get_db)):
    records = db.query(models.AnalysisRecord).filter(models.AnalysisRecord.id.in_([first_id, second_id])).all()
    by_id = {item.id: item for item in records}
    if first_id not in by_id or second_id not in by_id:
        raise HTTPException(status_code=404, detail="one or both analysis records were not found")
    first, second = by_id[first_id], by_id[second_id]
    if first.symbol != second.symbol:
        raise HTTPException(status_code=422, detail="analysis records must use the same symbol")
    old_values, new_values = json.loads(first.indicators_json), json.loads(second.indicators_json)
    indicator_changes = {}
    for key in sorted(set(old_values) | set(new_values)):
        old, new = old_values.get(key), new_values.get(key)
        indicator_changes[key] = {"first": old, "second": new,
                                  "difference": new - old if old is not None and new is not None else None}
    difference = second.last_price - first.last_price
    return {"symbol": first.symbol, "first": _analysis_record_response(first),
            "second": _analysis_record_response(second),
            "changes": {"last_price": {"difference": difference,
                        "change_pct": difference / first.last_price * 100},
                        "change_pct": second.change_pct - first.change_pct,
                        "volume": second.volume - first.volume,
                        "indicators": indicator_changes},
            "real_orders_enabled": False}


@app.get("/api/analysis/history/{analysis_id}/market-check")
def check_analysis_against_market(analysis_id: int, interval: int = Query(default=60, ge=1),
                                  db: Session = Depends(get_db)):
    if interval not in {1, 5, 15, 30, 60, 240, 1440, 10080, 21600}:
        raise HTTPException(status_code=422, detail="unsupported Kraken OHLC interval")
    record = db.query(models.AnalysisRecord).filter(models.AnalysisRecord.id == analysis_id).first()
    if record is None:
        raise HTTPException(status_code=404, detail="analysis record not found")
    candles = get_market_candles(db=db, symbol=record.symbol, interval_minutes=interval, limit=1)
    if not candles:
        raise HTTPException(status_code=404, detail="no stored public market candle is available for this symbol and interval")
    latest = candles[-1]
    difference = latest["close"] - record.last_price
    return {"analysis_id": record.id, "symbol": record.symbol,
            "analysis_price": record.last_price, "latest_stored_market_price": latest["close"],
            "price_difference": difference,
            "difference_pct_from_analysis": difference / record.last_price * 100,
            "analysis_created_at": record.created_at,
            "market_candle_timestamp": latest["timestamp"],
            "note": "Price snapshot comparison only; this does not validate the AI explanation.",
            "real_orders_enabled": False}

@app.post("/api/backtests")
def create_backtest(
    request: BacktestRequest,
    db: Session = Depends(get_db),
):
    candles = [Candle(**candle.model_dump()) for candle in request.candles]
    parameters = request.model_dump(exclude={"candles"})
    try:
        result = run_sma_backtest(candles=candles, **parameters)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    record = models.BacktestRun(
        initial_cash=result["initial_cash"],
        ending_equity=result["ending_equity"],
        total_return_pct=result["total_return_pct"],
        max_drawdown_pct=result["max_drawdown_pct"],
        trade_count=result["trade_count"],
        result_json=json.dumps(result, ensure_ascii=False),
    )
    db.add(record)
    db.commit()
    db.refresh(record)
    return {
        "id": record.id,
        "created_at": record.created_at,
        "result": result,
    }


@app.get("/api/backtests")
def list_backtests(db: Session = Depends(get_db)):
    records = (
        db.query(models.BacktestRun)
        .order_by(models.BacktestRun.created_at.desc())
        .limit(50)
        .all()
    )
    return [
        {
            "id": record.id,
            "created_at": record.created_at,
            "result": json.loads(record.result_json),
        }
        for record in records
    ]


@app.post("/api/market/indicators")
def calculate_market_indicators(request: IndicatorsRequest):
    candles = request.candles
    closes = [candle.close for candle in candles]
    sma_values = sma(closes, request.sma_period)
    rsi_values = rsi(closes, request.rsi_period)
    macd_values = macd(
        closes,
        request.macd_fast_period,
        request.macd_slow_period,
        request.macd_signal_period,
    )
    bands = bollinger_bands(closes, request.bollinger_period, request.bollinger_stddev)
    atr_values = atr(
        [candle.high for candle in candles],
        [candle.low for candle in candles],
        closes,
        request.atr_period,
    )

    return {
        "symbol_data_source": "user_supplied_candles",
        "real_orders_enabled": False,
        "parameters": {
            "sma_period": request.sma_period,
            "rsi_period": request.rsi_period,
            "macd_fast_period": request.macd_fast_period,
            "macd_slow_period": request.macd_slow_period,
            "macd_signal_period": request.macd_signal_period,
            "bollinger_period": request.bollinger_period,
            "bollinger_stddev": request.bollinger_stddev,
            "atr_period": request.atr_period,
        },
        "indicators": [
            {
                "timestamp": candle.timestamp,
                "close": candle.close,
                "sma": sma_values[index],
                "rsi": rsi_values[index],
                "macd": macd_values["macd"][index],
                "macd_signal": macd_values["signal"][index],
                "macd_histogram": macd_values["histogram"][index],
                "bollinger_upper": bands["upper"][index],
                "bollinger_middle": bands["middle"][index],
                "bollinger_lower": bands["lower"][index],
                "atr": atr_values[index],
            }
            for index, candle in enumerate(candles)
        ],
    }

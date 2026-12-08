from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.database import Base
from app.models import MarketCandle
from app.services.market_storage import get_market_candles, save_market_candles


def make_session():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    return engine, Session(engine)


def sample_candles():
    return [
        {
            "timestamp": "2026-12-01T00:00:00Z",
            "open": 100.0,
            "high": 105.0,
            "low": 98.0,
            "close": 103.0,
            "volume": 12.0,
        },
        {
            "timestamp": "2026-12-01T01:00:00Z",
            "open": 103.0,
            "high": 107.0,
            "low": 101.0,
            "close": 106.0,
            "volume": 15.0,
        },
    ]


def test_save_market_candles_is_idempotent():
    engine, db = make_session()
    candles = sample_candles()

    assert save_market_candles(db, "xbtusd", 60, candles, "kraken_public_ohlc") == 2
    assert save_market_candles(db, "XBTUSD", 60, candles, "kraken_public_ohlc") == 0
    assert db.query(MarketCandle).count() == 2

    db.close()
    engine.dispose()


def test_get_market_candles_returns_latest_in_chronological_order():
    engine, db = make_session()
    candles = sample_candles()
    save_market_candles(db, "XBTUSD", 60, candles, "kraken_public_ohlc")

    result = get_market_candles(db, "xbtusd", 60, 1)

    assert len(result) == 1
    assert result[0]["timestamp"] == candles[-1]["timestamp"]
    assert result[0]["close"] == 106.0

    db.close()
    engine.dispose()


def test_candles_are_separated_by_pair_and_interval():
    engine, db = make_session()
    candles = sample_candles()[:1]
    save_market_candles(db, "XBTUSD", 60, candles, "kraken_public_ohlc")
    save_market_candles(db, "XBTUSD", 15, candles, "kraken_public_ohlc")

    assert db.query(MarketCandle).count() == 2
    assert len(get_market_candles(db, "XBTUSD", 60, 10)) == 1
    assert len(get_market_candles(db, "XBTUSD", 15, 10)) == 1

    db.close()
    engine.dispose()

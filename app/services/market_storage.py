from sqlalchemy.orm import Session

from app.models import MarketCandle


def save_market_candles(
    db: Session,
    symbol: str,
    interval_minutes: int,
    candles: list[dict],
    source: str,
) -> int:
    if not candles:
        return 0

    normalized_symbol = symbol.upper()
    timestamps = [candle["timestamp"] for candle in candles]
    existing = {
        row[0]
        for row in db.query(MarketCandle.timestamp)
        .filter(
            MarketCandle.symbol == normalized_symbol,
            MarketCandle.interval_minutes == interval_minutes,
            MarketCandle.timestamp.in_(timestamps),
        )
        .all()
    }

    new_records = [
        MarketCandle(
            symbol=normalized_symbol,
            interval_minutes=interval_minutes,
            timestamp=candle["timestamp"],
            open=candle["open"],
            high=candle["high"],
            low=candle["low"],
            close=candle["close"],
            volume=candle["volume"],
            source=source,
        )
        for candle in candles
        if candle["timestamp"] not in existing
    ]

    if new_records:
        db.add_all(new_records)
        db.commit()

    return len(new_records)


def get_market_candles(
    db: Session,
    symbol: str,
    interval_minutes: int,
    limit: int,
) -> list[dict]:
    records = (
        db.query(MarketCandle)
        .filter(
            MarketCandle.symbol == symbol.upper(),
            MarketCandle.interval_minutes == interval_minutes,
        )
        .order_by(MarketCandle.timestamp.desc())
        .limit(limit)
        .all()
    )
    records.reverse()

    return [
        {
            "timestamp": record.timestamp,
            "open": record.open,
            "high": record.high,
            "low": record.low,
            "close": record.close,
            "volume": record.volume,
        }
        for record in records
    ]

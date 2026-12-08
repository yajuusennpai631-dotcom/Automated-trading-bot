from datetime import datetime, timedelta, timezone
from math import isfinite, sin

import httpx


KRAKEN_OHLC_URL = "https://api.kraken.com/0/public/OHLC"
KRAKEN_INTERVALS = {1, 5, 15, 30, 60, 240, 1440, 10080, 21600}


def generate_demo_candles(count: int = 60) -> dict:
    now = datetime.now(timezone.utc).replace(second=0, microsecond=0)
    candles = []
    previous_close = 100.0

    for index in range(count):
        close = 100.0 + index * 0.08 + sin(index / 4) * 1.8
        open_price = previous_close
        high = max(open_price, close) + 0.35
        low = min(open_price, close) - 0.35
        candles.append(
            {
                "timestamp": (now - timedelta(minutes=count - index - 1)).isoformat(),
                "open": round(open_price, 4),
                "high": round(high, 4),
                "low": round(low, 4),
                "close": round(close, 4),
                "volume": round(500 + (index % 9) * 37.5, 2),
            }
        )
        previous_close = close

    return {
        "symbol": "DEMO-USD",
        "source": "synthetic_demo",
        "is_live_data": False,
        "candles": candles,
    }


def _convert_kraken_candle(row: list, interval: int) -> dict:
    if len(row) < 8:
        raise RuntimeError("Kraken returned an invalid candle row")

    try:
        timestamp = int(row[0])
        open_price, high, low, close, volume = (
            float(row[1]),
            float(row[2]),
            float(row[3]),
            float(row[4]),
            float(row[6]),
        )
    except (TypeError, ValueError, OverflowError) as exc:
        raise RuntimeError("Kraken returned non-numeric candle data") from exc

    values = (open_price, high, low, close, volume)
    if not all(isfinite(value) for value in values):
        raise RuntimeError("Kraken returned non-finite candle data")
    if min(open_price, high, low, close) <= 0 or volume < 0:
        raise RuntimeError("Kraken returned out-of-range candle data")
    if high < max(open_price, close, low) or low > min(open_price, close, high):
        raise RuntimeError("Kraken returned inconsistent OHLC values")

    return {
        "timestamp": datetime.fromtimestamp(timestamp, timezone.utc).isoformat().replace("+00:00", "Z"),
        "open": open_price,
        "high": high,
        "low": low,
        "close": close,
        "volume": volume,
    }


def fetch_kraken_ohlc(pair: str = "XBTUSD", interval: int = 60, limit: int = 300) -> dict:
    normalized_pair = pair.upper()
    if not normalized_pair.isalnum() or not 3 <= len(normalized_pair) <= 20:
        raise ValueError("pair must contain 3 to 20 letters or digits")
    if interval not in KRAKEN_INTERVALS:
        raise ValueError("unsupported Kraken OHLC interval")
    if not 1 <= limit <= 720:
        raise ValueError("limit must be between 1 and 720")

    try:
        response = httpx.get(
            KRAKEN_OHLC_URL,
            params={"pair": normalized_pair, "interval": interval},
            timeout=10.0,
            headers={"Accept": "application/json", "User-Agent": "AutomatedTradingBot/0.1"},
        )
        response.raise_for_status()
        payload = response.json()
    except httpx.TimeoutException as exc:
        raise RuntimeError("Kraken market data request timed out") from exc
    except httpx.HTTPStatusError as exc:
        raise RuntimeError(f"Kraken market data returned HTTP {exc.response.status_code}") from exc
    except httpx.RequestError as exc:
        raise RuntimeError("Could not connect to Kraken market data API") from exc
    except ValueError as exc:
        raise RuntimeError("Kraken returned invalid JSON") from exc

    if not isinstance(payload, dict) or payload.get("error"):
        errors = payload.get("error", []) if isinstance(payload, dict) else []
        raise RuntimeError(f"Kraken API error: {', '.join(errors) or 'invalid response'}")

    result = payload.get("result")
    if not isinstance(result, dict):
        raise RuntimeError("Kraken returned an invalid result")

    pair_keys = [key for key in result if key != "last"]
    if len(pair_keys) != 1 or not isinstance(result[pair_keys[0]], list):
        raise RuntimeError("Kraken did not return the requested market pair")

    rows = result[pair_keys[0]]
    if not rows:
        raise RuntimeError("Kraken returned no candle data")

    converted = [_convert_kraken_candle(row, interval) for row in rows]
    converted.sort(key=lambda candle: candle["timestamp"])
    unique = {candle["timestamp"]: candle for candle in converted}
    candles = list(unique.values())

    current_candle = candles.pop() if candles else None
    candles = candles[-limit:]
    interval_seconds = interval * 60
    gaps = []
    for previous, current in zip(candles, candles[1:]):
        previous_time = datetime.fromisoformat(previous["timestamp"].replace("Z", "+00:00"))
        current_time = datetime.fromisoformat(current["timestamp"].replace("Z", "+00:00"))
        missing = int((current_time - previous_time).total_seconds() // interval_seconds) - 1
        if missing > 0:
            gaps.append({
                "after": previous["timestamp"],
                "before": current["timestamp"],
                "missing_intervals": missing,
            })

    return {
        "symbol": normalized_pair,
        "source": "kraken_public_ohlc",
        "is_live_data": True,
        "interval_minutes": interval,
        "candles": candles,
        "current_candle": current_candle,
        "returned_candle_count": len(candles),
        "gap_count": sum(gap["missing_intervals"] for gap in gaps),
        "gaps": gaps,
        "data_note": "Kraken's final OHLC row is the current, uncommitted candle and is returned separately. Gaps can represent intervals with no trades.",
        "real_orders_enabled": False,
    }

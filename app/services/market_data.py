from datetime import datetime, timedelta, timezone
from math import sin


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

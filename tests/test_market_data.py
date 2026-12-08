import httpx
import pytest

from app.services import market_data


def test_fetch_kraken_ohlc_normalizes_candles_and_separates_current(monkeypatch):
    payload = {
        "error": [],
        "result": {
            "XXBTZUSD": [
                [1700003600, "12", "14", "11", "13", "12.5", "100", 5],
                [1700000000, "10", "12", "9", "11", "10.5", "80", 4],
                [1700007200, "13", "15", "12", "14", "13.5", "110", 6],
            ],
            "last": 123,
        },
    }

    class Response:
        def raise_for_status(self):
            return None

        def json(self):
            return payload

    monkeypatch.setattr(market_data.httpx, "get", lambda *args, **kwargs: Response())

    result = market_data.fetch_kraken_ohlc("xbtusd", interval=60, limit=10)

    assert result["symbol"] == "XBTUSD"
    assert result["returned_candle_count"] == 2
    assert result["candles"][0]["open"] == 10
    assert result["candles"][0]["high"] == 12
    assert result["candles"][0]["low"] == 9
    assert result["current_candle"]["close"] == 14
    assert result["real_orders_enabled"] is False


def test_fetch_kraken_ohlc_reports_missing_intervals(monkeypatch):
    payload = {
        "error": [],
        "result": {
            "XXBTZUSD": [
                [1700000000, "10", "12", "9", "11", "10.5", "80", 4],
                [1700007200, "13", "15", "12", "14", "13.5", "110", 6],
                [1700010800, "14", "16", "13", "15", "14.5", "90", 5],
            ],
            "last": 123,
        },
    }

    class Response:
        def raise_for_status(self):
            return None

        def json(self):
            return payload

    monkeypatch.setattr(market_data.httpx, "get", lambda *args, **kwargs: Response())

    result = market_data.fetch_kraken_ohlc("XBTUSD", interval=60)

    assert result["gap_count"] == 1
    assert result["gaps"][0]["missing_intervals"] == 1


def test_fetch_kraken_ohlc_rejects_unsupported_interval():
    with pytest.raises(ValueError, match="unsupported"):
        market_data.fetch_kraken_ohlc("XBTUSD", interval=2)


def test_fetch_kraken_ohlc_handles_api_errors(monkeypatch):
    class Response:
        def raise_for_status(self):
            return None

        def json(self):
            return {"error": ["EQuery:Unknown asset pair"], "result": {}}

    monkeypatch.setattr(market_data.httpx, "get", lambda *args, **kwargs: Response())

    with pytest.raises(RuntimeError, match="Unknown asset pair"):
        market_data.fetch_kraken_ohlc("XBTUSD")

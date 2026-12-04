import pytest

from app.services.backtest import Candle, run_sma_backtest


def make_candles(values):
    return [
        Candle(
            timestamp=f"2026-01-01T00:{index:02d}:00Z",
            open=value,
            high=value + 1,
            low=value - 1,
            close=value,
            volume=100,
        )
        for index, value in enumerate(values)
    ]


def test_backtest_requires_enough_candles():
    with pytest.raises(ValueError, match="not enough candles"):
        run_sma_backtest(make_candles([1, 2, 3]), 1000, 2, 3, 50, 0.1, 0.05)


def test_backtest_reports_simulation_only_assumptions():
    candles = make_candles([10, 9, 8, 9, 10, 11, 12, 11, 10, 9, 8, 9, 10])
    result = run_sma_backtest(candles, 1000, 2, 3, 50, 0.1, 0.05)

    assert result["initial_cash"] == 1000
    assert result["trade_count"] >= 0
    assert result["assumptions"]["real_orders_enabled"] is False
    assert len(result["equity_curve"]) == len(candles)



def test_backtest_executes_after_the_signal_candle():
    candles = make_candles([10, 9, 8, 9, 10, 11, 12, 11, 10, 9, 8, 9, 10])
    result = run_sma_backtest(candles, 1000, 2, 3, 50, 0.1, 0.05)

    assert result["trade_count"] == 1
    trade = result["trades"][0]
    assert trade["entry_signal_time"] == candles[4].timestamp
    assert trade["entry_time"] == candles[5].timestamp
    assert trade["exit_signal_time"] == candles[8].timestamp
    assert trade["exit_time"] == candles[9].timestamp

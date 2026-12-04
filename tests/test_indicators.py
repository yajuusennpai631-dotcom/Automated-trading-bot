from app.services.indicators import rsi, sma


def test_sma_returns_none_until_window_is_full():
    assert sma([1, 2, 3, 4], 3) == [None, None, 2.0, 3.0]


def test_rsi_handles_flat_series():
    values = rsi([10, 10, 10, 10, 10], 3)
    assert values[:3] == [None, None, None]
    assert values[3] == 50.0
    assert values[4] == 50.0

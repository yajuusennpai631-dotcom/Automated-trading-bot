import pytest

from app.services.indicators import atr, bollinger_bands, ema, macd, rsi, sma


def test_sma_returns_none_until_window_is_full():
    assert sma([1, 2, 3, 4], 3) == [None, None, 2.0, 3.0]


def test_rsi_handles_flat_series():
    values = rsi([10, 10, 10, 10, 10], 3)
    assert values[:3] == [None, None, None]
    assert values[3] == 50.0
    assert values[4] == 50.0


def test_ema_uses_initial_simple_average():
    assert ema([1, 2, 3, 4, 5], 3) == [None, None, 2.0, 3.0, 4.0]


def test_macd_returns_line_signal_and_histogram():
    result = macd(list(range(1, 41)), 3, 6, 3)
    assert result["macd"][:5] == [None] * 5
    assert result["signal"][:7] == [None] * 7
    assert result["macd"][5] is not None
    assert result["signal"][7] is not None
    assert result["histogram"][7] == pytest.approx(
        result["macd"][7] - result["signal"][7]
    )


def test_bollinger_bands_have_expected_middle_and_width():
    result = bollinger_bands([1, 2, 3, 4], period=3, standard_deviations=2)
    assert result["middle"] == [None, None, 2.0, 3.0]
    assert result["upper"][2] == pytest.approx(2 + 2 * (2 / 3) ** 0.5)
    assert result["lower"][2] == pytest.approx(2 - 2 * (2 / 3) ** 0.5)


def test_atr_uses_true_range_and_wilder_smoothing():
    highs = [10, 12, 13, 15]
    lows = [8, 9, 11, 12]
    closes = [9, 11, 12, 14]
    result = atr(highs, lows, closes, 3)
    assert result[:2] == [None, None]
    assert result[2] == pytest.approx(7.0 / 3.0)
    assert result[3] == pytest.approx(((7.0 / 3.0) * 2 + 3.0) / 3)


def test_atr_rejects_different_series_lengths():
    with pytest.raises(ValueError, match="equal lengths"):
        atr([1, 2], [1], [1, 2], 2)

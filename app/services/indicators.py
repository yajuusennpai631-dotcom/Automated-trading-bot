from collections.abc import Sequence
from math import sqrt


def sma(values: Sequence[float], period: int) -> list[float | None]:
    if period < 1:
        raise ValueError("period must be positive")

    result: list[float | None] = []
    window_sum = 0.0
    for index, value in enumerate(values):
        window_sum += value
        if index >= period:
            window_sum -= values[index - period]
        result.append(window_sum / period if index >= period - 1 else None)
    return result


def ema(values: Sequence[float], period: int) -> list[float | None]:
    if period < 1:
        raise ValueError("period must be positive")
    result: list[float | None] = [None] * len(values)
    if len(values) < period:
        return result

    current = sum(values[:period]) / period
    result[period - 1] = current
    multiplier = 2.0 / (period + 1)
    for index in range(period, len(values)):
        current = (values[index] - current) * multiplier + current
        result[index] = current
    return result


def rsi(values: Sequence[float], period: int = 14) -> list[float | None]:
    if period < 1:
        raise ValueError("period must be positive")
    if len(values) <= period:
        return [None] * len(values)

    result: list[float | None] = [None] * len(values)
    gains = [max(values[i] - values[i - 1], 0.0) for i in range(1, len(values))]
    losses = [max(values[i - 1] - values[i], 0.0) for i in range(1, len(values))]

    average_gain = sum(gains[:period]) / period
    average_loss = sum(losses[:period]) / period

    def calculate(gain: float, loss: float) -> float:
        if loss == 0:
            return 100.0 if gain > 0 else 50.0
        relative_strength = gain / loss
        return 100.0 - (100.0 / (1.0 + relative_strength))

    result[period] = calculate(average_gain, average_loss)
    for index in range(period + 1, len(values)):
        average_gain = ((average_gain * (period - 1)) + gains[index - 1]) / period
        average_loss = ((average_loss * (period - 1)) + losses[index - 1]) / period
        result[index] = calculate(average_gain, average_loss)

    return result


def macd(
    values: Sequence[float],
    fast_period: int = 12,
    slow_period: int = 26,
    signal_period: int = 9,
) -> dict[str, list[float | None]]:
    if min(fast_period, slow_period, signal_period) < 1:
        raise ValueError("MACD periods must be positive")
    if fast_period >= slow_period:
        raise ValueError("fast_period must be smaller than slow_period")

    fast = ema(values, fast_period)
    slow = ema(values, slow_period)
    line: list[float | None] = [
        fast_value - slow_value if fast_value is not None and slow_value is not None else None
        for fast_value, slow_value in zip(fast, slow)
    ]

    valid_values = [value for value in line if value is not None]
    signal_values = ema(valid_values, signal_period)
    signal: list[float | None] = [None] * len(values)
    signal_start = len(values) - len(valid_values)
    for index, value in enumerate(signal_values):
        signal[signal_start + index] = value

    histogram = [
        line_value - signal_value if line_value is not None and signal_value is not None else None
        for line_value, signal_value in zip(line, signal)
    ]
    return {"macd": line, "signal": signal, "histogram": histogram}


def bollinger_bands(
    values: Sequence[float],
    period: int = 20,
    standard_deviations: float = 2.0,
) -> dict[str, list[float | None]]:
    if period < 1:
        raise ValueError("period must be positive")
    if standard_deviations <= 0:
        raise ValueError("standard_deviations must be positive")

    middle = sma(values, period)
    upper: list[float | None] = [None] * len(values)
    lower: list[float | None] = [None] * len(values)

    for index in range(period - 1, len(values)):
        window = values[index - period + 1:index + 1]
        mean = middle[index]
        deviation = sqrt(sum((value - mean) ** 2 for value in window) / period)
        upper[index] = mean + standard_deviations * deviation
        lower[index] = mean - standard_deviations * deviation

    return {"upper": upper, "middle": middle, "lower": lower}


def atr(
    highs: Sequence[float],
    lows: Sequence[float],
    closes: Sequence[float],
    period: int = 14,
) -> list[float | None]:
    if period < 1:
        raise ValueError("period must be positive")
    if not (len(highs) == len(lows) == len(closes)):
        raise ValueError("highs, lows, and closes must have equal lengths")

    result: list[float | None] = [None] * len(closes)
    if len(closes) < period:
        return result

    true_ranges = []
    for index, (high, low) in enumerate(zip(highs, lows)):
        previous_close = closes[index - 1] if index > 0 else closes[index]
        true_ranges.append(max(high - low, abs(high - previous_close), abs(low - previous_close)))

    current = sum(true_ranges[:period]) / period
    result[period - 1] = current
    for index in range(period, len(closes)):
        current = ((current * (period - 1)) + true_ranges[index]) / period
        result[index] = current

    return result

from dataclasses import dataclass

from app.services.indicators import sma


@dataclass(frozen=True)
class Candle:
    timestamp: str
    open: float
    high: float
    low: float
    close: float
    volume: float


def run_sma_backtest(
    candles: list[Candle],
    initial_cash: float,
    fast_period: int,
    slow_period: int,
    exposure_pct: float,
    fee_rate_pct: float,
    slippage_pct: float,
) -> dict:
    if fast_period >= slow_period:
        raise ValueError("fast_period must be smaller than slow_period")
    if len(candles) < slow_period + 2:
        raise ValueError("not enough candles for the selected periods")

    closes = [candle.close for candle in candles]
    fast_values = sma(closes, fast_period)
    slow_values = sma(closes, slow_period)

    cash = float(initial_cash)
    quantity = 0.0
    entry_cost = 0.0
    entry_price = 0.0
    entry_time = ""
    entry_signal_time = ""
    trades = []
    equity_curve = []
    fee_rate = fee_rate_pct / 100
    slippage = slippage_pct / 100
    exposure = exposure_pct / 100
    peak_equity = initial_cash
    max_drawdown_pct = 0.0

    for index, candle in enumerate(candles):
        signal_index = index - 1
        previous_index = index - 2
        should_enter = False
        should_exit = False

        if previous_index >= 0 and slow_values[signal_index] is not None:
            previous_fast = fast_values[previous_index]
            previous_slow = slow_values[previous_index]
            current_fast = fast_values[signal_index]
            current_slow = slow_values[signal_index]
            if all(value is not None for value in (
                previous_fast, previous_slow, current_fast, current_slow
            )):
                should_enter = previous_fast <= previous_slow and current_fast > current_slow
                should_exit = previous_fast >= previous_slow and current_fast < current_slow

        if should_enter and quantity == 0:
            execution_price = candle.open * (1 + slippage)
            allocation = cash * exposure
            entry_fee = allocation * fee_rate
            quantity = max((allocation - entry_fee) / execution_price, 0.0)
            entry_cost = allocation
            entry_price = execution_price
            entry_time = candle.timestamp
            entry_signal_time = candles[signal_index].timestamp
            cash -= allocation

        elif should_exit and quantity > 0:
            execution_price = candle.open * (1 - slippage)
            gross_proceeds = quantity * execution_price
            exit_fee = gross_proceeds * fee_rate
            proceeds = gross_proceeds - exit_fee
            pnl = proceeds - entry_cost
            trades.append({
                "entry_signal_time": entry_signal_time,
                "exit_signal_time": candles[signal_index].timestamp,
                "entry_time": entry_time,
                "exit_time": candle.timestamp,
                "entry_price": round(entry_price, 8),
                "exit_price": round(execution_price, 8),
                "entry_cost": round(entry_cost, 8),
                "exit_proceeds": round(proceeds, 8),
                "profit_loss": round(pnl, 8),
                "return_pct": round((pnl / entry_cost) * 100, 6) if entry_cost else 0.0,
            })
            cash += proceeds
            quantity = 0.0
            entry_cost = 0.0
            entry_price = 0.0
            entry_time = ""
            entry_signal_time = ""

        marked_equity = cash + quantity * candle.close
        equity_curve.append({"timestamp": candle.timestamp, "equity": round(marked_equity, 8)})
        peak_equity = max(peak_equity, marked_equity)
        if peak_equity > 0:
            drawdown = (peak_equity - marked_equity) / peak_equity * 100
            max_drawdown_pct = max(max_drawdown_pct, drawdown)

    if quantity > 0:
        last_candle = candles[-1]
        execution_price = last_candle.close * (1 - slippage)
        gross_proceeds = quantity * execution_price
        exit_fee = gross_proceeds * fee_rate
        proceeds = gross_proceeds - exit_fee
        pnl = proceeds - entry_cost
        trades.append({
            "entry_signal_time": entry_signal_time,
            "exit_signal_time": None,
            "entry_time": entry_time,
            "exit_time": last_candle.timestamp,
            "entry_price": round(entry_price, 8),
            "exit_price": round(execution_price, 8),
            "entry_cost": round(entry_cost, 8),
            "exit_proceeds": round(proceeds, 8),
            "profit_loss": round(pnl, 8),
            "return_pct": round((pnl / entry_cost) * 100, 6) if entry_cost else 0.0,
        })
        cash += proceeds
        equity_curve[-1]["equity"] = round(cash, 8)
        peak_equity = max(peak_equity, cash)
        if peak_equity > 0:
            final_drawdown = (peak_equity - cash) / peak_equity * 100
            max_drawdown_pct = max(max_drawdown_pct, final_drawdown)

    ending_equity = cash
    wins = sum(1 for trade in trades if trade["profit_loss"] > 0)
    losses = sum(1 for trade in trades if trade["profit_loss"] < 0)

    return {
        "initial_cash": round(initial_cash, 8),
        "ending_equity": round(ending_equity, 8),
        "profit_loss": round(ending_equity - initial_cash, 8),
        "total_return_pct": round((ending_equity / initial_cash - 1) * 100, 6),
        "max_drawdown_pct": round(max_drawdown_pct, 6),
        "trade_count": len(trades),
        "win_rate_pct": round((wins / len(trades)) * 100, 6) if trades else 0.0,
        "winning_trades": wins,
        "losing_trades": losses,
        "trades": trades,
        "equity_curve": equity_curve,
        "assumptions": {
            "strategy": "long_only_sma_crossover_educational_example",
            "execution": "next_candle_open_after_signal",
            "fee_rate_pct": fee_rate_pct,
            "slippage_pct": slippage_pct,
            "exposure_pct": exposure_pct,
            "real_orders_enabled": False,
        },
    }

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
    trades = []
    equity_curve = []
    fee_rate = fee_rate_pct / 100
    slippage = slippage_pct / 100
    exposure = exposure_pct / 100
    peak_equity = initial_cash
    max_drawdown_pct = 0.0

    for index, candle in enumerate(candles):
        should_enter = False
        should_exit = False

        if index > 0 and fast_values[index] is not None and slow_values[index] is not None:
            previous_fast = fast_values[index - 1]
            previous_slow = slow_values[index - 1]
            if previous_fast is not None and previous_slow is not None:
                should_enter = previous_fast <= previous_slow and fast_values[index] > slow_values[index]
                should_exit = previous_fast >= previous_slow and fast_values[index] < slow_values[index]

        if should_enter and quantity == 0 and index + 1 < len(candles):
            next_candle = candles[index + 1]
            execution_price = next_candle.open * (1 + slippage)
            allocation = cash * exposure
            entry_fee = allocation * fee_rate
            spend = allocation
            quantity = max((spend - entry_fee) / execution_price, 0.0)
            entry_cost = spend
            entry_price = execution_price
            entry_time = next_candle.timestamp
            cash -= spend

        elif should_exit and quantity > 0:
            execution_price = candle.open * (1 - slippage)
            gross_proceeds = quantity * execution_price
            exit_fee = gross_proceeds * fee_rate
            proceeds = gross_proceeds - exit_fee
            pnl = proceeds - entry_cost
            trades.append({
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
        quantity = 0.0
        equity_curve[-1]["equity"] = round(cash, 8)

    ending_equity = cash
    total_return_pct = (ending_equity / initial_cash - 1) * 100
    wins = sum(1 for trade in trades if trade["profit_loss"] > 0)
    losses = sum(1 for trade in trades if trade["profit_loss"] < 0)

    return {
        "initial_cash": round(initial_cash, 8),
        "ending_equity": round(ending_equity, 8),
        "profit_loss": round(ending_equity - initial_cash, 8),
        "total_return_pct": round(total_return_pct, 6),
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

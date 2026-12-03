from decimal import Decimal, ROUND_HALF_UP


def _money(value: Decimal) -> float:
    return float(value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def simulate_scenario(
    initial_cash: float,
    price_change_pct: float,
    exposure_pct: float,
    fee_rate_pct: float,
) -> dict[str, float]:
    cash = Decimal(str(initial_cash))
    change = Decimal(str(price_change_pct)) / Decimal("100")
    exposure = Decimal(str(exposure_pct)) / Decimal("100")
    fee_rate = Decimal(str(fee_rate_pct)) / Decimal("100")

    invested = cash * exposure
    entry_fee = invested * fee_rate
    position_after_entry_fee = invested - entry_fee
    position_after_price_change = position_after_entry_fee * (Decimal("1") + change)
    exit_fee = position_after_price_change * fee_rate
    ending_value = cash - invested + position_after_price_change - exit_fee
    profit_loss = ending_value - cash

    return {
        "initial_cash": _money(cash),
        "invested_amount": _money(invested),
        "exposure_pct": float(exposure_pct),
        "price_change_pct": float(price_change_pct),
        "entry_fee": _money(entry_fee),
        "exit_fee": _money(exit_fee),
        "ending_value": _money(ending_value),
        "profit_loss": _money(profit_loss),
        "profit_loss_pct": _money((profit_loss / cash) * Decimal("100")),
    }

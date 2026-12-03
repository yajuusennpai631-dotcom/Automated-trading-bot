import pytest

from app.services.simulation import simulate_scenario


def test_flat_price_still_accounts_for_fees():
    result = simulate_scenario(
        initial_cash=100_000,
        price_change_pct=0,
        exposure_pct=50,
        fee_rate_pct=0.1,
    )

    assert result["initial_cash"] == 100_000
    assert result["invested_amount"] == 50_000
    assert result["entry_fee"] == 50
    assert result["exit_fee"] == 49.95
    assert result["ending_value"] == 99_900.05
    assert result["profit_loss"] == -99.95


def test_zero_exposure_keeps_cash_unchanged():
    result = simulate_scenario(
        initial_cash=10_000,
        price_change_pct=25,
        exposure_pct=0,
        fee_rate_pct=0.1,
    )

    assert result["ending_value"] == 10_000
    assert result["profit_loss"] == 0


def test_full_loss_does_not_make_position_negative():
    result = simulate_scenario(
        initial_cash=10_000,
        price_change_pct=-99.99,
        exposure_pct=100,
        fee_rate_pct=0,
    )

    assert result["ending_value"] == 1
    assert result["profit_loss"] == -9_999


def test_invalid_price_change_is_rejected_by_api_schema():
    from app.schemas import SimulationRequest
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        SimulationRequest(
            initial_cash=10_000,
            price_change_pct=-100,
            exposure_pct=100,
            fee_rate_pct=0,
        )

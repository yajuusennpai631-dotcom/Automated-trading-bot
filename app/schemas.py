from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class SimulationRequest(BaseModel):
    initial_cash: float = Field(gt=0, le=1_000_000_000)
    price_change_pct: float = Field(ge=-99.99, le=1_000)
    exposure_pct: float = Field(ge=0, le=100)
    fee_rate_pct: float = Field(default=0.1, ge=0, le=5)


class SimulationResult(BaseModel):
    initial_cash: float
    invested_amount: float
    exposure_pct: float
    price_change_pct: float
    entry_fee: float
    exit_fee: float
    ending_value: float
    profit_loss: float
    profit_loss_pct: float


class SavedSimulation(SimulationResult):
    id: int
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class MarketAnalysisRequest(BaseModel):
    symbol: str = Field(min_length=2, max_length=20)
    last_price: float = Field(gt=0)
    change_pct: float = Field(ge=-100, le=1_000)
    volume: float = Field(ge=0)

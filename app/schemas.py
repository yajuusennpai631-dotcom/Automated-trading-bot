from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, model_validator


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


class TechnicalIndicatorsInput(BaseModel):
    sma: float | None = Field(default=None, gt=0)
    rsi: float | None = Field(default=None, ge=0, le=100)
    macd: float | None = None
    macd_signal: float | None = None
    macd_histogram: float | None = None
    bollinger_upper: float | None = Field(default=None, gt=0)
    bollinger_middle: float | None = Field(default=None, gt=0)
    bollinger_lower: float | None = Field(default=None, gt=0)
    atr: float | None = Field(default=None, ge=0)


class MarketAnalysisRequest(BaseModel):
    symbol: str = Field(min_length=2, max_length=20)
    last_price: float = Field(gt=0)
    change_pct: float = Field(ge=-100, le=1_000)
    volume: float = Field(ge=0)
    indicators: TechnicalIndicatorsInput | None = None


class CandleInput(BaseModel):
    timestamp: str = Field(min_length=1, max_length=64)
    open: float = Field(gt=0)
    high: float = Field(gt=0)
    low: float = Field(gt=0)
    close: float = Field(gt=0)
    volume: float = Field(ge=0)

    @model_validator(mode="after")
    def validate_ohlc(self):
        if self.high < max(self.open, self.close, self.low):
            raise ValueError("high must be the highest candle price")
        if self.low > min(self.open, self.close, self.high):
            raise ValueError("low must be the lowest candle price")
        return self


class BacktestRequest(BaseModel):
    candles: list[CandleInput] = Field(min_length=10, max_length=10000)
    initial_cash: float = Field(gt=0, le=1_000_000_000)
    fast_period: int = Field(ge=2, le=100)
    slow_period: int = Field(ge=3, le=500)
    exposure_pct: float = Field(gt=0, le=100)
    fee_rate_pct: float = Field(default=0.1, ge=0, le=5)
    slippage_pct: float = Field(default=0.05, ge=0, le=5)

    @model_validator(mode="after")
    def validate_periods(self):
        if self.fast_period >= self.slow_period:
            raise ValueError("fast_period must be smaller than slow_period")
        if len(self.candles) < self.slow_period + 2:
            raise ValueError("not enough candles for the selected periods")
        return self


class IndicatorsRequest(BaseModel):
    candles: list[CandleInput] = Field(min_length=2, max_length=10000)
    sma_period: int = Field(default=20, ge=2, le=500)
    rsi_period: int = Field(default=14, ge=2, le=500)
    macd_fast_period: int = Field(default=12, ge=2, le=100)
    macd_slow_period: int = Field(default=26, ge=3, le=200)
    macd_signal_period: int = Field(default=9, ge=2, le=100)
    bollinger_period: int = Field(default=20, ge=2, le=500)
    bollinger_stddev: float = Field(default=2.0, gt=0, le=5)
    atr_period: int = Field(default=14, ge=2, le=500)

    @model_validator(mode="after")
    def validate_indicator_periods(self):
        if self.macd_fast_period >= self.macd_slow_period:
            raise ValueError("macd_fast_period must be smaller than macd_slow_period")
        return self


class MarketDataRequest(BaseModel):
    pair: str = Field(default="XBTUSD", min_length=3, max_length=20, pattern=r"^[A-Za-z0-9]+$")
    interval: int = Field(default=60)
    limit: int = Field(default=300, ge=1, le=720)

    @model_validator(mode="after")
    def validate_interval(self):
        if self.interval not in {1, 5, 15, 30, 60, 240, 1440, 10080, 21600}:
            raise ValueError("unsupported Kraken OHLC interval")
        return self

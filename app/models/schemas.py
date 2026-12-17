from datetime import datetime

from pydantic import BaseModel, Field


class GoldQuote(BaseModel):
    buy_price: float = Field(gt=0)
    sell_price: float = Field(ge=0)
    # NGJS01 仅提供当前买卖价和报价时间；日内行情字段允许为空。
    high: float | None = None
    low: float | None = None
    open: float | None = None
    prev_close: float | None = Field(default=None, gt=0)
    change_amount: float | None = None
    change_pct: float | None = None
    source_timestamp: str
    fetched_at: datetime

    @property
    def spread(self) -> float:
        return round(self.buy_price - self.sell_price, 2)


class AlertDecision(BaseModel):
    should_notify: bool
    reason: str
    price_change: float = 0.0
    baseline_price: float | None = None
    rule: str = "cumulative"
    window_seconds: int | None = None

    @property
    def price_change_pct(self) -> float:
        if self.baseline_price is None or self.baseline_price <= 0:
            return 0.0
        return self.price_change / self.baseline_price * 100

    @property
    def direction(self) -> int:
        if self.price_change > 0:
            return 1
        if self.price_change < 0:
            return -1
        return 0

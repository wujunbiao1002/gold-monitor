"""小窗价格告警的独立基准、冷却与事件标记。"""

from datetime import datetime
from uuid import uuid4

from app.database import StateDatabase
from app.models.schemas import AlertDecision
from app.services.rules import decide_alert


def evaluate_widget_alert(
    database: StateDatabase,
    market: str,
    current_price: float,
    now: datetime,
    *,
    threshold: float,
    short_window_price: float | None,
    short_window_seconds: int,
    short_window_threshold: float,
    long_window_price: float | None,
    long_window_seconds: int,
    long_window_threshold: float,
    cooldown_seconds: int,
) -> AlertDecision:
    prefix = f"widget_{market}"
    baseline = database.get_float(f"{prefix}_baseline_price")
    if baseline is None:
        database._set_values({f"{prefix}_baseline_price": str(current_price)})
        return AlertDecision(should_notify=False, reason="小窗首次记录基准", rule="startup")
    decision = decide_alert(
        current_price=current_price,
        last_notified_price=baseline,
        threshold=threshold,
        send_on_startup=False,
        short_window_price=short_window_price,
        short_window_seconds=short_window_seconds,
        short_window_threshold=short_window_threshold,
        long_window_price=long_window_price,
        long_window_seconds=long_window_seconds,
        long_window_threshold=long_window_threshold,
        last_notified_direction=database.get_int(f"{prefix}_last_direction"),
        last_notified_at=database.get_datetime(f"{prefix}_last_triggered_at"),
        cooldown_seconds=cooldown_seconds,
        now=now,
    )
    if decision.should_notify:
        database._set_values({
            f"{prefix}_baseline_price": str(current_price),
            f"{prefix}_last_direction": str(decision.direction),
            f"{prefix}_last_triggered_at": now.isoformat(),
            f"{prefix}_last_alert_at": f"{now.isoformat()}/{uuid4().hex}",
        })
    return decision

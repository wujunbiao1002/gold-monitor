from datetime import datetime
from decimal import Decimal

from app.models.schemas import AlertDecision


def decide_alert(
    current_price: float,
    last_notified_price: float | None,
    threshold: float,
    send_on_startup: bool,
    *,
    short_window_price: float | None = None,
    short_window_seconds: int = 300,
    short_window_threshold: float = 0.5,
    long_window_price: float | None = None,
    long_window_seconds: int = 900,
    long_window_threshold: float = 1.0,
    last_notified_direction: int = 0,
    last_notified_at: datetime | None = None,
    cooldown_seconds: int = 0,
    now: datetime | None = None,
    unit: str = "元/克",
) -> AlertDecision:
    """按百分比阈值与同向冷却生成提醒，0.5 表示 0.5%。"""
    if last_notified_price is None:
        if send_on_startup:
            return AlertDecision(
                should_notify=True,
                reason="首次启动，发送基准报价",
                rule="startup",
            )
        return AlertDecision(
            should_notify=False,
            reason="首次启动，仅记录基准报价",
            rule="startup",
        )

    candidates = [
        _candidate(
            current_price,
            short_window_price,
            short_window_threshold,
            "short_window",
            short_window_seconds,
        ),
        _candidate(
            current_price,
            long_window_price,
            long_window_threshold,
            "long_window",
            long_window_seconds,
        ),
        _candidate(
            current_price,
            last_notified_price,
            threshold,
            "cumulative",
            None,
        ),
    ]
    triggered_candidates = [item for item in candidates if item is not None]
    if not triggered_candidates:
        return AlertDecision(
            should_notify=False,
            reason="当前累计变动和滚动窗口变动均未达到提醒阈值",
            price_change=round(current_price - last_notified_price, 2),
            baseline_price=last_notified_price,
        )

    candidate = next(
        (
            item
            for item in triggered_candidates
            if last_notified_direction
            and (1 if item[0] > 0 else -1) != last_notified_direction
        ),
        triggered_candidates[0],
    )
    price_change, baseline_price, rule, window_seconds, rule_threshold = candidate
    current_direction = 1 if price_change > 0 else -1
    now = now or datetime.now().astimezone()
    if (
        cooldown_seconds > 0
        and last_notified_direction == current_direction
        and last_notified_at is not None
    ):
        elapsed_seconds = (now - last_notified_at).total_seconds()
        if elapsed_seconds < cooldown_seconds:
            return AlertDecision(
                should_notify=False,
                reason=(
                    f"同向{_direction_label(price_change)}冷却中，"
                    f"剩余约 {int(cooldown_seconds - elapsed_seconds)} 秒"
                ),
                price_change=price_change,
                baseline_price=baseline_price,
                rule=rule,
                window_seconds=window_seconds,
            )

    reference = (
        f"过去 {window_seconds // 60} 分钟"
        if window_seconds is not None
        else "相对上次成功提醒"
    )
    return AlertDecision(
        should_notify=True,
        reason=(
            f"{reference}{_direction_label(price_change)} "
            f"{abs(price_change / baseline_price * 100):.2f}%"
            f"（{abs(price_change):.2f} {unit}），达到 {rule_threshold:g}%阈值"
        ),
        price_change=price_change,
        baseline_price=baseline_price,
        rule=rule,
        window_seconds=window_seconds,
    )


def _candidate(
    current_price: float,
    baseline_price: float | None,
    threshold: float,
    rule: str,
    window_seconds: int | None,
) -> tuple[float, float, str, int | None, float] | None:
    if baseline_price is None or baseline_price <= 0:
        return None
    change = Decimal(str(current_price)) - Decimal(str(baseline_price))
    percentage = abs(change) / Decimal(str(baseline_price)) * 100
    if percentage < Decimal(str(threshold)):
        return None
    return float(change), baseline_price, rule, window_seconds, threshold


def _direction_label(price_change: float) -> str:
    return "上涨" if price_change > 0 else "下跌"

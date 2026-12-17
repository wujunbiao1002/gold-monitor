from datetime import datetime, timedelta

import pytest

from app.services.rules import decide_alert


@pytest.mark.parametrize(
    ("current", "baseline", "threshold", "expected"),
    [
        (100.0, 99.0, 1.0, True),
        (99.0, 100.0, 1.0, True),
        (100.99, 100.0, 1.0, False),
        (100.0, 100.0, 1.0, False),
    ],
)
def test_price_threshold(current: float, baseline: float, threshold: float, expected: bool) -> None:
    decision = decide_alert(current, baseline, threshold, send_on_startup=True)

    assert decision.should_notify is expected


def test_first_quote_can_send_baseline() -> None:
    decision = decide_alert(100.0, None, 1.0, send_on_startup=True)

    assert decision.should_notify is True
    assert decision.baseline_price is None


def test_first_quote_can_only_record_baseline() -> None:
    decision = decide_alert(100.0, None, 1.0, send_on_startup=False)

    assert decision.should_notify is False


def test_short_window_detects_fast_two_way_movement() -> None:
    decision = decide_alert(
        current_price=100.6,
        last_notified_price=100.0,
        threshold=1.0,
        send_on_startup=True,
        short_window_price=99.5,
        short_window_seconds=300,
        short_window_threshold=1.0,
    )

    assert decision.should_notify is True
    assert decision.rule == "short_window"
    assert decision.price_change == 1.1
    assert "过去 5 分钟上涨" in decision.reason


def test_same_direction_alert_respects_cooldown() -> None:
    now = datetime.now().astimezone()
    decision = decide_alert(
        current_price=101.0,
        last_notified_price=100.0,
        threshold=1.0,
        send_on_startup=True,
        last_notified_direction=1,
        last_notified_at=now - timedelta(seconds=30),
        cooldown_seconds=300,
        now=now,
    )

    assert decision.should_notify is False
    assert "冷却中" in decision.reason


def test_reverse_movement_bypasses_same_direction_cooldown() -> None:
    now = datetime.now().astimezone()
    decision = decide_alert(
        current_price=99.0,
        last_notified_price=100.0,
        threshold=1.0,
        send_on_startup=True,
        last_notified_direction=1,
        last_notified_at=now - timedelta(seconds=30),
        cooldown_seconds=300,
        now=now,
    )

    assert decision.should_notify is True
    assert decision.price_change == -1.0
    assert "相对上次成功提醒下跌" in decision.reason


@pytest.mark.parametrize("baseline", [800.0, 3600.0])
@pytest.mark.parametrize("direction", [1, -1])
@pytest.mark.parametrize("rule,threshold", [("short_window", 0.5), ("long_window", 1.0), ("cumulative", 1.0)])
def test_percentage_rules_at_boundary_and_below(baseline, direction, rule, threshold):
    for percent, expected in [(threshold - 0.001, False), (threshold, True)]:
        current = baseline * (1 + direction * percent / 100)
        kwargs = dict(current_price=round(current, 6), last_notified_price=baseline,
                      threshold=100, send_on_startup=False,
                      short_window_threshold=100, long_window_threshold=100)
        if rule == "cumulative":
            kwargs["threshold"] = threshold
        else:
            kwargs[f"{rule}_price"] = baseline
            kwargs[f"{rule}_threshold"] = threshold
        decision = decide_alert(**kwargs)
        assert decision.should_notify is expected
        if expected:
            assert decision.rule == rule
            assert abs(decision.price_change_pct) == pytest.approx(threshold)
            assert f"达到 {threshold:g}%阈值" in decision.reason


def test_percentage_comparison_keeps_sub_cent_precision():
    decision = decide_alert(1.005, 1, 0.5, False)
    assert decision.should_notify
    assert decision.price_change == 0.005
    assert decision.price_change_pct == pytest.approx(0.5)


def test_invalid_window_baseline_is_ignored():
    decision = decide_alert(800, 800, 1, False, short_window_price=0)
    assert not decision.should_notify

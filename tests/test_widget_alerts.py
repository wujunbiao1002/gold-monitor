from datetime import datetime, timedelta
from unittest.mock import Mock
from zoneinfo import ZoneInfo

import pytest

from app.database import StateDatabase
from app.models.schemas import GoldQuote
from app.services.intl_gold import IntlQuote
from app.services.intl_monitor import IntlGoldMonitor
from app.services.monitor_loop import GoldMonitor
from app.services.trading_hours import DEFAULT_INTL_SCHEDULE
from app.services.widget_alerts import evaluate_widget_alert


def test_local_alert_state_is_independent_and_persistent(tmp_path):
    db = StateDatabase(tmp_path / "monitor.db")
    db.initialize()
    now = datetime(2026, 8, 18, 10, tzinfo=ZoneInfo("Asia/Shanghai"))
    options = dict(threshold=1, short_window_price=None, short_window_seconds=300,
                   short_window_threshold=0.5, long_window_price=None,
                   long_window_seconds=900, long_window_threshold=1, cooldown_seconds=300)
    for market in ("ccb", "intl"):
        assert not evaluate_widget_alert(db, market, 800, now, **options).should_notify
    assert evaluate_widget_alert(db, "ccb", 808, now, **options).should_notify
    marker = db.get_text("widget_ccb_last_alert_at")
    assert marker
    assert db.get_text("widget_intl_last_alert_at") is None
    assert db.get_text("last_notified_at") is None
    assert db.get_text("intl_last_notified_at") is None
    reopened = StateDatabase(tmp_path / "monitor.db")
    assert not evaluate_widget_alert(reopened, "ccb", 820, now + timedelta(seconds=1), **options).should_notify
    assert reopened.get_text("widget_ccb_last_alert_at") == marker
    assert evaluate_widget_alert(reopened, "ccb", 790, now, **options).should_notify
    assert reopened.get_text("widget_ccb_last_alert_at") != marker


@pytest.mark.parametrize("market", ["ccb", "intl"])
@pytest.mark.parametrize("enabled", [False, True])
def test_monitor_records_local_alert_before_feishu_disabled_or_failure(tmp_path, market, enabled):
    db = StateDatabase(tmp_path / "monitor.db")
    db.initialize()
    now = datetime(2026, 8, 18, 10, tzinfo=ZoneInfo("Asia/Shanghai"))
    client = Mock()
    notifier = Mock(enabled=enabled)
    notifier.send_gold_alert.side_effect = RuntimeError("send failed")
    notifier.send_intl_alert.side_effect = RuntimeError("send failed")
    common = dict(client=client, notifier=notifier, database=db, threshold=1,
                  short_window_seconds=300, short_window_threshold=0.5,
                  long_window_seconds=900, long_window_threshold=1, cooldown_seconds=300,
                  history_retention_hours=24, display_timezone="Asia/Shanghai")
    if market == "ccb":
        monitor = GoldMonitor(**common, send_on_startup=False,
                              source_failure_alert_threshold=3,
                              source_failure_alert_cooldown_seconds=1800,
                              quote_stale_seconds=180, quote_stale_alert_cooldown_seconds=1800)
        db._set_values({"last_notified_buy_price": "800"})
    else:
        monitor = IntlGoldMonitor(**common, schedule=DEFAULT_INTL_SCHEDULE,
                                  failure_alert_threshold=3, failure_alert_cooldown_seconds=1800)
        db.set_intl_baseline(800)
    for price in (800, 808):
        if market == "ccb":
            client.fetch_quote.return_value = GoldQuote(
                buy_price=price, sell_price=price - 6,
                source_timestamp=now.strftime("%Y-%m-%d %H:%M:%S"), fetched_at=now)
        else:
            client.fetch_quote.return_value = IntlQuote(
                "FX_IDC:XAUUSD", price, 0, 0, "market", int(now.timestamp()), now)
        if enabled and price == 808:
            with pytest.raises(RuntimeError, match="send failed"):
                monitor.tick(now)
        else:
            monitor.tick(now)
    assert db.get_text(f"widget_{market}_last_alert_at")
    assert db.get_float(f"widget_{market}_baseline_price") == 808
    assert db.get_text("last_notified_at") is None
    assert db.get_text("intl_last_notified_at") is None
    if not enabled:
        notifier.send_gold_alert.assert_not_called()
        notifier.send_intl_alert.assert_not_called()

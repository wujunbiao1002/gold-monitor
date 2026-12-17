from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from app.database import StateDatabase
from app.models.schemas import GoldQuote
from app.services.monitor_loop import GoldMonitor
from app.services.notifier import FeishuNotificationError


class FakeClient:
    def __init__(self, quote: GoldQuote) -> None:
        self.quote = quote

    def fetch_quote(self) -> GoldQuote:
        return self.quote


class FailingNotifier:
    def send_gold_alert(self, *_args, **_kwargs) -> str:
        raise FeishuNotificationError("模拟飞书失败")


class RecordingNotifier:
    def __init__(self) -> None:
        self.system_alerts: list[tuple[str, str]] = []

    def send_system_alert(self, title: str, content: str, **_kwargs) -> str:
        self.system_alerts.append((title, content))
        return "system-alert-id"


def test_failed_notification_does_not_commit_notified_price(tmp_path) -> None:
    now = datetime(2026, 8, 18, 10, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
    quote = GoldQuote(
        buy_price=888.5,
        sell_price=882.5,
        high=890,
        low=880,
        open=885,
        prev_close=886,
        change_amount=2.5,
        change_pct=0.28,
        source_timestamp=now.strftime("%Y-%m-%d %H:%M:%S"),
        fetched_at=now,
    )
    database = StateDatabase(tmp_path / "monitor.db")
    database.initialize()
    monitor = GoldMonitor(
        client=FakeClient(quote),
        notifier=FailingNotifier(),
        database=database,
        threshold=1,
        send_on_startup=True,
        short_window_seconds=300,
        short_window_threshold=1,
        long_window_seconds=900,
        long_window_threshold=2,
        cooldown_seconds=300,
        history_retention_hours=24,
        source_failure_alert_threshold=3,
        source_failure_alert_cooldown_seconds=1800,
        quote_stale_seconds=180,
        quote_stale_alert_cooldown_seconds=1800,
        display_timezone="Asia/Shanghai",
    )

    with pytest.raises(FeishuNotificationError):
        monitor.tick(now=now)

    assert database.get_float("last_seen_buy_price") == 888.5
    assert database.get_float("last_notified_buy_price") is None


def test_failure_alert_is_sent_once_per_cooldown(tmp_path) -> None:
    database = StateDatabase(tmp_path / "monitor.db")
    database.initialize()
    notifier = RecordingNotifier()
    monitor = GoldMonitor(
        client=None,
        notifier=notifier,
        database=database,
        threshold=1,
        send_on_startup=True,
        short_window_seconds=300,
        short_window_threshold=1,
        long_window_seconds=900,
        long_window_threshold=2,
        cooldown_seconds=300,
        history_retention_hours=24,
        source_failure_alert_threshold=3,
        source_failure_alert_cooldown_seconds=1800,
        quote_stale_seconds=180,
        quote_stale_alert_cooldown_seconds=1800,
        display_timezone="Asia/Shanghai",
    )

    monitor.handle_failure(RuntimeError("连接超时"), failure_count=3)
    monitor.handle_failure(RuntimeError("连接超时"), failure_count=4)

    assert len(notifier.system_alerts) == 1
    assert "数据源异常" in notifier.system_alerts[0][0]


def test_quote_stale_duration_uses_ccb_timestamp(tmp_path) -> None:
    database = StateDatabase(tmp_path / "monitor.db")
    database.initialize()
    monitor = GoldMonitor(
        client=None,
        notifier=RecordingNotifier(),
        database=database,
        threshold=1,
        send_on_startup=True,
        short_window_seconds=300,
        short_window_threshold=1,
        long_window_seconds=900,
        long_window_threshold=2,
        cooldown_seconds=300,
        history_retention_hours=24,
        source_failure_alert_threshold=3,
        source_failure_alert_cooldown_seconds=1800,
        quote_stale_seconds=180,
        quote_stale_alert_cooldown_seconds=1800,
        display_timezone="Asia/Shanghai",
    )
    now = datetime.now().astimezone()
    quote = GoldQuote(
        buy_price=888.5,
        sell_price=882.5,
        high=890,
        low=880,
        open=885,
        prev_close=886,
        change_amount=2.5,
        change_pct=0.28,
        source_timestamp=(now - timedelta(minutes=4)).strftime("%Y-%m-%d %H:%M:%S"),
        fetched_at=now,
    )

    assert monitor._quote_stale_seconds(quote, now) >= 180


def test_disabled_feishu_keeps_quotes_and_notification_state(tmp_path):
    from app.services.notifier import FeishuNotifier

    now = datetime(2026, 8, 18, 10, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
    quote = GoldQuote(buy_price=888.5, sell_price=882.5,
                      source_timestamp=now.strftime("%Y-%m-%d %H:%M:%S"), fetched_at=now)
    database = StateDatabase(tmp_path / "monitor.db")
    database.initialize()
    database.record_notification("previous", quote.model_copy(update={"buy_price": 800}), 0)
    before = database.get_datetime("last_notified_at")
    monitor = GoldMonitor(
        client=FakeClient(quote),
        notifier=FeishuNotifier("", "", "", "open_id", 1, "Asia/Shanghai", enabled=False),
        database=database, threshold=1, send_on_startup=True,
        short_window_seconds=300, short_window_threshold=0.5,
        long_window_seconds=900, long_window_threshold=1, cooldown_seconds=300,
        history_retention_hours=24, source_failure_alert_threshold=3,
        source_failure_alert_cooldown_seconds=1800, quote_stale_seconds=180,
        quote_stale_alert_cooldown_seconds=1800, display_timezone="Asia/Shanghai",
    )
    assert monitor.tick(now).rule == "disabled"
    monitor.handle_failure(RuntimeError("offline"), 3)
    assert database.get_latest_price()["buy_price"] == 888.5
    assert database.get_window_price(300, now + timedelta(minutes=5)) == 888.5
    assert database.get_float("last_notified_buy_price") == 800
    assert database.get_datetime("last_notified_at") == before
    assert database.get_datetime("last_source_failure_alert_at") is None
    assert database.get_datetime("last_quote_stale_alert_at") is None


@pytest.mark.parametrize("rule,short_threshold,long_threshold,elapsed", [
    ("short_window", 0.5, 1, 300),
    ("long_window", 2, 1, 900),
    ("cumulative", 2, 2, 60),
])
def test_silent_start_persists_baseline_and_enables_later_alerts(
    tmp_path, rule, short_threshold, long_threshold, elapsed,
):
    from unittest.mock import Mock

    now = datetime(2026, 8, 18, 10, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
    quote = GoldQuote(buy_price=800, sell_price=794,
                      source_timestamp=now.strftime("%Y-%m-%d %H:%M:%S"), fetched_at=now)
    path = tmp_path / "monitor.db"
    database = StateDatabase(path)
    database.initialize()
    notifier = Mock(enabled=True)
    notifier.send_gold_alert.return_value = "later-price-alert"
    client = FakeClient(quote)
    options = dict(
        client=client, notifier=notifier, threshold=1, send_on_startup=False,
        short_window_seconds=300, short_window_threshold=short_threshold,
        long_window_seconds=900, long_window_threshold=long_threshold, cooldown_seconds=300,
        history_retention_hours=24, source_failure_alert_threshold=3,
        source_failure_alert_cooldown_seconds=1800, quote_stale_seconds=180,
        quote_stale_alert_cooldown_seconds=1800, display_timezone="Asia/Shanghai",
    )
    monitor = GoldMonitor(database=database, **options)
    assert monitor.tick(now).rule == "startup"
    assert database.get_float("last_notified_buy_price") == 800
    assert database.get_datetime("last_notified_at") is None
    assert database.get_int("last_notified_direction") == 0
    notifier.send_gold_alert.assert_not_called()
    with database._connection() as connection:
        assert connection.execute("SELECT COUNT(*) FROM notification_events").fetchone()[0] == 0

    # 重建监控对象后读取已持久化的静默基准。
    database = StateDatabase(path)
    monitor = GoldMonitor(database=database, **options)
    later = now + timedelta(seconds=elapsed)
    client.quote = quote.model_copy(update={
        "buy_price": 808, "sell_price": 802, "fetched_at": later,
        "source_timestamp": later.strftime("%Y-%m-%d %H:%M:%S"),
    })
    decision = monitor.tick(later)
    assert decision.should_notify
    assert decision.rule == rule
    notifier.send_gold_alert.assert_called_once()
    assert database.get_float("last_notified_buy_price") == 808
    assert database.get_datetime("last_notified_at") is not None
    # 重试初始化不会覆盖现有成功通知基准。
    database.initialize_ccb_baseline(700)
    assert database.get_float("last_notified_buy_price") == 808

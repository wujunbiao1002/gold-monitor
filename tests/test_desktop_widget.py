from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from app.database import StateDatabase
from app.desktop_widget import DOWN_COLOR, UP_COLOR, build_snapshot, format_change
from app.models.schemas import GoldQuote

TZ = ZoneInfo("Asia/Shanghai")


def make_quote(buy_price: float, fetched_at: datetime) -> GoldQuote:
    return GoldQuote(
        buy_price=buy_price,
        sell_price=buy_price - 6,
        source_timestamp=fetched_at.strftime("%Y-%m-%d %H:%M:%S"),
        fetched_at=fetched_at,
    )


def make_database(tmp_path) -> StateDatabase:
    database = StateDatabase(tmp_path / "monitor.db")
    database.initialize()
    return database


def test_snapshot_shows_latest_price_and_window_changes(tmp_path) -> None:
    database = make_database(tmp_path)
    now = datetime(2026, 8, 18, 10, 0, tzinfo=TZ)
    database.set_last_seen(make_quote(880.0, now - timedelta(minutes=16)), 24)
    database.set_last_seen(make_quote(887.5, now - timedelta(minutes=6)), 24)
    database.set_last_seen(make_quote(889.0, now - timedelta(seconds=10)), 24)

    snapshot = build_snapshot(database, now, TZ, 300, 900, 180)

    assert snapshot.buy_price == 889.0
    assert snapshot.sell_price == 883.0
    assert snapshot.short_change == 1.5
    assert snapshot.long_change == 9.0
    assert snapshot.status == "运行中"
    assert not snapshot.status_is_warning


def test_snapshot_without_data_waits_for_first_quote(tmp_path) -> None:
    database = make_database(tmp_path)
    now = datetime(2026, 8, 18, 10, 0, tzinfo=TZ)

    snapshot = build_snapshot(database, now, TZ, 300, 900, 180)

    assert snapshot.buy_price is None
    assert snapshot.short_change is None
    assert snapshot.status == "等待首个报价"


def test_snapshot_reports_failures_and_stale_data(tmp_path) -> None:
    database = make_database(tmp_path)
    now = datetime(2026, 8, 18, 10, 0, tzinfo=TZ)
    database.set_last_seen(make_quote(889.0, now - timedelta(minutes=10)), 24)

    stale = build_snapshot(database, now, TZ, 300, 900, 180)
    assert stale.status == "数据未更新"
    assert stale.status_is_warning

    database.increment_failure_count()
    failed = build_snapshot(database, now, TZ, 300, 900, 180)
    assert failed.status == "采集失败 1 次"


def test_snapshot_outside_trading_hours(tmp_path) -> None:
    database = make_database(tmp_path)
    sunday = datetime(2026, 8, 16, 10, 0, tzinfo=TZ)

    snapshot = build_snapshot(database, sunday, TZ, 300, 900, 180)

    assert snapshot.status == "非交易时段"


def test_snapshot_day_change_uses_prev_close(tmp_path) -> None:
    database = make_database(tmp_path)
    now = datetime(2026, 8, 18, 10, 0, tzinfo=TZ)
    database.set_last_seen(make_quote(769.61, now - timedelta(seconds=10)), 24)

    without_reference = build_snapshot(database, now, TZ, 300, 900, 180)
    assert without_reference.day_change is None
    assert without_reference.day_change_pct is None

    reference = make_quote(769.61, now).model_copy(update={"prev_close": 742.87})
    database.set_daily_reference(reference)
    snapshot = build_snapshot(database, now, TZ, 300, 900, 180)

    assert snapshot.day_change == 26.74
    assert snapshot.day_change_pct == 3.6


def test_daily_reference_updater_respects_interval_and_failures(tmp_path) -> None:
    from app.services.daily_reference import DailyReferenceUpdater
    from app.services.quote_sources import QuoteSource

    now = datetime(2026, 8, 18, 10, 0, tzinfo=TZ)

    class FakeSource(QuoteSource):
        name = "fake"

        def __init__(self) -> None:
            self.calls = 0
            self.fail = False

        def fetch_quote(self) -> GoldQuote:
            self.calls += 1
            if self.fail:
                raise RuntimeError("超时")
            return make_quote(770.0, now).model_copy(update={"prev_close": 750.0})

    database = make_database(tmp_path)
    source = FakeSource()
    clock = [0.0]
    updater = DailyReferenceUpdater(source, database, 300, TZ, clock=lambda: clock[0])

    assert updater.maybe_update(now)
    assert database.get_float("daily_prev_close") == 750.0
    clock[0] = 100
    assert not updater.maybe_update(now)  # 未到间隔
    assert source.calls == 1

    clock[0] = 400
    source.fail = True
    assert not updater.maybe_update(now)  # 失败不抛异常，保留旧基准
    assert database.get_float("daily_prev_close") == 750.0

    sunday = datetime(2026, 8, 16, 10, 0, tzinfo=TZ)
    clock[0] = 1000
    assert not updater.maybe_update(sunday)  # 非交易时段不请求
    assert source.calls == 2


def test_quote_timestamp_shows_time_to_seconds_only(tmp_path) -> None:
    from app.desktop_widget import format_quote_timestamp

    assert format_quote_timestamp("2026-11-26 14:15:20.978") == "14:15:20"
    assert format_quote_timestamp("2026-11-26 14:27:00") == "14:27:00"
    assert format_quote_timestamp("") == "--"

    database = make_database(tmp_path)
    now = datetime(2026, 8, 18, 10, 0, tzinfo=TZ)
    quote = make_quote(889.0, now - timedelta(seconds=5)).model_copy(
        update={"source_timestamp": "2026-08-18 09:59:55.123"}
    )
    database.set_last_seen(quote, 24)
    assert build_snapshot(database, now, TZ, 300, 900, 180).source_timestamp == "09:59:55"


def test_status_hint_hidden_when_running() -> None:
    from app.desktop_widget import status_hint

    assert status_hint("运行中") == ""
    assert status_hint("非交易时段") == "休市"
    assert status_hint("数据未更新") == "数据未更新"
    assert status_hint("采集失败 3 次") == "采集失败 3 次"


def test_format_change_uses_red_up_green_down() -> None:
    assert format_change(1.5) == ("+1.50", UP_COLOR)
    assert format_change(-0.3) == ("-0.30", DOWN_COLOR)
    assert format_change(None)[0] == "--"


def test_window_percentage_uses_each_window_baseline(tmp_path) -> None:
    import pytest
    from app.desktop_widget import build_intl_snapshot, window_change, format_window_change
    from app.services.intl_gold import IntlQuote

    database = make_database(tmp_path)
    now = datetime(2026, 8, 18, 10, 0, tzinfo=TZ)
    for minutes, price in [(16, 800.0), (6, 804.0), (0, 808.0)]:
        timestamp = now - timedelta(minutes=minutes)
        database.set_last_seen(make_quote(price, timestamp), 24)
        database.set_intl_last_seen(
            IntlQuote("FX_IDC:XAUUSD", price * 4, None, None, "market", int(timestamp.timestamp()), timestamp),
            24, record_history=True,
        )
    for builder in (build_snapshot, build_intl_snapshot):
        snapshot = builder(database, now, TZ, 300, 900, 180)
        assert snapshot.short_change_pct == pytest.approx(4 / 804 * 100)
        assert snapshot.long_change_pct == pytest.approx(1.0)
    assert window_change(800, None) == (None, None)
    assert window_change(None, 800) == (None, None)
    assert window_change(800, 0) == (None, None)
    assert window_change(800, -1) == (None, None)
    assert format_window_change(4, 0.5) == ("+0.50%（+4.00）", UP_COLOR)
    assert format_window_change(-4, -0.5) == ("-0.50%（-4.00）", DOWN_COLOR)
    assert format_window_change(0, 0)[0] == "0.00%（0.00）"
    assert format_window_change(None, None)[0] == "--"


def test_alert_dot_blinks_for_current_page_and_acknowledges(tmp_path) -> None:
    from unittest.mock import Mock
    from app.desktop_widget import ALERT_BLINK_MS, BG_COLOR, DesktopWidget

    database = make_database(tmp_path)
    widget = DesktopWidget.__new__(DesktopWidget)
    widget.database = database
    widget.page = "ccb"
    widget.intl_enabled = True
    widget._seen_alert = {"ccb": None, "intl": None}
    widget._alert_pending = False
    widget._blink_visible = False
    widget.dot_label = Mock()
    widget.root = Mock()

    # 飞书历史通知不会触发独立小窗红点。
    database._set_values({"last_notified_at": "feishu-only"})
    widget._update_alert_dot()
    assert not widget._alert_pending

    database._set_values({"widget_ccb_last_alert_at": "local-1"})
    widget._update_alert_dot()
    assert widget._alert_pending
    widget.dot_label.configure.assert_called_with(fg=UP_COLOR)
    widget._blink_alert()
    widget.dot_label.configure.assert_called_with(fg=BG_COLOR)
    widget.root.after.assert_called_with(ALERT_BLINK_MS, widget._blink_alert)
    widget._blink_alert()
    widget.dot_label.configure.assert_called_with(fg=UP_COLOR)

    # 两页都有未读时，只确认当前页，另一页仍保留提示。
    database._set_values({"widget_intl_last_alert_at": "local-2"})
    widget.acknowledge_alert()
    assert widget._seen_alert["ccb"] == "local-1"
    assert widget._alert_pending
    widget.page = "intl"
    widget.acknowledge_alert()
    assert not widget._alert_pending
    widget.dot_label.configure.assert_called_with(fg=BG_COLOR)

    # 单市场模式也能提示当前页的新告警。
    widget.intl_enabled = False
    widget.page = "ccb"
    database._set_values({"widget_ccb_last_alert_at": "local-3"})
    widget._update_alert_dot()
    assert widget._alert_pending

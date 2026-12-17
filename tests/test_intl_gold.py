from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from app.database import StateDatabase
from app.desktop_widget import build_intl_snapshot
from app.models.schemas import AlertDecision
from app.services.intl_gold import IntlGoldClient, IntlQuote, IntlQuoteError, parse_tradingview_quote
from app.services.intl_monitor import IntlGoldMonitor, format_intl_reference
from app.services.notifier import intl_alert_title
from app.services.trading_hours import (
    DEFAULT_CCB_SCHEDULE,
    DEFAULT_INTL_SCHEDULE,
    MonitorSchedule,
    is_ccb_gold_trading_time,
)

TZ = ZoneInfo("Asia/Shanghai")


def at(day: int, hour: int, minute: int = 0) -> datetime:
    # 2026-08-17 是周一
    return datetime(2026, 8, day, hour, minute, tzinfo=TZ)


# ---- 监控时段配置 ----


def test_schedule_parses_ranges_lists_and_24_00() -> None:
    schedule = MonitorSchedule.parse("MON,WED 09:00-12:00; TUE-THU 20:00-24:00")
    assert schedule.contains(at(17, 9), TZ)  # 周一
    assert not schedule.contains(at(17, 12), TZ)  # 结束时间不含
    assert schedule.contains(at(19, 11, 59), TZ)  # 周三
    assert not schedule.contains(at(18, 9), TZ)  # 周二上午不在
    assert schedule.contains(at(18, 23, 59), TZ)  # 周二晚
    assert not schedule.contains(at(21, 21), TZ)  # 周五不在


@pytest.mark.parametrize(
    "text, message",
    [
        ("MON 09:00", "格式错误"),
        ("XYZ 09:00-10:00", "星期错误"),
        ("FRI-MON 09:00-10:00", "星期范围错误"),
        ("MON 22:00-02:00", "跨午夜"),
        ("MON 09:00-24:30", "时间错误"),
        ("MON 09:60-10:00", "时间错误"),
        (" ; ", "至少需要配置一段"),
    ],
)
def test_schedule_rejects_invalid_segments(text: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        MonitorSchedule.parse(text, "CCB_MONITOR_HOURS ")


def test_default_ccb_schedule_matches_old_rules() -> None:
    assert not is_ccb_gold_trading_time(at(17, 9, 9), TZ)
    assert is_ccb_gold_trading_time(at(17, 9, 10), TZ)
    assert is_ccb_gold_trading_time(at(22, 2, 29), TZ)  # 周六
    assert not is_ccb_gold_trading_time(at(22, 2, 30), TZ)
    custom = MonitorSchedule.parse("SUN 10:00-11:00")
    assert is_ccb_gold_trading_time(at(23, 10, 30), TZ, custom)
    assert not is_ccb_gold_trading_time(at(18, 10, 30), TZ, custom)
    assert DEFAULT_CCB_SCHEDULE.contains(at(18, 3), TZ)


def test_default_intl_schedule() -> None:
    assert not DEFAULT_INTL_SCHEDULE.contains(at(17, 5, 59), TZ)
    assert DEFAULT_INTL_SCHEDULE.contains(at(17, 6), TZ)
    assert DEFAULT_INTL_SCHEDULE.contains(at(22, 5, 59), TZ)
    assert not DEFAULT_INTL_SCHEDULE.contains(at(22, 6), TZ)
    assert not DEFAULT_INTL_SCHEDULE.contains(at(23, 12), TZ)


# ---- TradingView 报价解析与回退 ----

PAYLOAD = {
    "close": 3569.764,
    "change": -0.5213,
    "change_abs": -18.684,
    "current_session": "market",
    "update_time": 1795683749,
}


def test_parse_tradingview_quote() -> None:
    quote = parse_tradingview_quote("OANDA:XAUUSD", PAYLOAD, at(18, 10))
    assert quote.price == 3569.76
    assert quote.change_abs == -18.68
    assert quote.change_pct == -0.52
    assert quote.is_market_open
    assert quote.update_epoch == 1795683749
    with pytest.raises(IntlQuoteError):
        parse_tradingview_quote("OANDA:XAUUSD", {"close": None}, at(18, 10))


def test_web_quote_uses_page_close_and_preserves_precision():
    from app.services.intl_gold import parse_web_quote, WEB_SYMBOL
    values = dict(lp=3570.090, prev_close_price=3583.104, lp_time=1795741809, current_session='market')
    q = parse_web_quote(WEB_SYMBOL, values, at(18, 10))
    assert (q.price, q.change_abs, q.change_pct) == (3570.09, -13.014, -0.36)
    with pytest.raises(IntlQuoteError):
        parse_web_quote(WEB_SYMBOL, dict(values, prev_close_price=None), at(18, 10))


def test_web_quote_failure_uses_fallback_values(monkeypatch):
    from app.services import intl_gold
    def fail(*_args):
        raise TimeoutError()
    monkeypatch.setattr(intl_gold, 'fetch_web_quote', fail)
    client = IntlGoldClient([intl_gold.WEB_SYMBOL, 'OANDA:XAUUSD'], 5, fetcher=lambda _: PAYLOAD)
    q = client.fetch_quote()
    assert (q.symbol, q.change_abs) == ('OANDA:XAUUSD', -18.68)
    assert list(intl_gold._frames('~m~2~m~{}~m~4~m~~h~1')) == ['{}', '~h~1']


def test_client_falls_back_to_next_symbol() -> None:
    calls = []

    def fetcher(symbol: str) -> object:
        calls.append(symbol)
        if symbol == "OANDA:XAUUSD":
            raise IntlQuoteError("HTTP 404")
        return PAYLOAD

    client = IntlGoldClient(["OANDA:XAUUSD", "TVC:GOLD"], 5, fetcher=fetcher)
    assert client.fetch_quote().symbol == "TVC:GOLD"
    assert calls == ["OANDA:XAUUSD", "TVC:GOLD"]

    failing = IntlGoldClient(["A", "B"], 5, fetcher=lambda _s: {"close": 0})
    with pytest.raises(IntlQuoteError, match="获取国际金价失败"):
        failing.fetch_quote()


# ---- 国际金价监控线 ----


class SequenceClient:
    def __init__(self) -> None:
        self.quotes: list[IntlQuote] = []
        self.error: Exception | None = None

    def push(self, price: float, now: datetime, session: str = "market") -> None:
        self.quotes.append(
            IntlQuote("OANDA:XAUUSD", price, -1.0, -0.03, session, int(now.timestamp()), now)
        )

    def fetch_quote(self) -> IntlQuote:
        if self.error is not None:
            raise self.error
        return self.quotes.pop(0)

    def close(self) -> None:
        pass


class RecordingNotifier:
    def __init__(self) -> None:
        self.intl_alerts: list[tuple[IntlQuote, AlertDecision, str | None]] = []
        self.system_alerts: list[str] = []

    def send_intl_alert(self, quote, decision, ccb_line=None) -> str:
        self.intl_alerts.append((quote, decision, ccb_line))
        return f"intl-{len(self.intl_alerts)}"

    def send_system_alert(self, title: str, content: str, **_kwargs) -> str:
        self.system_alerts.append(title)
        return "system"


def make_monitor(tmp_path, ccb_line: str | None = "买 769.00 / 卖 763.00 元/克"):
    database = StateDatabase(tmp_path / "monitor.db")
    database.initialize()
    client = SequenceClient()
    notifier = RecordingNotifier()
    monitor = IntlGoldMonitor(
        client=client,
        notifier=notifier,
        database=database,
        schedule=DEFAULT_INTL_SCHEDULE,
        threshold=1,
        short_window_seconds=300,
        short_window_threshold=0.5,
        long_window_seconds=900,
        long_window_threshold=1,
        cooldown_seconds=300,
        history_retention_hours=24,
        failure_alert_threshold=3,
        failure_alert_cooldown_seconds=1800,
        display_timezone="Asia/Shanghai",
        ccb_reference=lambda _now: ccb_line,
    )
    return monitor, client, notifier, database


def test_first_run_only_records_baseline_then_alerts_on_short_window(tmp_path) -> None:
    monitor, client, notifier, database = make_monitor(tmp_path)
    start = at(18, 10)
    client.push(3570.0, start)
    assert monitor.tick(start).rule == "startup"
    assert database.get_float("intl_last_notified_price") == 3570.0
    assert notifier.intl_alerts == []

    later = start + timedelta(minutes=5)
    client.push(3552.0, later)
    decision = monitor.tick(later)
    assert decision.should_notify and decision.rule == "short_window"
    assert "美元/盎司" in decision.reason
    quote, _decision, ccb_line = notifier.intl_alerts[0]
    assert quote.price == 3552.0
    assert ccb_line == "买 769.00 / 卖 763.00 元/克"
    assert database.get_float("intl_last_notified_price") == 3552.0
    assert database.get_int("intl_last_notified_direction") == -1
    # 建行的基准不受影响
    assert database.get_float("last_notified_buy_price") is None


def test_closed_session_and_out_of_hours_skip_alerts(tmp_path) -> None:
    monitor, client, notifier, database = make_monitor(tmp_path)
    now = at(18, 6, 30)
    client.push(3500.0, now, session="out_of_session")
    assert monitor.tick(now).rule == "market_closed"
    assert database.get_intl_latest()["price"] == 3500.0  # 仍保存供小窗口显示
    assert database.get_intl_window_price(0, now) is None  # 但不写历史
    assert database.get_float("intl_last_notified_price") is None

    sunday = at(23, 12)
    assert monitor.tick(sunday).rule == "non_trading"
    assert notifier.intl_alerts == []


def test_intl_failures_are_counted_separately_and_alert_after_threshold(tmp_path) -> None:
    monitor, client, notifier, database = make_monitor(tmp_path)
    client.error = IntlQuoteError("HTTP 500")
    for _ in range(3):
        monitor.run_once(at(18, 10))
    assert database.get_int("intl_consecutive_failure_count") == 3
    assert database.get_int("consecutive_failure_count") == 0  # 建行计数不变
    assert notifier.system_alerts == ["国际金价数据源异常"]
    monitor.run_once(at(18, 10))
    assert notifier.system_alerts == ["国际金价数据源异常"]  # 冷却期内不重复


def test_intl_alert_title_and_reference_line() -> None:
    window = AlertDecision(should_notify=True, reason="", price_change=-10.2, baseline_price=1000, window_seconds=900)
    assert intl_alert_title(window) == "国际金 · 15 分钟下跌 1.02%（10.20）"
    cumulative = AlertDecision(should_notify=True, reason="", price_change=12, baseline_price=1000)
    assert intl_alert_title(cumulative) == "国际金 · 较上次提醒上涨 1.20%（12.00）"
    assert format_intl_reference({"price": 3570.756, "change_pct": -0.52}) == "国际 3570.76 -0.52%"
    assert format_intl_reference({"price": 3570.0, "change_pct": None}) == "国际 3570.00"
    assert format_intl_reference(None) is None


def test_build_intl_snapshot(tmp_path) -> None:
    monitor, client, _notifier, database = make_monitor(tmp_path)
    start = at(18, 10)
    client.push(3570.0, start)
    monitor.tick(start)
    later = start + timedelta(minutes=5)
    client.push(3566.0, later)
    monitor.tick(later)

    snapshot = build_intl_snapshot(database, later, TZ, 300, 900, 180, DEFAULT_INTL_SCHEDULE)
    assert snapshot.buy_price == 3566.0
    assert snapshot.short_change == -4.0
    assert snapshot.long_change is None
    assert snapshot.day_change == -1.0 and snapshot.day_change_pct == -0.03
    assert snapshot.status == "运行中"
    assert snapshot.source_timestamp == "10:05:00"

    sunday = build_intl_snapshot(database, at(23, 12), TZ, 300, 900, 180, DEFAULT_INTL_SCHEDULE)
    assert sunday.status == "非交易时段"


def test_disabled_feishu_preserves_international_history_and_baseline(tmp_path):
    monitor, client, notifier, database = make_monitor(tmp_path)
    notifier.enabled = False
    now = at(18, 10)
    database.set_intl_baseline(3500)
    client.push(3600, now)
    assert monitor.tick(now).rule == "disabled"
    monitor.handle_failure(RuntimeError("offline"), 3)
    assert database.get_intl_latest()["price"] == 3600
    assert database.get_intl_window_price(300, now + timedelta(minutes=5)) == 3600
    assert database.get_float("intl_last_notified_price") == 3500
    assert database.get_datetime("intl_last_notified_at") is None
    assert database.get_datetime("intl_last_source_failure_alert_at") is None
    assert notifier.intl_alerts == []
    assert notifier.system_alerts == []

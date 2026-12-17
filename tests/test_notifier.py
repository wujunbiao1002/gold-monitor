from datetime import datetime, timezone

import pytest

from app.models.schemas import AlertDecision, GoldQuote
from app.services.notifier import FeishuNotifier


def notifier():
    return FeishuNotifier("", "", "", "open_id", 1, "Asia/Shanghai")


def quote(prev=961.21):
    return GoldQuote(buy_price=964.29, sell_price=958.29, prev_close=prev,
                     source_timestamp="2026-08-13 08:22:58",
                     fetched_at=datetime(2026, 8, 13, 0, 24, 6, tzinfo=timezone.utc))


@pytest.mark.parametrize("change,window,expected,color", [
    (3.2, 300, "5分钟上涨 0.33", "red"),
    (-5.1, 900, "15分钟下跌 0.53", "green"),
    (2.1, None, "较上次提醒上涨 0.22", "red"),
])
def test_compact_card_title_and_daily_change(change, window, expected, color):
    card = notifier()._build_card(quote(), AlertDecision(
        should_notify=True, reason="达到阈值", price_change=change,
        baseline_price=964.29-change, window_seconds=window))
    assert card["header"]["template"] == color
    assert card["header"]["title"]["content"] == f"建行金 · {expected}%（{abs(change):.2f}）"
    body = card["elements"][0]["text"]["content"]
    assert "买" in body and "964.29" in body and "958.29" in body
    assert "+0.32%（+3.08）" in body
    assert "昨收价格**　961.21" in body
    assert "color='red'>+0.32%" in body
    assert "买卖价差" not in body and "触发规则" not in body and "开/高/低" not in body
    assert card["elements"][1]["elements"][0]["content"] == "报　08-13 08:22:58 | 检　08-13 08:24:06"


def test_compact_card_daily_decline_and_missing_baseline():
    decision = AlertDecision(should_notify=True, reason="", baseline_price=965, price_change=-0.71)
    card = notifier()._build_card(quote(967.37), decision)
    assert "color='green'>-0.32%（-3.08）" in card["elements"][0]["text"]["content"]
    card = notifier()._build_card(quote(None), AlertDecision(should_notify=True, reason=""))
    assert card["header"]["title"]["content"] == "建行金 · 基准报价"
    assert "暂无当日报价基准" in card["elements"][0]["text"]["content"]


def test_reference_and_cross_date_timestamp(monkeypatch):
    sender = notifier()
    sent = []
    monkeypatch.setattr(sender, "_send_card", lambda card, event: sent.append(card) or event)
    q = quote().model_copy(update={"source_timestamp": "2026-08-12 23:59:00"})
    sender.send_gold_alert(q, AlertDecision(should_notify=True, reason=""), extra_line="国际 3570.51 -0.35%")
    card = sent[0]
    assert "国际参考" in card["elements"][1]["text"]["content"]
    assert "08-12 23:59:00" in card["elements"][-1]["elements"][0]["content"]


def test_international_card_requested_format():
    from app.services.intl_gold import IntlQuote
    now = datetime(2026, 11, 27, 2, 50, 33, tzinfo=timezone.utc)
    q = IntlQuote("FX_IDC:XAUUSD", 3622.73, 39.63, 1.11, "market", int(now.timestamp())-2, now)
    d = AlertDecision(should_notify=True, reason="threshold", price_change=14.12, baseline_price=3608.61, window_seconds=300)
    card = notifier()._build_intl_card(q, d, "买 779.82 | 卖 773.82")
    assert card["header"]["title"]["content"] == "国际金 · 5 分钟上涨 0.39%（14.12）"
    body = card["elements"][0]["text"]["content"]
    assert "+1.11% (+39.63)" in body
    assert "**昨收价格**　3583.10" in body
    assert "**国际金价**　" in body
    assert "**今日涨跌**　" in body
    assert "**建行当前**　" in body
    assert "买 779.82 | 卖 773.82" in body
    assert "触发规则" not in body
    assert card["elements"][-1]["elements"][0]["content"] == "数据源　FX_IDC:XAUUSD\n报　11-27 10:50:31 | 检　11-27 10:50:33"


def test_disabled_notifier_skips_all_messages_without_credentials(monkeypatch):
    from app.services import notifier as module
    from app.services.intl_gold import IntlQuote

    def unexpected_client():
        raise AssertionError("Disabled notifications must not create a Feishu client")

    monkeypatch.setattr(module.lark.Client, "builder", unexpected_client)
    sender = FeishuNotifier("", "", "", "open_id", 1, "Asia/Shanghai", enabled=False)
    decision = AlertDecision(should_notify=True, reason="", baseline_price=960, price_change=4.29)
    assert sender.client is None
    assert sender.send_gold_alert(quote(), decision) is None
    now = datetime.now(timezone.utc)
    intl = IntlQuote("FX_IDC:XAUUSD", 3600, 10, 0.28, "market", int(now.timestamp()), now)
    assert sender.send_intl_alert(intl, decision) is None
    assert sender.send_system_alert("异常", "测试") is None

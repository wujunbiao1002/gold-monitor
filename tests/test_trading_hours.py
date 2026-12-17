from datetime import datetime
from zoneinfo import ZoneInfo

from app.services.trading_hours import is_ccb_gold_trading_time


SHANGHAI = ZoneInfo("Asia/Shanghai")


def trading_time(day: int, hour: int, minute: int) -> datetime:
    return datetime(2026, 8, day, hour, minute, tzinfo=SHANGHAI)


def test_monday_opens_at_0910() -> None:
    assert is_ccb_gold_trading_time(trading_time(17, 9, 9), SHANGHAI) is False
    assert is_ccb_gold_trading_time(trading_time(17, 9, 10), SHANGHAI) is True


def test_weekday_and_weekend_trading_boundaries() -> None:
    assert is_ccb_gold_trading_time(trading_time(21, 23, 59), SHANGHAI) is True
    assert is_ccb_gold_trading_time(trading_time(22, 2, 29), SHANGHAI) is True
    assert is_ccb_gold_trading_time(trading_time(22, 2, 30), SHANGHAI) is False
    assert is_ccb_gold_trading_time(trading_time(23, 12, 0), SHANGHAI) is False

"""今日涨跌基准（昨收价）采集。

主报价源 NGJS01 只返回买卖价，没有昨收价；公开分时接口（public_trend）带昨收、
开盘、最高、最低。这里按较低频率单独请求公开接口，把基准写入状态库供桌面小窗口
计算今日涨跌。失败只记录日志，不影响价格监控和飞书提醒。
"""

import logging
import time
from datetime import datetime
from zoneinfo import ZoneInfo

from app.database import StateDatabase
from app.services.quote_sources import QuoteSource
from app.services.trading_hours import MonitorSchedule, is_ccb_gold_trading_time

logger = logging.getLogger(__name__)


class DailyReferenceUpdater:
    def __init__(
        self,
        source: QuoteSource,
        database: StateDatabase,
        interval_seconds: int,
        timezone: ZoneInfo,
        clock=time.monotonic,
        schedule: MonitorSchedule | None = None,
    ) -> None:
        self.source = source
        self.schedule = schedule
        self.database = database
        self.interval_seconds = interval_seconds
        self.timezone = timezone
        self.clock = clock
        self._last_attempt: float | None = None

    def maybe_update(self, now: datetime | None = None) -> bool:
        """到达间隔且处于交易时段时更新一次基准；返回是否成功写入。"""
        now = now or datetime.now(self.timezone)
        if not is_ccb_gold_trading_time(now, self.timezone, self.schedule):
            return False
        current = self.clock()
        if self._last_attempt is not None and current - self._last_attempt < self.interval_seconds:
            return False
        self._last_attempt = current
        try:
            quote = self.source.fetch_quote()
            if quote.prev_close is None:
                logger.warning("今日涨跌基准源 %s 未返回昨收价", self.source.name)
                return False
            self.database.set_daily_reference(quote)
        except Exception as error:
            logger.warning("今日涨跌基准更新失败（不影响监控）: %s", error)
            return False
        logger.debug("今日涨跌基准已更新: 昨收 %.2f", quote.prev_close)
        return True

    def close(self) -> None:
        self.source.close()

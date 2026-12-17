"""监控时段：按星期分段配置，北京时间（由调用方传入的时区决定）。

配置格式：用 ";" 分隔多段，每段为 "星期 开始-结束"，例如
    MON 09:10-24:00;TUE-FRI 00:00-24:00;SAT 00:00-02:30
- 星期用 MON..SUN，可写单天、范围（TUE-FRI）或列表（MON,WED）；
- 结束时间可写 24:00；一段不能跨过午夜，跨夜请拆成两段。
"""

import re
from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache
from zoneinfo import ZoneInfo

DAY_NAMES = ("MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN")

# 建行积存金常规交易时段：周一 09:10 开市，周六 02:30 收市。
DEFAULT_CCB_MONITOR_HOURS = "MON 09:10-24:00;TUE-FRI 00:00-24:00;SAT 00:00-02:30"
# 国际现货金：覆盖冬令时和夏令时的最宽范围，每日清晨休市由接口开盘状态跳过。
DEFAULT_INTL_MONITOR_HOURS = "MON 06:00-24:00;TUE-FRI 00:00-24:00;SAT 00:00-06:00"

_SEGMENT_PATTERN = re.compile(
    r"^(?P<days>[A-Za-z,\-]+)\s+(?P<start>\d{1,2}:\d{2})\s*-\s*(?P<end>\d{1,2}:\d{2})$"
)


@dataclass(frozen=True)
class MonitorSchedule:
    """一周内的监控时段集合；每段为 (星期, 开始分钟, 结束分钟)，结束不含。"""

    segments: tuple[tuple[int, int, int], ...]

    @classmethod
    def parse(cls, text: str, name: str = "监控时段") -> "MonitorSchedule":
        segments: list[tuple[int, int, int]] = []
        for raw in text.split(";"):
            segment = raw.strip()
            if not segment:
                continue
            match = _SEGMENT_PATTERN.match(segment)
            if not match:
                raise ValueError(f"{name}格式错误: \"{segment}\"，应为 \"MON 09:10-24:00\" 这种写法")
            days = _parse_days(match["days"], name, segment)
            start = _parse_minutes(match["start"], name, segment)
            end = _parse_minutes(match["end"], name, segment)
            if start >= end:
                raise ValueError(
                    f"{name}时间错误: \"{segment}\"，开始须早于结束；跨午夜请拆成两段"
                )
            segments.extend((day, start, end) for day in days)
        if not segments:
            raise ValueError(f"{name}至少需要配置一段")
        return cls(tuple(segments))

    def contains(self, now: datetime, timezone: ZoneInfo) -> bool:
        local_now = now.astimezone(timezone)
        weekday = local_now.weekday()  # Monday=0
        minutes = local_now.hour * 60 + local_now.minute
        return any(
            day == weekday and start <= minutes < end
            for day, start, end in self.segments
        )


def _parse_days(text: str, name: str, segment: str) -> list[int]:
    days: list[int] = []
    for part in text.upper().split(","):
        bounds = part.split("-")
        if len(bounds) > 2 or not all(bound in DAY_NAMES for bound in bounds):
            raise ValueError(f"{name}星期错误: \"{segment}\"，星期须为 MON..SUN")
        first = DAY_NAMES.index(bounds[0])
        last = DAY_NAMES.index(bounds[-1])
        if last < first:
            raise ValueError(f"{name}星期范围错误: \"{segment}\"，范围须从前往后写（如 TUE-FRI）")
        days.extend(range(first, last + 1))
    return days


def _parse_minutes(text: str, name: str, segment: str) -> int:
    hour_text, minute_text = text.split(":")
    hour, minute = int(hour_text), int(minute_text)
    if minute >= 60 or hour > 24 or (hour == 24 and minute != 0):
        raise ValueError(f"{name}时间错误: \"{segment}\"，时间须在 00:00 到 24:00 之间")
    return hour * 60 + minute


@lru_cache(maxsize=16)
def parse_schedule(text: str, name: str = "监控时段") -> MonitorSchedule:
    """解析并缓存配置；小窗口每次刷新都会调用，避免重复解析。"""
    return MonitorSchedule.parse(text, name)


DEFAULT_CCB_SCHEDULE = MonitorSchedule.parse(DEFAULT_CCB_MONITOR_HOURS)
DEFAULT_INTL_SCHEDULE = MonitorSchedule.parse(DEFAULT_INTL_MONITOR_HOURS)


def is_ccb_gold_trading_time(
    now: datetime,
    timezone: ZoneInfo,
    schedule: MonitorSchedule | None = None,
) -> bool:
    """判断是否处于建行积存金监控时段（默认为常规交易时段）。

    法定节假日的临时安排仍由建行接口实际返回决定。
    """
    return (schedule or DEFAULT_CCB_SCHEDULE).contains(now, timezone)

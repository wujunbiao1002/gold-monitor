"""国际金价监控线：与建行监控完全独立的基准、冷却、失败计数和历史。

提醒规则与建行相同（5 分钟、15 分钟滚动窗口 + 相对上次提醒的累计变动 + 同向冷却），
阈值使用百分数，0.5 表示 0.5%。只有在 INTL_MONITOR_HOURS 时段内且接口显示开盘时才判断提醒。
"""

import logging
from collections.abc import Callable
from datetime import datetime
from zoneinfo import ZoneInfo

from app.database import StateDatabase
from app.models.schemas import AlertDecision
from app.services.intl_gold import IntlGoldClient
from app.services.notifier import FeishuNotifier
from app.services.rules import decide_alert
from app.services.widget_alerts import evaluate_widget_alert
from app.services.trading_hours import MonitorSchedule

logger = logging.getLogger(__name__)

INTL_UNIT = "美元/盎司"


def format_intl_reference(latest: dict | None) -> str | None:
    """建行提醒卡片里的参考行，例如 "国际 3570.76 -0.52%"；没有报价时返回 None。"""
    if not latest:
        return None
    text = f"国际 {latest['price']:.2f}"
    if latest.get("change_pct") is not None:
        text += f" {latest['change_pct']:+.2f}%"
    if latest.get("change_abs") is not None:
        text += f"（{latest['change_abs']:+.2f}）"
    return text


class IntlGoldMonitor:
    def __init__(
        self,
        client: IntlGoldClient,
        notifier: FeishuNotifier,
        database: StateDatabase,
        schedule: MonitorSchedule,
        threshold: float,
        short_window_seconds: int,
        short_window_threshold: float,
        long_window_seconds: int,
        long_window_threshold: float,
        cooldown_seconds: int,
        history_retention_hours: int,
        failure_alert_threshold: int,
        failure_alert_cooldown_seconds: int,
        display_timezone: str,
        ccb_reference: Callable[[datetime], str | None] | None = None,
    ) -> None:
        self.client = client
        self.notifier = notifier
        self.database = database
        self.schedule = schedule
        self.threshold = threshold
        self.short_window_seconds = short_window_seconds
        self.short_window_threshold = short_window_threshold
        self.long_window_seconds = long_window_seconds
        self.long_window_threshold = long_window_threshold
        self.cooldown_seconds = cooldown_seconds
        self.history_retention_hours = history_retention_hours
        self.failure_alert_threshold = failure_alert_threshold
        self.failure_alert_cooldown_seconds = failure_alert_cooldown_seconds
        self.display_timezone = ZoneInfo(display_timezone)
        # 国际提醒卡片里的建行当前买卖价；仅建行交易时段返回内容。
        self.ccb_reference = ccb_reference

    def close(self) -> None:
        self.client.close()

    def tick(self, now: datetime | None = None) -> AlertDecision:
        """执行一轮国际金价监控；异常上抛给调用方计数并决定是否发异常提醒。"""
        now = (now or datetime.now().astimezone()).astimezone(self.display_timezone)
        if not self.schedule.contains(now, self.display_timezone):
            self.database.reset_intl_failure_count()
            return AlertDecision(
                should_notify=False,
                reason="不在国际金价监控时段",
                rule="non_trading",
            )

        quote = self.client.fetch_quote()
        # 休市时也保存最新价供小窗口显示，但不写历史、不判断提醒。
        self.database.set_intl_last_seen(
            quote, self.history_retention_hours, record_history=quote.is_market_open
        )
        if not quote.is_market_open:
            return AlertDecision(
                should_notify=False,
                reason=f"国际金价接口显示未开盘（{quote.session}）",
                rule="market_closed",
            )

        evaluate_widget_alert(
            self.database, "intl", quote.price, now,
            threshold=self.threshold,
            short_window_price=self.database.get_intl_window_price(self.short_window_seconds, now),
            short_window_seconds=self.short_window_seconds,
            short_window_threshold=self.short_window_threshold,
            long_window_price=self.database.get_intl_window_price(self.long_window_seconds, now),
            long_window_seconds=self.long_window_seconds,
            long_window_threshold=self.long_window_threshold,
            cooldown_seconds=self.cooldown_seconds,
        )
        if not getattr(self.notifier, "enabled", True):
            return AlertDecision(should_notify=False, reason="飞书通知已关闭", rule="disabled")
        last_notified_price = self.database.get_float("intl_last_notified_price")
        if last_notified_price is None:
            self.database.set_intl_baseline(quote.price)
            logger.info("国际金价首次运行，记录基准 %.2f %s", quote.price, INTL_UNIT)
            return AlertDecision(
                should_notify=False,
                reason="国际金价首次运行，仅记录基准",
                rule="startup",
            )

        decision = decide_alert(
            current_price=quote.price,
            last_notified_price=last_notified_price,
            threshold=self.threshold,
            send_on_startup=False,
            short_window_price=self.database.get_intl_window_price(self.short_window_seconds, now),
            short_window_seconds=self.short_window_seconds,
            short_window_threshold=self.short_window_threshold,
            long_window_price=self.database.get_intl_window_price(self.long_window_seconds, now),
            long_window_seconds=self.long_window_seconds,
            long_window_threshold=self.long_window_threshold,
            last_notified_direction=self.database.get_int("intl_last_notified_direction"),
            last_notified_at=self.database.get_datetime("intl_last_notified_at"),
            cooldown_seconds=self.cooldown_seconds,
            now=now,
            unit=INTL_UNIT,
        )
        if not decision.should_notify:
            logger.info("国际金价 %s：%.3f %s，%s", quote.symbol, quote.price, INTL_UNIT, decision.reason)
            return decision

        ccb_line = None
        if self.ccb_reference is not None:
            try:
                ccb_line = self.ccb_reference(now)
            except Exception as error:
                logger.warning("读取建行参考价失败: %s", error)
        event_id = self.notifier.send_intl_alert(quote, decision, ccb_line=ccb_line)
        self.database.record_intl_notification(event_id, quote, decision.price_change)
        logger.info("国际金价飞书提醒已发送: %s", decision.reason)
        return decision

    def run_once(self, now: datetime | None = None) -> None:
        """主循环调用：自行捕获异常，保证国际线失败不影响建行监控。"""
        try:
            self.tick(now)
        except Exception as error:
            failure_count = self.database.increment_intl_failure_count()
            logger.warning("国际金价本轮监控失败（连续失败 %s 次）: %s", failure_count, error)
            try:
                self.handle_failure(error, failure_count)
            except Exception as alert_error:
                logger.exception("国际金价数据源异常提醒发送失败: %s", alert_error)

    def handle_failure(self, error: Exception, failure_count: int) -> None:
        if not getattr(self.notifier, "enabled", True):
            return
        if failure_count < self.failure_alert_threshold:
            return
        now = datetime.now().astimezone()
        key = "intl_last_source_failure_alert_at"
        if not self.database.is_system_alert_due(key, now, self.failure_alert_cooldown_seconds):
            return
        self.notifier.send_system_alert(
            "国际金价数据源异常",
            (
                f"连续采集失败：{failure_count} 次\n"
                f"错误摘要：{str(error)[:300]}\n"
                "建行积存金监控不受影响；下一次检测将继续尝试恢复。"
            ),
        )
        self.database.mark_system_alert_sent(key, now)

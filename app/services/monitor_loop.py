import logging
from collections.abc import Callable
from datetime import datetime
from zoneinfo import ZoneInfo

from app.database import StateDatabase
from app.models.schemas import AlertDecision, GoldQuote
from app.services.ccb_client import CcbGoldClient
from app.services.notifier import FeishuNotifier
from app.services.rules import decide_alert
from app.services.widget_alerts import evaluate_widget_alert
from app.services.trading_hours import MonitorSchedule, is_ccb_gold_trading_time

logger = logging.getLogger(__name__)


class GoldMonitor:
    def __init__(
        self,
        client: CcbGoldClient,
        notifier: FeishuNotifier,
        database: StateDatabase,
        threshold: float,
        send_on_startup: bool,
        short_window_seconds: int,
        short_window_threshold: float,
        long_window_seconds: int,
        long_window_threshold: float,
        cooldown_seconds: int,
        history_retention_hours: int,
        source_failure_alert_threshold: int,
        source_failure_alert_cooldown_seconds: int,
        quote_stale_seconds: int,
        quote_stale_alert_cooldown_seconds: int,
        display_timezone: str,
        schedule: MonitorSchedule | None = None,
        intl_reference: Callable[[], str | None] | None = None,
    ) -> None:
        self.client = client
        self.schedule = schedule
        # 建行提醒卡片附带的国际金价参考行（如 "国际 3570.76 -0.52%"），取不到时返回 None。
        self.intl_reference = intl_reference
        self.notifier = notifier
        self.database = database
        self.threshold = threshold
        self.send_on_startup = send_on_startup
        self.short_window_seconds = short_window_seconds
        self.short_window_threshold = short_window_threshold
        self.long_window_seconds = long_window_seconds
        self.long_window_threshold = long_window_threshold
        self.cooldown_seconds = cooldown_seconds
        self.history_retention_hours = history_retention_hours
        self.source_failure_alert_threshold = source_failure_alert_threshold
        self.source_failure_alert_cooldown_seconds = source_failure_alert_cooldown_seconds
        self.quote_stale_seconds = quote_stale_seconds
        self.quote_stale_alert_cooldown_seconds = quote_stale_alert_cooldown_seconds
        self.display_timezone = ZoneInfo(display_timezone)

    def close(self) -> None:
        close_client = getattr(self.client, "close", None)
        if callable(close_client):
            close_client()

    def tick(self, now: datetime | None = None) -> AlertDecision:
        """执行一轮监控；异常上抛给入口统一记录并计数。"""
        now = (now or datetime.now().astimezone()).astimezone(self.display_timezone)
        if not is_ccb_gold_trading_time(now, self.display_timezone, self.schedule):
            self.database.reset_failure_count()
            return AlertDecision(
                should_notify=False,
                reason="当前为非交易时段，暂停建行积存金报价检测",
                rule="non_trading",
            )

        quote = self.client.fetch_quote()
        self.database.set_last_seen(quote, self.history_retention_hours)
        stale_seconds = self._quote_stale_seconds(quote, now)
        if stale_seconds is not None and stale_seconds >= self.quote_stale_seconds:
            self._alert_if_quote_stale(quote, stale_seconds, now)
            return AlertDecision(
                should_notify=False,
                reason=f"建行报价已延迟 {int(stale_seconds)} 秒，跳过价格预警",
                rule="quote_stale",
            )
        evaluate_widget_alert(
            self.database, "ccb", quote.buy_price, now,
            threshold=self.threshold,
            short_window_price=self.database.get_window_price(self.short_window_seconds, now),
            short_window_seconds=self.short_window_seconds,
            short_window_threshold=self.short_window_threshold,
            long_window_price=self.database.get_window_price(self.long_window_seconds, now),
            long_window_seconds=self.long_window_seconds,
            long_window_threshold=self.long_window_threshold,
            cooldown_seconds=self.cooldown_seconds,
        )
        if not getattr(self.notifier, "enabled", True):
            return AlertDecision(should_notify=False, reason="飞书通知已关闭", rule="disabled")
        decision = decide_alert(
            current_price=quote.buy_price,
            last_notified_price=self.database.get_float("last_notified_buy_price"),
            threshold=self.threshold,
            send_on_startup=self.send_on_startup,
            short_window_price=self.database.get_window_price(
                self.short_window_seconds,
                now,
            ),
            short_window_seconds=self.short_window_seconds,
            short_window_threshold=self.short_window_threshold,
            long_window_price=self.database.get_window_price(
                self.long_window_seconds,
                now,
            ),
            long_window_seconds=self.long_window_seconds,
            long_window_threshold=self.long_window_threshold,
            last_notified_direction=self.database.get_int("last_notified_direction"),
            last_notified_at=self.database.get_datetime("last_notified_at"),
            cooldown_seconds=self.cooldown_seconds,
            now=now,
        )
        if not decision.should_notify:
            if decision.rule == "startup":
                self.database.initialize_ccb_baseline(quote.buy_price)
            if decision.rule == "non_trading":
                logger.debug(decision.reason)
            else:
                logger.info(decision.reason)
            return decision

        extra_line = None
        if self.intl_reference is not None:
            try:
                extra_line = self.intl_reference()
            except Exception as error:  # 参考行只是附加信息，失败不影响建行提醒
                logger.warning("读取国际金价参考失败: %s", error)
        card_quote = quote
        if quote.prev_close is None:
            try:
                stamp = self.database.get_text("daily_reference_timestamp")
                if stamp and datetime.fromisoformat(stamp).date() == datetime.fromisoformat(quote.source_timestamp).date():
                    prev = self.database.get_float("daily_prev_close")
                    if prev and prev > 0:
                        card_quote = quote.model_copy(update={"prev_close": prev})
            except Exception as error:
                logger.warning("读取建行昨收失败，不影响价格提醒: %s", error)
        event_id = self.notifier.send_gold_alert(card_quote, decision, extra_line=extra_line)
        self.database.record_notification(event_id, quote, decision.price_change)
        logger.info("飞书提醒已发送: %s", decision.reason)
        return decision

    def handle_failure(self, error: Exception, failure_count: int) -> None:
        if not getattr(self.notifier, "enabled", True):
            return
        if failure_count < self.source_failure_alert_threshold:
            return
        now = datetime.now().astimezone()
        key = "last_source_failure_alert_at"
        if not self.database.is_system_alert_due(
            key,
            now,
            self.source_failure_alert_cooldown_seconds,
        ):
            return
        self.notifier.send_system_alert(
            "建设银行积存金数据源异常",
            (
                f"连续采集失败：{failure_count} 次\n"
                f"错误摘要：{str(error)[:300]}\n"
                "本轮已完成接口重试；下一次检测将继续尝试恢复。"
            ),
        )
        self.database.mark_system_alert_sent(key, now)

    def _alert_if_quote_stale(
        self,
        quote: GoldQuote,
        stale_seconds: float,
        now: datetime,
    ) -> None:
        if not getattr(self.notifier, "enabled", True):
            return
        key = "last_quote_stale_alert_at"
        if not self.database.is_system_alert_due(
            key,
            now,
            self.quote_stale_alert_cooldown_seconds,
        ):
            return
        self.notifier.send_system_alert(
            "建设银行积存金报价延迟",
            (
                f"最近报价时间：{quote.source_timestamp}\n"
                f"报价延迟：约 {int(stale_seconds // 60)} 分钟\n"
                "暂不依据该旧报价发送价格预警。"
            ),
        )
        self.database.mark_system_alert_sent(key, now)

    def _quote_stale_seconds(self, quote: GoldQuote, now: datetime) -> float | None:
        for timestamp_format in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S"):
            try:
                source_time = datetime.strptime(
                    quote.source_timestamp,
                    timestamp_format,
                ).replace(tzinfo=self.display_timezone)
                return max(
                    0,
                    (now.astimezone(self.display_timezone) - source_time).total_seconds(),
                )
            except ValueError:
                continue
        logger.warning("无法解析建行报价时间: %s", quote.source_timestamp)
        return None

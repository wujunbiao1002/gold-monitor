import json
import logging
import time
import uuid
from datetime import datetime
from zoneinfo import ZoneInfo

import lark_oapi as lark
from lark_oapi.api.im.v1 import (
    CreateMessageRequest,
    CreateMessageRequestBody,
    CreateMessageResponse,
)

from app.models.schemas import AlertDecision, GoldQuote
from app.services.intl_gold import IntlQuote

logger = logging.getLogger(__name__)


class FeishuNotificationError(RuntimeError):
    pass


def intl_alert_title(decision: AlertDecision) -> str:
    """标题展示触发规则对应的涨跌百分比和金额。"""
    direction = "上涨" if decision.price_change > 0 else "下跌"
    amount = f"{abs(decision.price_change_pct):.2f}%（{abs(decision.price_change):.2f}）"
    if decision.window_seconds is not None:
        return f"国际金 · {decision.window_seconds // 60} 分钟{direction} {amount}"
    return f"国际金 · 较上次提醒{direction} {amount}"


class FeishuNotifier:
    def __init__(
        self,
        app_id: str,
        app_secret: str,
        receive_id: str,
        receive_id_type: str,
        retry_count: int,
        display_timezone: str,
        enabled: bool = True,
    ) -> None:
        self.enabled = enabled
        self.app_id = app_id
        self.app_secret = app_secret
        self.receive_id = receive_id
        self.receive_id_type = receive_id_type
        self.retry_count = retry_count
        self.display_timezone = ZoneInfo(display_timezone)
        self.client = (
            lark.Client.builder()
            .app_id(app_id)
            .app_secret(app_secret)
            .log_level(lark.LogLevel.INFO)
            .build()
            if enabled else None
        )

    def send_gold_alert(
        self,
        quote: GoldQuote,
        decision: AlertDecision,
        extra_line: str | None = None,
    ) -> str | None:
        event_id = self._event_id(quote, decision)
        card = self._build_card(quote, decision)
        if extra_line:
            # 附带国际金价参考行，放在正文之后、时间备注之前。
            card["elements"].insert(
                -1,
                {"tag": "div", "text": {"tag": "lark_md", "content": f"**国际参考**　{extra_line.removeprefix('国际 ')}"}},
            )
        return self._send_card(card, event_id)

    def send_intl_alert(
        self,
        quote: "IntlQuote",
        decision: AlertDecision,
        ccb_line: str | None = None,
    ) -> str | None:
        """国际金价提醒，单独一张卡片；建行交易时段内附带建行当前买卖价。"""
        identity = (
            f"intl-gold:{quote.symbol}:{quote.update_epoch}:{quote.price:.2f}:"
            f"{decision.baseline_price}:{decision.price_change:.2f}"
        )
        event_id = str(uuid.uuid5(uuid.NAMESPACE_URL, identity))
        return self._send_card(self._build_intl_card(quote, decision, ccb_line), event_id)

    def _build_intl_card(self, quote: "IntlQuote", decision: AlertDecision, ccb_line: str | None) -> dict:
        direction = decision.direction
        color = "red" if direction > 0 else "green" if direction < 0 else "blue"
        title = intl_alert_title(decision)
        price_text = f"<font color='{color}'>{quote.price:.2f}</font>"
        day_text = "来源未提供"
        if quote.change_abs is not None:
            day_color = "red" if quote.change_abs > 0 else "green" if quote.change_abs < 0 else "blue"
            pct = f"{quote.change_pct:+.2f}% " if quote.change_pct is not None else ""
            day_text = f"<font color='{day_color}'>{pct}({quote.change_abs:+.2f})</font>"
        lines = [
            f"**国际金价**　{price_text}",
            f"**今日涨跌**　{day_text}",
        ]
        previous_close = f"{quote.price - quote.change_abs:.2f}" if quote.change_abs is not None else "来源未提供"
        lines.append(f"**昨收价格**　{previous_close}")
        if ccb_line:
            lines.append(f"\n**建行当前**　{ccb_line}")
        display_time = quote.fetched_at.astimezone(self.display_timezone)
        quote_time = (
            datetime.fromtimestamp(quote.update_epoch, self.display_timezone).strftime("%m-%d %H:%M:%S")
            if quote.update_epoch
            else "未知"
        )
        return {
            "config": {"wide_screen_mode": True},
            "header": {"template": color, "title": {"tag": "plain_text", "content": title}},
            "elements": [
                {"tag": "div", "text": {"tag": "lark_md", "content": "\n".join(lines)}},
                {
                    "tag": "note",
                    "elements": [
                        {
                            "tag": "plain_text",
                            "content": (
                                f"数据源　{quote.symbol}\n"
                                f"报　{quote_time} | 检　{display_time:%m-%d %H:%M:%S}"
                            ),
                        }
                    ],
                },
            ],
        }

    def send_system_alert(self, title: str, content: str, template: str = "orange") -> str | None:
        event_id = str(uuid.uuid4())
        display_time = datetime.now().astimezone(self.display_timezone)
        card = {
            "config": {"wide_screen_mode": True},
            "header": {
                "template": template,
                "title": {"tag": "plain_text", "content": title},
            },
            "elements": [
                {
                    "tag": "div",
                    "text": {"tag": "lark_md", "content": content},
                },
                {
                    "tag": "note",
                    "elements": [
                        {
                            "tag": "plain_text",
                            "content": (
                                "系统检测："
                                f"{display_time.strftime('%Y-%m-%d %H:%M:%S')}"
                            ),
                        }
                    ],
                },
            ],
        }
        return self._send_card(card, event_id)

    def _send_card(self, card: dict, event_id: str) -> str | None:
        if not self.enabled:
            logger.debug("飞书通知已关闭，跳过发送")
            return None
        self._validate_configuration()
        content = json.dumps(card, ensure_ascii=False)
        request = (
            CreateMessageRequest.builder()
            .receive_id_type(self.receive_id_type)
            .request_body(
                CreateMessageRequestBody.builder()
                .receive_id(self.receive_id)
                .msg_type("interactive")
                .content(content)
                .uuid(event_id)
                .build()
            )
            .build()
        )

        last_error: Exception | None = None
        for attempt in range(1, self.retry_count + 1):
            try:
                response: CreateMessageResponse = self.client.im.v1.message.create(request)
                if response.success():
                    return event_id

                error = FeishuNotificationError(
                    f"飞书消息发送失败: code={response.code}, msg={response.msg}, "
                    f"log_id={response.get_log_id()}"
                )
                if not self._is_retryable_code(response.code):
                    raise error
                last_error = error
            except (OSError, TimeoutError, FeishuNotificationError) as error:
                last_error = error
                if isinstance(error, FeishuNotificationError) and not self._is_retryable_error(error):
                    raise

            if attempt < self.retry_count:
                delay_seconds = 2 ** (attempt - 1)
                logger.warning(
                    "飞书通知失败，第 %s/%s 次重试将在 %s 秒后执行: %s",
                    attempt,
                    self.retry_count,
                    delay_seconds,
                    last_error,
                )
                time.sleep(delay_seconds)

        raise FeishuNotificationError(
            f"飞书通知失败，已重试 {self.retry_count} 次: {last_error}"
        )

    def _validate_configuration(self) -> None:
        missing = [
            name
            for name, value in (
                ("APP_ID", self.app_id),
                ("APP_SECRET", self.app_secret),
                ("RECEIVE_ID", self.receive_id),
            )
            if not value
        ]
        if missing:
            raise FeishuNotificationError(f"缺少飞书配置: {', '.join(missing)}")

    @staticmethod
    def _event_id(quote: GoldQuote, decision: AlertDecision) -> str:
        # 使用稳定 UUID，网络重试时由飞书端去重。
        identity = (
            f"ccb-gold:{quote.source_timestamp}:{quote.buy_price:.2f}:"
            f"{decision.baseline_price}:{decision.price_change:.2f}"
        )
        return str(uuid.uuid5(uuid.NAMESPACE_URL, identity))

    def _build_card(self, quote: GoldQuote, decision: AlertDecision) -> dict:
        direction = "上涨" if decision.direction > 0 else "下跌"
        color = "red" if decision.direction > 0 else "green" if decision.direction < 0 else "blue"
        if decision.baseline_price is None:
            title = "建行金 · 基准报价"
        else:
            period = f"{decision.window_seconds // 60}分钟" if decision.window_seconds else "较上次提醒"
            title = (
                f"建行金 · {period}{direction} {abs(decision.price_change_pct):.2f}%"
                f"（{abs(decision.price_change):.2f}）"
            )
        amount, pct = quote.change_amount, quote.change_pct
        if quote.prev_close is not None:
            amount = quote.buy_price - quote.prev_close
            pct = amount / quote.prev_close * 100
        daily = "暂无当日报价基准"
        if amount is not None and pct is not None:
            daily_color = "red" if amount > 0 else "green" if amount < 0 else "blue"
            daily = f"<font color='{daily_color}'>{pct:+.2f}%（{amount:+.2f}）</font>"
        lines = [
            f"**当前报价**　买 <font color='{color}'>{quote.buy_price:.2f}</font> ｜卖 <font color='{color}'>{quote.sell_price:.2f}</font>",
            f"**今日涨跌**　{daily}",
        ]
        if quote.prev_close is not None:
            lines.append(f"**昨收价格**　{quote.prev_close:.2f}")
        display_time = quote.fetched_at.astimezone(self.display_timezone)
        quote_time = quote.source_timestamp
        try:
            parsed = datetime.fromisoformat(quote.source_timestamp)
            if parsed.tzinfo is not None:
                parsed = parsed.astimezone(self.display_timezone)
            quote_time = parsed.strftime("%m-%d %H:%M:%S")
        except ValueError:
            pass
        return {
            "config": {"wide_screen_mode": True},
            "header": {"template": color, "title": {"tag": "plain_text", "content": title}},
            "elements": [
                {"tag": "div", "text": {"tag": "lark_md", "content": "\n".join(lines)}},
                {"tag": "note", "elements": [{"tag": "plain_text", "content":
                    f"报　{quote_time} | 检　{display_time:%m-%d %H:%M:%S}"}]},
            ],
        }

    @staticmethod
    def _is_retryable_code(code: int) -> bool:
        return code == 429 or code >= 500

    @staticmethod
    def _is_retryable_error(error: FeishuNotificationError) -> bool:
        return "code=429" in str(error) or "code=5" in str(error)

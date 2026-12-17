import logging
import subprocess
import time
from collections.abc import Callable

from app.models.schemas import GoldQuote
from app.services.quote_sources import (
    MarketClosedError,
    PublicTrendChartSource,
    QuoteSource,
    QuoteSourceError,
)

logger = logging.getLogger(__name__)


class CcbGoldClient:
    """按优先级尝试多个建行报价源，并在源异常时自动切换。"""

    def __init__(
        self,
        url: str | None,
        timeout_seconds: int,
        retry_count: int,
        runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
        sources: list[QuoteSource] | None = None,
    ) -> None:
        self.timeout_seconds = timeout_seconds
        self.retry_count = retry_count
        # 保留 url 参数以兼容单公开源的既有调用和测试。
        self.sources = sources or [
            PublicTrendChartSource(
                url or "",
                timeout_seconds,
                runner,
            )
        ]
        if not self.sources:
            raise ValueError("至少需要配置一个报价源")
        self.active_source_name: str | None = None

    def fetch_quote(self) -> GoldQuote:
        last_error: Exception | None = None
        for attempt in range(1, self.retry_count + 1):
            for source in self.sources:
                try:
                    quote = source.fetch_quote()
                    self._record_active_source(source.name)
                    logger.info(
                        "报价源 %s 返回: 买入 %.2f，赎回 %.2f，报价时间 %s",
                        source.name,
                        quote.buy_price,
                        quote.sell_price,
                        quote.source_timestamp,
                    )
                    return quote
                except MarketClosedError:
                    raise
                except (OSError, ValueError, KeyError, IndexError, QuoteSourceError) as error:
                    last_error = error
                    logger.warning("报价源 %s 不可用: %s", source.name, error)
            if attempt < self.retry_count:
                delay_seconds = 2 ** (attempt - 1)
                logger.warning(
                    "全部报价源请求失败，第 %s/%s 次重试将在 %s 秒后执行: %s",
                    attempt,
                    self.retry_count,
                    delay_seconds,
                    last_error,
                )
                time.sleep(delay_seconds)

        raise CcbRequestError(f"获取建行报价失败，已重试 {self.retry_count} 次: {last_error}")

    @staticmethod
    def _parse_quote(data: dict) -> GoldQuote:
        """兼容已有调用；公开行情解析逻辑在 PublicTrendChartSource 中维护。"""
        return PublicTrendChartSource.parse_quote(data)

    def _record_active_source(self, source_name: str) -> None:
        if self.active_source_name != source_name:
            previous_source = self.active_source_name or "无"
            logger.info("建行报价源已切换: %s -> %s", previous_source, source_name)
            self.active_source_name = source_name

    def close(self) -> None:
        for source in self.sources:
            source.close()


class CcbRequestError(QuoteSourceError):
    pass

import atexit
import json
import os
import subprocess
import tempfile
from abc import ABC, abstractmethod
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from app.models.schemas import GoldQuote

LEGACY_OPENSSL_CONFIG = Path(__file__).resolve().parents[1] / "openssl_legacy.cnf"
DEFAULT_USER_AGENT = "Mozilla/5.0"
NGJS01_SESSION_PAGE_URL = "https://gold3.ccb.com/chn/home/gold_new/cpjs/index.shtml"
NGJS01_URL = (
    "https://gold3.ccb.com/tran/WCCMainPlatV5?"
    "CCB_IBSVersion=V5&SERVLET_NAME=WCCMainPlatV5&TXCODE=NGJS01"
)
NGJS01_SESSION_INIT_URL = (
    "https://gold3.ccb.com/tran/WCCMainPlatV5?"
    "CCB_IBSVersion=V5&SERVLET_NAME=WCCMainPlatV5&TXCODE=100119"
)


class QuoteSourceError(RuntimeError):
    """报价源无法提供有效报价。"""


class MarketClosedError(QuoteSourceError):
    """报价源明确表示当前没有交易报价。"""


class QuoteSource(ABC):
    """单个报价源的统一接口，便于新增、排序与替换数据源。"""

    name: str

    @abstractmethod
    def fetch_quote(self) -> GoldQuote:
        """获取一条当前报价。"""

    def close(self) -> None:
        """释放数据源持有的本地资源。"""


class CurlQuoteSource(QuoteSource):
    def __init__(
        self,
        timeout_seconds: int,
        runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
    ) -> None:
        self.timeout_seconds = timeout_seconds
        self.runner = runner

    def _request_text(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        cookie_file: Path | None = None,
        save_cookies: bool = False,
    ) -> str:
        environment = os.environ.copy()
        if LEGACY_OPENSSL_CONFIG.is_file():
            # 仅让 Curl 子进程加载旧 TLS 兼容配置。
            environment["OPENSSL_CONF"] = str(LEGACY_OPENSSL_CONFIG)

        command = [
            "curl",
            "--silent",
            "--show-error",
            "--insecure",
            "--max-time",
            str(self.timeout_seconds),
            url,
            "-H",
            f"User-Agent: {DEFAULT_USER_AGENT}",
        ]
        for header_name, header_value in (headers or {}).items():
            command.extend(["-H", f"{header_name}: {header_value}"])
        if cookie_file is not None:
            command.extend(["--cookie", str(cookie_file)])
            if save_cookies:
                command.extend(["--cookie-jar", str(cookie_file)])

        result = self.runner(
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=self.timeout_seconds + 5,
            check=False,
            env=environment,
        )
        if result.returncode != 0:
            raise QuoteSourceError(result.stderr.strip() or "curl 请求失败")
        return result.stdout

    def _request_json(self, url: str, **kwargs: object) -> dict:
        try:
            payload = json.loads(self._request_text(url, **kwargs))
        except json.JSONDecodeError as error:
            raise QuoteSourceError("报价源未返回有效 JSON") from error
        if not isinstance(payload, dict):
            raise QuoteSourceError("报价源 JSON 格式不正确")
        return payload


class PublicTrendChartSource(CurlQuoteSource):
    """无需会话的分时行情公开接口，作为稳定备用源。"""

    name = "public_trend"

    def __init__(
        self,
        url: str,
        timeout_seconds: int,
        runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
    ) -> None:
        super().__init__(timeout_seconds, runner)
        self.url = url

    def fetch_quote(self) -> GoldQuote:
        return self.parse_quote(self._request_json(self.url))

    @staticmethod
    def parse_quote(data: dict) -> GoldQuote:
        if data.get("new_pri") is None:
            raise MarketClosedError("市场休市或建行接口暂无报价")

        buy_price = float(data["new_pri"])
        sell_price = float(data.get("valueS") or 0)
        if sell_price == 0:
            real_time_price = json.loads(data["realTimePrice"])
            if not real_time_price:
                raise QuoteSourceError("公开行情接口未提供赎回价")
            sell_price = float(real_time_price[-1]["valueS"])

        prev_close = float(data["lastclo_quo"])
        change_amount = round(buy_price - prev_close, 2)
        change_pct = round(change_amount / prev_close * 100, 2)
        return GoldQuote(
            buy_price=buy_price,
            sell_price=sell_price,
            high=float(data["hig_pri"]),
            low=float(data["low_pri"]),
            open=float(data["ope_quo"]),
            prev_close=prev_close,
            change_amount=change_amount,
            change_pct=change_pct,
            source_timestamp=str(data["time"]),
            fetched_at=datetime.now().astimezone(),
        )


class Ngjs01QuoteSource(CurlQuoteSource):
    """页面同源 NGJS01 报价源；使用服务自行创建的匿名会话。"""

    name = "ngjs01"

    def __init__(
        self,
        timeout_seconds: int,
        session_page_url: str = NGJS01_SESSION_PAGE_URL,
        session_init_url: str = NGJS01_SESSION_INIT_URL,
        quote_url: str = NGJS01_URL,
        runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
    ) -> None:
        super().__init__(timeout_seconds, runner)
        self.session_page_url = session_page_url
        self.session_init_url = session_init_url
        self.quote_url = quote_url
        descriptor, cookie_path = tempfile.mkstemp(prefix="ccb-ngjs01-", suffix=".cookies")
        os.close(descriptor)
        self.cookie_file = Path(cookie_path)
        self.session_ready = False
        atexit.register(self.close)

    def fetch_quote(self) -> GoldQuote:
        if not self.session_ready:
            self._create_anonymous_session()
        try:
            return self._fetch_with_session()
        except QuoteSourceError:
            # 会话可能被服务端轮换；只重建一次，避免无限重试。
            self._create_anonymous_session()
            return self._fetch_with_session()

    def _create_anonymous_session(self) -> None:
        self._request_text(
            self.session_page_url,
            cookie_file=self.cookie_file,
            save_cookies=True,
        )
        # 页面脚本会先访问 100119 创建交易会话，再请求 NGJS01。
        self._request_text(
            self.session_init_url,
            headers={
                "Accept": "application/json, text/javascript, */*; q=0.01",
                "Referer": self.session_page_url,
                "X-Requested-With": "XMLHttpRequest",
            },
            cookie_file=self.cookie_file,
            save_cookies=True,
        )
        self.session_ready = True

    def _fetch_with_session(self) -> GoldQuote:
        payload = self._request_json(
            self.quote_url,
            headers={
                "Accept": "application/json, text/javascript, */*; q=0.01",
                "Referer": self.session_page_url,
                "X-Requested-With": "XMLHttpRequest",
            },
            cookie_file=self.cookie_file,
        )
        if str(payload.get("SUCCESS")).lower() != "true":
            raise QuoteSourceError(f"NGJS01 返回失败: {payload.get('retMsg') or '未知错误'}")
        return self.parse_quote(payload)

    @staticmethod
    def parse_quote(data: dict) -> GoldQuote:
        try:
            buy_price = float(data["Cst_Buy_Prc"])
            sell_price = float(data["Cst_Sell_Prc"])
            source_timestamp = str(data.get("Mkt_Ofr_Tm") or data["Tms"])
        except (KeyError, TypeError, ValueError) as error:
            raise QuoteSourceError("NGJS01 缺少有效报价字段") from error
        return GoldQuote(
            buy_price=buy_price,
            sell_price=sell_price,
            source_timestamp=source_timestamp,
            fetched_at=datetime.now().astimezone(),
        )

    def close(self) -> None:
        self.cookie_file.unlink(missing_ok=True)

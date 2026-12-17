"""国际金价（美元/盎司）报价：TradingView 公开行情接口，按配置顺序回退。

接口无需登录：GET https://scanner.tradingview.com/symbol?symbol=OANDA:XAUUSD&fields=...
返回最新价 close、今日涨跌 change_abs / 涨跌幅 change(%)、开盘状态 current_session
（"market" 表示开盘中）和最近更新时间 update_time（Unix 秒）。
"""

import json
import logging
import math
import secrets
import time
from websockets.sync.client import connect
from websockets.exceptions import WebSocketException
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime

logger = logging.getLogger(__name__)

TRADINGVIEW_SCANNER_URL = "https://scanner.tradingview.com/symbol"
TRADINGVIEW_FIELDS = "close,change,change_abs,open,high,low,current_session,update_time"
TRADINGVIEW_HEADERS = {
    "User-Agent": "Mozilla/5.0",
    "Origin": "https://cn.tradingview.com",
    "Referer": "https://cn.tradingview.com/",
}


class IntlQuoteError(RuntimeError):
    """国际金价数据源无法提供有效报价。"""


@dataclass(frozen=True)
class IntlQuote:
    symbol: str
    price: float
    change_abs: float | None
    change_pct: float | None
    session: str | None
    update_epoch: int | None
    fetched_at: datetime

    @property
    def is_market_open(self) -> bool:
        return self.session == "market"


def parse_tradingview_quote(symbol: str, payload: object, fetched_at: datetime) -> IntlQuote:
    if not isinstance(payload, dict):
        raise IntlQuoteError(f"{symbol} 返回格式不正确")
    price = payload.get("close")
    if not isinstance(price, (int, float)) or price <= 0:
        raise IntlQuoteError(f"{symbol} 未返回有效价格: {payload}")

    def optional_float(key: str) -> float | None:
        value = payload.get(key)
        return float(value) if isinstance(value, (int, float)) else None

    update_time = payload.get("update_time")
    return IntlQuote(
        symbol=symbol,
        price=round(float(price), 2),
        change_abs=_round(optional_float("change_abs")),
        change_pct=_round(optional_float("change")),
        session=payload.get("current_session"),
        update_epoch=int(update_time) if isinstance(update_time, (int, float)) else None,
        fetched_at=fetched_at,
    )


def _round(value: float | None) -> float | None:
    return round(value, 2) if value is not None else None


WEB_SYMBOL = "FX_IDC:XAUUSD"


def _frames(raw: str):
    """TradingView can concatenate several length-prefixed messages in one frame."""
    while raw:
        prefix, sep, rest = raw.partition("~m~")
        size, sep2, rest = rest.partition("~m~")
        if prefix or not sep or not sep2 or not size.isdigit() or len(rest) < int(size):
            raise IntlQuoteError("网页行情帧格式错误")
        yield rest[:int(size)]
        raw = rest[int(size):]


def fetch_web_quote(symbol: str, timeout: int) -> IntlQuote:
    sid = 'qs_' + secrets.token_hex(6)
    deadline = time.monotonic() + timeout
    values = {}
    with connect('wss://data.tradingview.com/socket.io/websocket', origin=TRADINGVIEW_HEADERS['Origin'],
                 open_timeout=timeout, close_timeout=1) as ws:
        def send(text):
            ws.send(f'~m~{len(text)}~m~{text}')
        for method, args in [('quote_create_session', []),
                             ('quote_set_fields', ['lp', 'prev_close_price', 'lp_time', 'current_session']),
                             ('quote_add_symbols', [symbol])]:
            send(json.dumps({'m': method, 'p': [sid, *args]}))
        while time.monotonic() < deadline:
            for text in _frames(ws.recv(timeout=max(0, deadline - time.monotonic()))):
                if text.startswith('~h~'):
                    send(text)
                    continue
                event = json.loads(text)
                if event.get('m') != 'qsd':
                    continue
                session, record = event['p']
                if session != sid or record.get('n') != symbol:
                    continue
                if record.get('s') != 'ok':
                    raise IntlQuoteError(f'{symbol} 网页行情不可用')
                values.update(record.get('v', {}))
                if all(values.get(k) is not None for k in ('lp', 'prev_close_price', 'lp_time', 'current_session')):
                    return parse_web_quote(symbol, values, datetime.now().astimezone())
    raise IntlQuoteError(f'{symbol} 网页行情不完整或超时')


def parse_web_quote(symbol, values, now):
    price, prev = values.get('lp'), values.get('prev_close_price')
    if not all(type(n) in (int, float) and math.isfinite(n) and n > 0 for n in (price, prev)):
        raise IntlQuoteError(f'{symbol} 缺少有效现价或前一次收盘')
    delta = price - prev
    return IntlQuote(symbol, price, round(delta, 3), round(delta / prev * 100, 2),
                     values['current_session'], int(values['lp_time']), now)


class IntlGoldClient:
    """按顺序请求多个品种代码（如 OANDA:XAUUSD、TVC:GOLD），前一个失败时用下一个。"""

    def __init__(self, symbols: list[str], timeout_seconds: int, fetcher=None) -> None:
        if not symbols:
            raise ValueError("INTL_GOLD_SYMBOLS 至少需要配置一个品种代码")
        self.symbols = symbols
        self.timeout_seconds = timeout_seconds
        self.fetcher = fetcher or self._fetch_json
        self.active_symbol: str | None = None

    def fetch_quote(self) -> IntlQuote:
        errors: list[str] = []
        for symbol in self.symbols:
            try:
                if symbol == WEB_SYMBOL:
                    quote = fetch_web_quote(symbol, self.timeout_seconds)
                else:
                    quote = parse_tradingview_quote(
                        symbol, self.fetcher(symbol), datetime.now().astimezone()
                    )
            except (OSError, ValueError, WebSocketException, IntlQuoteError) as error:
                errors.append(f"{symbol}: {error}")
                logger.warning("国际金价源 %s 不可用: %s", symbol, error)
                continue
            if self.active_symbol != symbol:
                logger.info("国际金价源已切换: %s -> %s", self.active_symbol or "无", symbol)
                self.active_symbol = symbol
            return quote
        raise IntlQuoteError("获取国际金价失败: " + "; ".join(errors))

    def _fetch_json(self, symbol: str) -> object:
        query = urllib.parse.urlencode({"symbol": symbol, "fields": TRADINGVIEW_FIELDS})
        request = urllib.request.Request(
            f"{TRADINGVIEW_SCANNER_URL}?{query}", headers=TRADINGVIEW_HEADERS
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout_seconds) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as error:
            raise IntlQuoteError(f"HTTP {error.code}") from error
        except json.JSONDecodeError as error:
            raise IntlQuoteError("未返回有效 JSON") from error

    def close(self) -> None:
        """urllib 不持有长连接，无需释放。"""

import json
import subprocess

import pytest

from app.services.ccb_client import CcbGoldClient, MarketClosedError
from app.services.quote_sources import Ngjs01QuoteSource, QuoteSource, QuoteSourceError


def test_parse_quote_uses_realtime_sell_price_when_needed() -> None:
    client = CcbGoldClient("https://example.test", 1, 1)
    quote = client._parse_quote(
        {
            "new_pri": "888.50",
            "valueS": "0",
            "realTimePrice": json.dumps([{"valueS": "882.50"}]),
            "hig_pri": "890.00",
            "low_pri": "880.00",
            "ope_quo": "885.00",
            "lastclo_quo": "886.00",
            "price_chg": "0.28",
            "time": "2026-08-12 15:00:00",
        }
    )

    assert quote.buy_price == 888.50
    assert quote.sell_price == 882.50
    assert quote.change_amount == 2.50
    assert quote.change_pct == 0.28


def test_parse_quote_rejects_closed_market() -> None:
    with pytest.raises(MarketClosedError):
        CcbGoldClient("https://example.test", 1, 1)._parse_quote({"new_pri": None})


def test_fetch_quote_calls_curl_runner() -> None:
    payload = {
        "new_pri": "888.50",
        "valueS": "882.50",
        "hig_pri": "890.00",
        "low_pri": "880.00",
        "ope_quo": "885.00",
        "lastclo_quo": "886.00",
        "price_chg": "0.28",
        "time": "2026-08-12 15:00:00",
    }

    captured = {}

    def runner(*_args, **kwargs):
        captured.update(kwargs)
        return subprocess.CompletedProcess(args=[], returncode=0, stdout=json.dumps(payload), stderr="")

    quote = CcbGoldClient("https://example.test", 1, 1, runner=runner).fetch_quote()

    assert quote.buy_price == 888.50
    assert captured["env"]["OPENSSL_CONF"].endswith("openssl_legacy.cnf")


def test_ngjs01_source_creates_own_anonymous_session() -> None:
    payload = {
        "SUCCESS": "true",
        "Cst_Buy_Prc": "954.71",
        "Cst_Sell_Prc": "948.71",
        "Mkt_Ofr_Tm": "2026-08-17 11:41:52.258",
    }
    commands = []

    def runner(command, **_kwargs):
        commands.append(command)
        stdout = "<html>session</html>" if "cpjs/index.shtml" in command else json.dumps(payload)
        return subprocess.CompletedProcess(args=command, returncode=0, stdout=stdout, stderr="")

    source = Ngjs01QuoteSource(1, runner=runner)
    try:
        quote = source.fetch_quote()
    finally:
        source.close()

    assert quote.buy_price == 954.71
    assert quote.sell_price == 948.71
    assert quote.source_timestamp == "2026-08-17 11:41:52.258"
    assert "--cookie-jar" in commands[0]
    assert any("TXCODE=100119" in item for item in commands[1])
    assert "--cookie" in commands[2]


def test_client_uses_fallback_when_primary_source_fails() -> None:
    quote = CcbGoldClient._parse_quote(
        {
            "new_pri": "888.50",
            "valueS": "882.50",
            "hig_pri": "890.00",
            "low_pri": "880.00",
            "ope_quo": "885.00",
            "lastclo_quo": "886.00",
            "price_chg": "0.28",
            "time": "2026-08-12 15:00:00",
        }
    )

    class FailingSource(QuoteSource):
        name = "primary"

        def fetch_quote(self):
            raise QuoteSourceError("模拟主源故障")

    class WorkingSource(QuoteSource):
        name = "fallback"

        def fetch_quote(self):
            return quote

    client = CcbGoldClient(
        url=None,
        timeout_seconds=1,
        retry_count=1,
        sources=[FailingSource(), WorkingSource()],
    )

    assert client.fetch_quote() == quote
    assert client.active_source_name == "fallback"

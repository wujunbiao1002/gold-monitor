from datetime import datetime, timedelta

from app.database import StateDatabase
from app.models.schemas import GoldQuote


def make_quote() -> GoldQuote:
    return GoldQuote(
        buy_price=888.5,
        sell_price=882.5,
        high=890,
        low=880,
        open=885,
        prev_close=886,
        change_amount=2.5,
        change_pct=0.28,
        source_timestamp="2026-08-12 15:00:00",
        fetched_at=datetime.now().astimezone(),
    )


def test_notification_state_is_persisted(tmp_path) -> None:
    database = StateDatabase(tmp_path / "monitor.db")
    database.initialize()
    quote = make_quote()

    database.set_last_seen(quote, retention_hours=24)
    database.record_notification("event-1", quote, 1.5)

    assert database.get_float("last_seen_buy_price") == 888.5
    assert database.get_float("last_notified_buy_price") == 888.5
    assert database.increment_failure_count() == 1
    database.set_last_seen(quote, retention_hours=24)
    assert database.increment_failure_count() == 1


def test_window_price_uses_quote_before_window_start(tmp_path) -> None:
    database = StateDatabase(tmp_path / "monitor.db")
    database.initialize()
    now = datetime.now().astimezone()
    old_quote = make_quote().model_copy(
        update={"buy_price": 887.5, "fetched_at": now - timedelta(minutes=6)}
    )
    latest_quote = make_quote().model_copy(
        update={"buy_price": 889.5, "fetched_at": now}
    )

    database.set_last_seen(old_quote, retention_hours=24)
    database.set_last_seen(latest_quote, retention_hours=24)

    assert database.get_window_price(300, now) == 887.5

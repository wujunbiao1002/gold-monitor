import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Iterator

from app.models.schemas import GoldQuote
from app.services.intl_gold import IntlQuote


class StateDatabase:
    def __init__(self, path: Path) -> None:
        self.path = path

    def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connection() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS monitor_state (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS notification_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    event_id TEXT NOT NULL UNIQUE,
                    buy_price REAL NOT NULL,
                    sell_price REAL NOT NULL,
                    price_change REAL NOT NULL,
                    sent_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS price_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    buy_price REAL NOT NULL,
                    sell_price REAL NOT NULL,
                    source_timestamp TEXT NOT NULL,
                    observed_at_epoch INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_price_history_observed_at
                    ON price_history (observed_at_epoch);

                -- 国际金价（美元/盎司）历史，与建行历史完全分开，用于滚动窗口。
                CREATE TABLE IF NOT EXISTS intl_price_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    symbol TEXT NOT NULL,
                    price REAL NOT NULL,
                    observed_at_epoch INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_intl_price_history_observed_at
                    ON intl_price_history (observed_at_epoch);
                """
            )

    def get_float(self, key: str) -> float | None:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT value FROM monitor_state WHERE key = ?",
                (key,),
            ).fetchone()
        return float(row["value"]) if row else None

    def get_datetime(self, key: str) -> datetime | None:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT value FROM monitor_state WHERE key = ?",
                (key,),
            ).fetchone()
        return datetime.fromisoformat(row["value"]) if row else None

    def get_text(self, key: str) -> str | None:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT value FROM monitor_state WHERE key = ?",
                (key,),
            ).fetchone()
        return str(row["value"]) if row else None

    def get_latest_price(self) -> dict | None:
        """返回最近一条报价历史（买入价、赎回价、报价时间、采集时间戳）。"""
        with self._connection() as connection:
            row = connection.execute(
                """
                SELECT buy_price, sell_price, source_timestamp, observed_at_epoch
                FROM price_history
                ORDER BY observed_at_epoch DESC, id DESC
                LIMIT 1
                """
            ).fetchone()
        return dict(row) if row else None

    def set_daily_reference(self, quote: GoldQuote) -> None:
        """保存今日涨跌基准（昨收、开盘、最高、最低），仅供桌面小窗口展示。"""
        values = {"daily_reference_timestamp": quote.source_timestamp}
        for key, value in {
            "daily_prev_close": quote.prev_close,
            "daily_open": quote.open,
            "daily_high": quote.high,
            "daily_low": quote.low,
        }.items():
            if value is not None:
                values[key] = f"{value:.2f}"
        self._set_values(values)

    def get_int(self, key: str) -> int:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT value FROM monitor_state WHERE key = ?",
                (key,),
            ).fetchone()
        return int(row["value"]) if row else 0

    def is_system_alert_due(
        self,
        key: str,
        now: datetime,
        cooldown_seconds: int,
    ) -> bool:
        last_alert_at = self.get_datetime(key)
        return (
            last_alert_at is None
            or (now - last_alert_at).total_seconds() >= cooldown_seconds
        )

    def mark_system_alert_sent(self, key: str, now: datetime) -> None:
        self._set_values({key: now.isoformat()})

    def set_last_seen(self, quote: GoldQuote, retention_hours: int) -> None:
        observed_at_epoch = int(quote.fetched_at.timestamp())
        with self._connection() as connection:
            connection.execute(
                """
                INSERT INTO price_history (
                    buy_price, sell_price, source_timestamp, observed_at_epoch
                ) VALUES (?, ?, ?, ?)
                """,
                (
                    quote.buy_price,
                    quote.sell_price,
                    quote.source_timestamp,
                    observed_at_epoch,
                ),
            )
            connection.execute(
                "DELETE FROM price_history WHERE observed_at_epoch < ?",
                (observed_at_epoch - retention_hours * 3600,),
            )
            for key, value in {
                "last_seen_buy_price": f"{quote.buy_price:.2f}",
                "last_seen_at": quote.fetched_at.isoformat(),
                "last_source_timestamp": quote.source_timestamp,
                "consecutive_failure_count": "0",
            }.items():
                self._upsert(connection, key, value)

    def get_window_price(self, window_seconds: int, now: datetime) -> float | None:
        """获取最接近窗口起点且不晚于窗口起点的报价。"""
        cutoff = int(now.timestamp()) - window_seconds
        with self._connection() as connection:
            row = connection.execute(
                """
                SELECT buy_price FROM price_history
                WHERE observed_at_epoch <= ?
                ORDER BY observed_at_epoch DESC
                LIMIT 1
                """,
                (cutoff,),
            ).fetchone()
        return float(row["buy_price"]) if row else None

    def increment_failure_count(self) -> int:
        with self._connection() as connection:
            current = connection.execute(
                "SELECT value FROM monitor_state WHERE key = 'consecutive_failure_count'"
            ).fetchone()
            count = int(current["value"]) + 1 if current else 1
            self._upsert(connection, "consecutive_failure_count", str(count))
            return count

    def reset_failure_count(self) -> None:
        self._set_values({"consecutive_failure_count": "0"})

    def initialize_ccb_baseline(self, price: float) -> None:
        """保存首次静默基准，已有基准保持原值。"""
        with self._connection() as connection:
            connection.execute(
                """
                INSERT OR IGNORE INTO monitor_state (key, value, updated_at)
                VALUES ('last_notified_buy_price', ?, ?)
                """,
                (f"{price:.2f}", datetime.now().astimezone().isoformat()),
            )

    def record_notification(
        self,
        event_id: str,
        quote: GoldQuote,
        price_change: float,
    ) -> None:
        """仅在飞书已成功接收后调用，原子更新基准和事件记录。"""
        with self._connection() as connection:
            now = datetime.now().astimezone().isoformat()
            connection.execute(
                """
                INSERT INTO notification_events (
                    event_id, buy_price, sell_price, price_change, sent_at
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (event_id, quote.buy_price, quote.sell_price, price_change, now),
            )
            self._upsert(connection, "last_notified_buy_price", f"{quote.buy_price:.2f}")
            self._upsert(connection, "last_notified_at", now)
            direction = 1 if price_change > 0 else -1 if price_change < 0 else 0
            self._upsert(connection, "last_notified_direction", str(direction))

    # ---- 国际金价：状态键统一以 intl_ 开头，与建行基准、冷却、失败计数互不影响 ----

    def set_intl_last_seen(self, quote: IntlQuote, retention_hours: int, *, record_history: bool) -> None:
        """保存最新国际报价供小窗口展示；开盘时才写入历史（休市价格不参与滚动窗口）。"""
        observed_at_epoch = int(quote.fetched_at.timestamp())
        values = {
            "intl_last_price": str(quote.price),
            "intl_last_symbol": quote.symbol,
            "intl_last_session": quote.session or "",
            "intl_last_update_epoch": str(quote.update_epoch or ""),
            "intl_last_change_abs": "" if quote.change_abs is None else str(quote.change_abs),
            "intl_last_change_pct": "" if quote.change_pct is None else f"{quote.change_pct:.2f}",
            "intl_last_seen_epoch": str(observed_at_epoch),
            "intl_consecutive_failure_count": "0",
        }
        with self._connection() as connection:
            if record_history:
                connection.execute(
                    """
                    INSERT INTO intl_price_history (symbol, price, observed_at_epoch)
                    VALUES (?, ?, ?)
                    """,
                    (quote.symbol, quote.price, observed_at_epoch),
                )
            connection.execute(
                "DELETE FROM intl_price_history WHERE observed_at_epoch < ?",
                (observed_at_epoch - retention_hours * 3600,),
            )
            for key, value in values.items():
                self._upsert(connection, key, value)

    def get_intl_latest(self) -> dict | None:
        """返回最近一次国际报价：price、change_abs、change_pct、session、update_epoch、observed_at_epoch。"""
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT key, value FROM monitor_state WHERE key LIKE 'intl_last_%'"
            ).fetchall()
        state = {row["key"]: row["value"] for row in rows}
        if not state.get("intl_last_price") or not state.get("intl_last_seen_epoch"):
            return None

        def optional_float(key: str) -> float | None:
            value = state.get(key)
            return float(value) if value else None

        update_epoch = state.get("intl_last_update_epoch")
        return {
            "symbol": state.get("intl_last_symbol", ""),
            "price": float(state["intl_last_price"]),
            "change_abs": optional_float("intl_last_change_abs"),
            "change_pct": optional_float("intl_last_change_pct"),
            "session": state.get("intl_last_session") or None,
            "update_epoch": int(update_epoch) if update_epoch else None,
            "observed_at_epoch": int(state["intl_last_seen_epoch"]),
        }

    def get_intl_window_price(self, window_seconds: int, now: datetime) -> float | None:
        cutoff = int(now.timestamp()) - window_seconds
        with self._connection() as connection:
            row = connection.execute(
                """
                SELECT price FROM intl_price_history
                WHERE observed_at_epoch <= ?
                ORDER BY observed_at_epoch DESC, id DESC
                LIMIT 1
                """,
                (cutoff,),
            ).fetchone()
        return float(row["price"]) if row else None

    def increment_intl_failure_count(self) -> int:
        with self._connection() as connection:
            current = connection.execute(
                "SELECT value FROM monitor_state WHERE key = 'intl_consecutive_failure_count'"
            ).fetchone()
            count = int(current["value"]) + 1 if current else 1
            self._upsert(connection, "intl_consecutive_failure_count", str(count))
            return count

    def reset_intl_failure_count(self) -> None:
        self._set_values({"intl_consecutive_failure_count": "0"})

    def set_intl_baseline(self, price: float) -> None:
        """首次运行只记录基准价，不发提醒。"""
        self._set_values({"intl_last_notified_price": f"{price:.2f}"})

    def record_intl_notification(self, event_id: str, quote: IntlQuote, price_change: float) -> None:
        """飞书成功接收后调用：记录事件并更新国际金价的提醒基准、时间和方向。"""
        with self._connection() as connection:
            now = datetime.now().astimezone().isoformat()
            connection.execute(
                """
                INSERT INTO notification_events (
                    event_id, buy_price, sell_price, price_change, sent_at
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (event_id, quote.price, quote.price, price_change, now),
            )
            self._upsert(connection, "intl_last_notified_price", f"{quote.price:.2f}")
            self._upsert(connection, "intl_last_notified_at", now)
            direction = 1 if price_change > 0 else -1 if price_change < 0 else 0
            self._upsert(connection, "intl_last_notified_direction", str(direction))

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.path)
        connection.row_factory = sqlite3.Row
        try:
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def _set_values(self, values: dict[str, str]) -> None:
        with self._connection() as connection:
            for key, value in values.items():
                self._upsert(connection, key, value)

    @staticmethod
    def _upsert(connection: sqlite3.Connection, key: str, value: str) -> None:
        connection.execute(
            """
            INSERT INTO monitor_state (key, value, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET
                value = excluded.value,
                updated_at = excluded.updated_at
            """,
            (key, value, datetime.now().astimezone().isoformat()),
        )

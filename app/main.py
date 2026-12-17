import logging
import os
import signal
import subprocess
import sys
import threading
import time
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from zoneinfo import ZoneInfo

from app.config import settings
from app.database import StateDatabase
from app.services.ccb_client import CcbGoldClient
from app.services.daily_reference import DailyReferenceUpdater
from app.services.intl_gold import IntlGoldClient
from app.services.intl_monitor import IntlGoldMonitor, format_intl_reference
from app.services.monitor_loop import GoldMonitor
from app.services.notifier import FeishuNotifier
from app.services.quote_sources import Ngjs01QuoteSource, PublicTrendChartSource
from app.services.trading_hours import MonitorSchedule
from app.service_control import (
    is_process_running,
    read_lock_pid,
    refresh_request_path,
    stop_request_path,
)

logger = logging.getLogger(__name__)


class TimezoneFormatter(logging.Formatter):
    def __init__(self, timezone_name: str) -> None:
        super().__init__("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
        self.timezone = ZoneInfo(timezone_name)

    def formatTime(self, record: logging.LogRecord, datefmt: str | None = None) -> str:
        timestamp = datetime.fromtimestamp(record.created, self.timezone)
        if datefmt:
            return timestamp.strftime(datefmt)
        return f"{timestamp.strftime('%Y-%m-%d %H:%M:%S')},{int(record.msecs):03d}"


class SingleInstanceLock:
    """避免同一个数据目录同时运行多个轮询进程。"""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.acquired = False

    def acquire(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            descriptor = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError as error:
            pid = read_lock_pid(self.path)
            if pid is not None and is_process_running(pid):
                raise RuntimeError(f"监控服务已在运行（PID {pid}，锁文件: {self.path}）") from error
            # 上次进程被强制结束时遗留的锁，进程已不存在，清理后重新获取。
            logger.warning("清理遗留锁文件: %s（PID %s 已不存在）", self.path, pid)
            self.path.unlink(missing_ok=True)
            try:
                descriptor = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError as retry_error:
                raise RuntimeError(f"监控服务已在运行（锁文件: {self.path}）") from retry_error
        with os.fdopen(descriptor, "w", encoding="utf-8") as lock_file:
            lock_file.write(str(os.getpid()))
        self.acquired = True

    def release(self) -> None:
        if self.acquired:
            self.path.unlink(missing_ok=True)
            self.acquired = False


def configure_logging() -> None:
    settings.log_path.parent.mkdir(parents=True, exist_ok=True)
    formatter = TimezoneFormatter(settings.log_timezone)
    console_handler = logging.StreamHandler()
    console_handler.setFormatter(formatter)
    file_handler = RotatingFileHandler(
        settings.log_path,
        maxBytes=settings.log_max_mb * 1024 * 1024,
        backupCount=settings.log_backup_count,
        encoding="utf-8",
    )
    file_handler.setFormatter(formatter)
    logging.basicConfig(
        level=settings.log_level.upper(),
        handlers=[console_handler, file_handler],
        force=True,
    )


def has_graphical_desktop() -> bool:
    if sys.platform == "win32" or sys.platform == "darwin":
        return True
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


def start_desktop_widget() -> subprocess.Popen | None:
    """以独立进程启动桌面置顶小窗口；失败只记录日志，不影响监控。"""
    if not settings.desktop_widget_enabled:
        return None
    if not has_graphical_desktop():
        logger.info("未检测到图形桌面，跳过桌面小窗口")
        return None
    try:
        process = subprocess.Popen([sys.executable, "-m", "app.desktop_widget"])
    except OSError as error:
        logger.warning("桌面小窗口启动失败: %s", error)
        return None
    logger.info("桌面置顶小窗口已启动（PID %s）", process.pid)
    return process


def stop_desktop_widget(process: subprocess.Popen | None) -> None:
    if process is None or process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()


def watch_stop_request(
    path: Path,
    stop_event: threading.Event,
    check_seconds: float = 1,
) -> None:
    """后台运行时没有控制台可按 Ctrl+C，停止脚本通过写入请求文件通知退出。"""
    while not stop_event.wait(check_seconds):
        if path.exists():
            logger.info("收到停止脚本请求，正在停止监控服务")
            stop_event.set()


def wait_for_next_tick(
    stop_event: threading.Event,
    refresh_request: Path,
    timeout_seconds: float,
    check_seconds: float = 0.5,
) -> None:
    """等待下一轮采集；收到停止信号或小窗口的立即刷新请求时提前返回。"""
    deadline = time.monotonic() + timeout_seconds
    while not stop_event.is_set():
        if refresh_request.exists():
            return
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        stop_event.wait(min(remaining, check_seconds))


# 建行提醒只附带足够新的国际参考价，避免把休市前的旧价格当作当前价。
INTL_REFERENCE_MAX_AGE_SECONDS = 600


def build_schedules() -> tuple[MonitorSchedule, MonitorSchedule]:
    """解析监控时段配置；写错时抛出 ValueError，启动失败并在日志里写明错误段。"""
    return (
        MonitorSchedule.parse(settings.ccb_monitor_hours, "CCB_MONITOR_HOURS "),
        MonitorSchedule.parse(settings.intl_monitor_hours, "INTL_MONITOR_HOURS "),
    )


def build_notifier() -> FeishuNotifier:
    return FeishuNotifier(
        enabled=settings.feishu_enabled,
        app_id=settings.app_id,
        app_secret=settings.app_secret,
        receive_id=settings.receive_id,
        receive_id_type=settings.receive_id_type,
        retry_count=settings.notification_retry_count,
        display_timezone=settings.log_timezone,
    )


def build_intl_monitor(
    database: StateDatabase,
    notifier: FeishuNotifier,
    intl_schedule: MonitorSchedule,
    ccb_schedule: MonitorSchedule,
) -> IntlGoldMonitor | None:
    if not settings.intl_gold_enabled:
        return None
    symbols = [name.strip() for name in settings.intl_gold_symbols.split(",") if name.strip()]
    timezone = ZoneInfo(settings.log_timezone)

    def ccb_reference(now: datetime) -> str | None:
        # 只在建行交易时段附带建行当前买卖价。
        if not ccb_schedule.contains(now, timezone):
            return None
        latest = database.get_latest_price()
        if latest is None:
            return None
        return f"买 {latest['buy_price']:.2f} | 卖 {latest['sell_price']:.2f}"

    return IntlGoldMonitor(
        client=IntlGoldClient(symbols, timeout_seconds=settings.request_timeout_seconds),
        notifier=notifier,
        database=database,
        schedule=intl_schedule,
        threshold=settings.intl_threshold,
        short_window_seconds=settings.short_window_seconds,
        short_window_threshold=settings.intl_short_window_threshold,
        long_window_seconds=settings.long_window_seconds,
        long_window_threshold=settings.intl_long_window_threshold,
        cooldown_seconds=(
            settings.intl_cooldown_seconds
            if settings.intl_cooldown_seconds is not None
            else settings.alert_cooldown_seconds
        ),
        history_retention_hours=settings.price_history_retention_hours,
        failure_alert_threshold=(
            settings.intl_failure_alert_threshold
            if settings.intl_failure_alert_threshold is not None
            else settings.source_failure_alert_threshold
        ),
        failure_alert_cooldown_seconds=settings.source_failure_alert_cooldown_seconds,
        display_timezone=settings.log_timezone,
        ccb_reference=ccb_reference,
    )


def intl_reference_line(database: StateDatabase) -> str | None:
    latest = database.get_intl_latest()
    if latest is None or time.time() - latest["observed_at_epoch"] > INTL_REFERENCE_MAX_AGE_SECONDS:
        return None
    return format_intl_reference(latest)


def build_monitor(
    database: StateDatabase,
    schedule: MonitorSchedule | None = None,
    notifier: FeishuNotifier | None = None,
) -> GoldMonitor:
    source_factories = {
        "ngjs01": lambda: Ngjs01QuoteSource(
            timeout_seconds=settings.request_timeout_seconds,
            session_page_url=settings.ngjs01_session_page_url,
            session_init_url=settings.ngjs01_session_init_url,
            quote_url=settings.ngjs01_url,
        ),
        "public_trend": lambda: PublicTrendChartSource(
            url=settings.ccb_gold_url,
            timeout_seconds=settings.request_timeout_seconds,
        ),
    }
    source_names = [
        name.strip().lower()
        for name in settings.ccb_quote_sources.split(",")
        if name.strip()
    ]
    unknown_sources = set(source_names) - source_factories.keys()
    if unknown_sources:
        raise ValueError(f"未知建行报价源: {', '.join(sorted(unknown_sources))}")
    if not source_names:
        raise ValueError("CCB_QUOTE_SOURCES 至少需要配置一个报价源")

    return GoldMonitor(
        client=CcbGoldClient(
            url=None,
            timeout_seconds=settings.request_timeout_seconds,
            retry_count=settings.request_retry_count,
            sources=[source_factories[name]() for name in source_names],
        ),
        notifier=notifier or build_notifier(),
        database=database,
        threshold=settings.price_change_threshold,
        send_on_startup=settings.send_on_startup,
        short_window_seconds=settings.short_window_seconds,
        short_window_threshold=settings.short_window_threshold,
        long_window_seconds=settings.long_window_seconds,
        long_window_threshold=settings.long_window_threshold,
        cooldown_seconds=settings.alert_cooldown_seconds,
        history_retention_hours=settings.price_history_retention_hours,
        source_failure_alert_threshold=settings.source_failure_alert_threshold,
        source_failure_alert_cooldown_seconds=settings.source_failure_alert_cooldown_seconds,
        quote_stale_seconds=settings.quote_stale_seconds,
        quote_stale_alert_cooldown_seconds=settings.quote_stale_alert_cooldown_seconds,
        display_timezone=settings.log_timezone,
        schedule=schedule,
        intl_reference=(lambda: intl_reference_line(database)) if settings.intl_gold_enabled else None,
    )


def main() -> int:
    configure_logging()
    database = StateDatabase(settings.sqlite_path)
    database.initialize()
    lock = SingleInstanceLock(settings.sqlite_path.with_suffix(".lock"))
    stop_event = threading.Event()
    monitor: GoldMonitor | None = None
    intl_monitor: IntlGoldMonitor | None = None
    widget_process: subprocess.Popen | None = None
    daily_reference: DailyReferenceUpdater | None = None

    def request_stop(signum: int, _frame: object) -> None:
        logger.info("收到信号 %s，正在停止监控服务", signum)
        stop_event.set()

    signal.signal(signal.SIGINT, request_stop)
    signal.signal(signal.SIGTERM, request_stop)

    stop_request = stop_request_path()
    refresh_request = refresh_request_path()

    try:
        lock.acquire()
        stop_request.unlink(missing_ok=True)  # 忽略上次遗留的停止请求
        refresh_request.unlink(missing_ok=True)
        threading.Thread(
            target=watch_stop_request,
            args=(stop_request, stop_event),
            name="stop-request-watcher",
            daemon=True,
        ).start()
        ccb_schedule, intl_schedule = build_schedules()
        notifier = build_notifier()
        monitor = build_monitor(database, schedule=ccb_schedule, notifier=notifier)
        intl_monitor = build_intl_monitor(database, notifier, intl_schedule, ccb_schedule)
        logger.info(
            "建设银行积存金监控已启动：间隔 %s 秒，阈值 5分 %.2f%% / 15分 %.2f%% / 累计 %.2f%%",
            settings.poll_interval_seconds,
            settings.short_window_threshold,
            settings.long_window_threshold,
            settings.price_change_threshold,
        )
        if intl_monitor is not None:
            logger.info(
                "国际金价监控已启动：%s，阈值 5分 %.2f%% / 15分 %.2f%% / 累计 %.2f%%",
                settings.intl_gold_symbols,
                settings.intl_short_window_threshold,
                settings.intl_long_window_threshold,
                settings.intl_threshold,
            )
        widget_process = start_desktop_widget()
        daily_reference = DailyReferenceUpdater(
            source=PublicTrendChartSource(
                url=settings.ccb_gold_url,
                timeout_seconds=settings.request_timeout_seconds,
            ),
            database=database,
            interval_seconds=settings.daily_reference_refresh_seconds,
            timezone=ZoneInfo(settings.log_timezone),
            schedule=ccb_schedule,
        )
        while not stop_event.is_set():
            if refresh_request.exists():
                # 先删除再采集：采集期间再次点击刷新会在下一轮生效。
                refresh_request.unlink(missing_ok=True)
                logger.info("收到小窗口立即刷新请求")
            if daily_reference is not None:
                daily_reference.maybe_update()
            try:
                monitor.tick()
            except Exception as error:
                failure_count = database.increment_failure_count()
                logger.exception("本轮监控失败（连续失败 %s 次）: %s", failure_count, error)
                try:
                    monitor.handle_failure(error, failure_count)
                except Exception as alert_error:
                    logger.exception("数据源异常提醒发送失败: %s", alert_error)
            if intl_monitor is not None:
                intl_monitor.run_once()  # 内部捕获全部异常，不影响建行监控
            wait_for_next_tick(stop_event, refresh_request, settings.poll_interval_seconds)
    except (RuntimeError, ValueError) as error:
        # 后台运行时没有控制台，启动失败原因必须写进日志文件。
        logger.error("%s", error)
        return 1
    finally:
        stop_desktop_widget(widget_process)
        if daily_reference is not None:
            daily_reference.close()
        if monitor is not None:
            monitor.close()
        if intl_monitor is not None:
            intl_monitor.close()
        if lock.acquired:
            stop_request.unlink(missing_ok=True)
            refresh_request.unlink(missing_ok=True)
        lock.release()

    return 0


if __name__ == "__main__":
    sys.exit(main())

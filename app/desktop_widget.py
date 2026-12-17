"""桌面置顶小窗口：只读 SQLite 状态库，展示最新积存金报价。

与监控主循环解耦：作为独立进程运行，关闭小窗口不影响监控和飞书提醒。
可单独启动：python -m app.desktop_widget
"""

import logging
import sys
import time
from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

from app.config import settings
from app.database import StateDatabase
from app.service_control import lock_path, refresh_request_path, running_pid
from app.services.trading_hours import (
    DEFAULT_CCB_SCHEDULE,
    DEFAULT_INTL_SCHEDULE,
    MonitorSchedule,
    is_ccb_gold_trading_time,
    parse_schedule,
)

logger = logging.getLogger(__name__)

UP_COLOR = "#FF6369"  # 国内习惯：涨红（深色底上提亮，保证对比度）
DOWN_COLOR = "#3DD68C"  # 跌绿
FLAT_COLOR = "#D0D4DC"
MUTED_COLOR = "#B4BAC6"
WARN_COLOR = "#F5A524"
BG_COLOR = "#16181D"
FG_COLOR = "#F2F4F7"
ACCENT_COLOR = "#4EA1FF"

# 手动刷新：请求监控进程立即取价后，小窗口每 0.5 秒查看一次状态库，最多等 10 秒。
MANUAL_REFRESH_POLL_MS = 500
MANUAL_REFRESH_TIMEOUT_SECONDS = 10
REFRESH_RESULT_SHOW_SECONDS = 2

# 页面切换：建行积存金（元/克）和国际金价（美元/盎司）。
PAGES = ("ccb", "intl")
PAGE_TOGGLE_TEXT = {"ccb": "国际", "intl": "建行"}  # 按钮显示“点了会切到哪一页”
PAGE_MENU_TEXT = {"ccb": "切换到国际金价", "intl": "切换到建行积存金"}
# 小窗告警使用独立于飞书的状态。
PAGE_ALERT_KEY = {"ccb": "widget_ccb_last_alert_at", "intl": "widget_intl_last_alert_at"}
ALERT_BLINK_MS = 500


@dataclass
class WidgetSnapshot:
    buy_price: float | None
    sell_price: float | None
    short_change: float | None
    long_change: float | None
    source_timestamp: str
    status: str
    status_is_warning: bool
    day_change: float | None = None
    day_change_pct: float | None = None
    observed_at_epoch: int | None = None
    symbol: str | None = None
    short_change_pct: float | None = None
    long_change_pct: float | None = None


def build_snapshot(
    database: StateDatabase,
    now: datetime,
    timezone: ZoneInfo,
    short_window_seconds: int,
    long_window_seconds: int,
    stale_seconds: int,
    schedule: MonitorSchedule | None = None,
) -> WidgetSnapshot:
    """从状态库计算小窗口需要展示的内容，不做任何写入。"""
    latest = database.get_latest_price()
    failure_count = database.get_int("consecutive_failure_count")
    buy_price = float(latest["buy_price"]) if latest else None
    sell_price = float(latest["sell_price"]) if latest else None

    short_change, short_pct = window_change(buy_price, database.get_window_price(short_window_seconds, now))
    long_change, long_pct = window_change(buy_price, database.get_window_price(long_window_seconds, now))

    # 今日涨跌 = 当前买入价 - 昨收价（昨收由监控进程定期从公开分时接口写入）。
    prev_close = database.get_float("daily_prev_close")
    day_change = day_change_pct = None
    if buy_price is not None and prev_close:
        day_change = round(buy_price - prev_close, 2)
        day_change_pct = round(day_change / prev_close * 100, 2)

    if not is_ccb_gold_trading_time(now, timezone, schedule):
        status, warning = "非交易时段", False
    elif failure_count > 0:
        status, warning = f"采集失败 {failure_count} 次", True
    elif latest is None:
        status, warning = "等待首个报价", False
    elif now.timestamp() - latest["observed_at_epoch"] >= stale_seconds:
        status, warning = "数据未更新", True
    else:
        status, warning = "运行中", False

    return WidgetSnapshot(
        buy_price=buy_price,
        sell_price=sell_price,
        short_change=short_change,
        long_change=long_change,
        short_change_pct=short_pct,
        long_change_pct=long_pct,
        source_timestamp=format_quote_timestamp(latest["source_timestamp"]) if latest else "--",
        status=status,
        status_is_warning=warning,
        day_change=day_change,
        day_change_pct=day_change_pct,
        observed_at_epoch=int(latest["observed_at_epoch"]) if latest else None,
    )


def build_intl_snapshot(
    database: StateDatabase,
    now: datetime,
    timezone: ZoneInfo,
    short_window_seconds: int,
    long_window_seconds: int,
    stale_seconds: int,
    schedule: MonitorSchedule | None = None,
) -> WidgetSnapshot:
    """国际金价页：price 放在 buy_price，今日涨跌直接用接口的 change_abs / change。"""
    latest = database.get_intl_latest()
    failure_count = database.get_int("intl_consecutive_failure_count")
    price = latest["price"] if latest else None

    short_change, short_pct = window_change(price, database.get_intl_window_price(short_window_seconds, now))
    long_change, long_pct = window_change(price, database.get_intl_window_price(long_window_seconds, now))

    in_hours = (schedule or DEFAULT_INTL_SCHEDULE).contains(now, timezone)
    if not in_hours or (latest is not None and latest["session"] not in (None, "market")):
        status, warning = "非交易时段", False
    elif failure_count > 0:
        status, warning = f"采集失败 {failure_count} 次", True
    elif latest is None:
        status, warning = "等待首个报价", False
    elif now.timestamp() - latest["observed_at_epoch"] >= stale_seconds:
        status, warning = "数据未更新", True
    else:
        status, warning = "运行中", False

    quote_time = "--"
    if latest and latest["update_epoch"]:
        quote_time = datetime.fromtimestamp(latest["update_epoch"], timezone).strftime("%H:%M:%S")
    return WidgetSnapshot(
        symbol=latest["symbol"] if latest else None,
        buy_price=price,
        sell_price=None,
        short_change=short_change,
        long_change=long_change,
        short_change_pct=short_pct,
        long_change_pct=long_pct,
        source_timestamp=quote_time,
        status=status,
        status_is_warning=warning,
        day_change=latest["change_abs"] if latest else None,
        day_change_pct=latest["change_pct"] if latest else None,
        observed_at_epoch=latest["observed_at_epoch"] if latest else None,
    )


def load_schedule(text: str, default: MonitorSchedule) -> MonitorSchedule:
    """小窗口读取监控时段配置；配置错误时主进程会启动失败，这里退回默认值避免崩溃。"""
    try:
        return parse_schedule(text)
    except ValueError:
        logger.warning("监控时段配置错误，小窗口使用默认时段: %s", text)
        return default


def format_quote_timestamp(value: object) -> str:
    """报价时间只显示时分秒：NGJS01 返回 "2026-11-26 14:15:20.978"，去掉日期和毫秒。"""
    text = str(value).strip()
    if not text:
        return "--"
    return text.split(".", 1)[0].split(" ")[-1]


def status_hint(status: str) -> str:
    """正常运行时不显示状态；休市或异常时在报价时间后追加简短提示。"""
    if status == "运行中":
        return ""
    if status == "非交易时段":
        return "休市"
    return status


def format_change(change: float | None) -> tuple[str, str]:
    if change is None:
        return "--", MUTED_COLOR
    if change > 0:
        return f"+{change:.2f}", UP_COLOR
    if change < 0:
        return f"{change:.2f}", DOWN_COLOR
    return "0.00", FLAT_COLOR


def window_change(price: float | None, baseline: float | None) -> tuple[float | None, float | None]:
    if price is None or baseline is None or baseline <= 0:
        return None, None
    change = price - baseline
    return round(change, 2), change / baseline * 100


def format_window_change(change: float | None, percentage: float | None) -> tuple[str, str]:
    amount, color = format_change(change)
    if change is None or percentage is None:
        return "--", MUTED_COLOR
    sign = "+" if percentage > 0 else ""
    return f"{sign}{percentage:.2f}%（{amount}）", color


def _window_label(seconds: int) -> str:
    return f"{seconds // 60}分" if seconds % 60 == 0 else f"{seconds}秒"


def enable_dpi_awareness() -> None:
    """Windows 缩放（如 125%）下，未声明 DPI 感知的窗口会被系统位图拉伸，文字发虚。"""
    if sys.platform != "win32":
        return
    import ctypes

    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)  # 系统级 DPI 感知
    except (AttributeError, OSError):
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except (AttributeError, OSError):
            logger.debug("无法设置 DPI 感知", exc_info=True)


class DesktopWidget:
    def __init__(self, database: StateDatabase) -> None:
        import tkinter as tk

        self.tk = tk
        self.database = database
        self.timezone = ZoneInfo(settings.log_timezone)
        self.refresh_ms = settings.desktop_widget_refresh_seconds * 1000
        self._drag_offset = (0, 0)
        self.ccb_schedule = load_schedule(settings.ccb_monitor_hours, DEFAULT_CCB_SCHEDULE)
        self.intl_schedule = load_schedule(settings.intl_monitor_hours, DEFAULT_INTL_SCHEDULE)
        self.intl_enabled = settings.intl_gold_enabled
        # 每次启动都从建行页开始；闪烁红点提示尚未查看的小窗告警。
        self.page = "ccb"
        self._seen_alert = {page: self._last_alert(page) for page in PAGES}
        self._alert_pending = False
        self._blink_visible = False

        enable_dpi_awareness()
        self.root = tk.Tk()
        self.root.title("积存金")
        self.root.overrideredirect(True)  # 无边框
        self.root.attributes("-topmost", True)
        self.root.attributes("-alpha", settings.desktop_widget_opacity)
        self.root.configure(bg=BG_COLOR)

        frame = tk.Frame(self.root, bg=BG_COLOR, padx=12, pady=8)
        frame.pack(fill="both", expand=True)

        # 第 1 行：积存价（左）和赎回价（右），同字号粗体，按今日涨跌着色。
        prices = tk.Frame(frame, bg=BG_COLOR)
        prices.pack(fill="x")
        self.buy_caption, self.buy_label = self._price_pair(prices, "买", side="left")
        self.sell_caption, self.sell_label = self._price_pair(prices, "卖", side="right", padx=(16, 0))

        # 第 2 行先显示今日涨跌幅，再显示涨跌额。右端为立即刷新按钮。
        day_row = tk.Frame(frame, bg=BG_COLOR)
        day_row.pack(fill="x", pady=(2, 0))
        self.day_label = tk.Label(
            day_row, text="今日 --", bg=BG_COLOR, fg=MUTED_COLOR,
            font=("Microsoft YaHei UI", 10, "bold"),
        )
        self.day_label.pack(side="left")
        refresh_label = tk.Label(
            day_row, text="⟳", bg=BG_COLOR, fg=MUTED_COLOR,
            font=("Segoe UI Symbol", 12), cursor="hand2",
        )
        refresh_label.pack(side="right")
        refresh_label.bind("<Button-1>", lambda _event: self.manual_refresh())
        refresh_label.bind("<Enter>", lambda _event: self._set_refresh_icon_color(FG_COLOR))
        refresh_label.bind("<Leave>", lambda _event: self._set_refresh_icon_color(MUTED_COLOR))
        self.refresh_label = refresh_label
        # ⟳ 左侧为页面切换按钮和独立告警红点；点击红点确认当前页告警。
        no_drag = [refresh_label]
        self.toggle_label = self.dot_label = None
        if self.intl_enabled:
            toggle_label = tk.Label(
                day_row, text=PAGE_TOGGLE_TEXT[self.page], bg=BG_COLOR, fg=MUTED_COLOR,
                font=("Microsoft YaHei UI", 9), cursor="hand2",
            )
            toggle_label.pack(side="right", padx=(0, 6))
            toggle_label.bind("<Button-1>", lambda _event: self.toggle_page())
            toggle_label.bind("<Enter>", lambda _event: toggle_label.configure(fg=FG_COLOR))
            toggle_label.bind("<Leave>", lambda _event: toggle_label.configure(fg=MUTED_COLOR))
            self.toggle_label = toggle_label
            no_drag.append(toggle_label)
        self.dot_label = tk.Label(
            day_row, text="●", width=2, bg=BG_COLOR, fg=BG_COLOR,
            font=("Microsoft YaHei UI", 7), cursor="hand2",
        )
        self.dot_label.pack(side="right")
        self.dot_label.bind("<Button-1>", lambda _event: self.acknowledge_alert())
        no_drag.append(self.dot_label)
        # 手动刷新状态：等待监控进程写入比 _manual_base_epoch 更新的报价。
        self._manual_deadline: float | None = None
        self._manual_base_epoch: int | None = None
        self._hint: tuple[str, str] | None = None
        self._hint_until = 0.0
        self._last_snapshot: WidgetSnapshot | None = None

        # 第 3、4 行：短周期与长周期滚动涨跌分别展示。
        changes = tk.Frame(frame, bg=BG_COLOR)
        changes.pack(fill="x")
        self.short_label = self._small_label(changes)
        self.long_label = self._small_label(changes)

        # 第 5 行：报价时间；只有异常或休市时在后面追加状态提示。
        footer = tk.Frame(frame, bg=BG_COLOR)
        footer.pack(fill="x")
        self.time_label = self._small_label(footer, fg=MUTED_COLOR, side="left")
        self.status_label = self._small_label(footer, fg=MUTED_COLOR, side="left", padx=(8, 0))

        self.menu = tk.Menu(self.root, tearoff=0)
        self.menu.add_command(label="立即刷新", command=self.manual_refresh)
        if self.intl_enabled:
            self.menu.add_command(label=PAGE_MENU_TEXT[self.page], command=self.toggle_page)
        self.menu.add_command(label="关闭小窗口", command=self.root.destroy)
        self._bind_all_widgets(self.root, no_drag=tuple(no_drag))

        self.refresh()
        self._place_bottom_right()
        self._blink_alert()

    def _price_pair(self, parent, caption: str, side: str, padx=0):
        """浅灰小标签 + 粗体价格数字，返回价格数字的 Label。"""
        box = self.tk.Frame(parent, bg=BG_COLOR)
        box.pack(side=side, padx=padx)
        caption_label = self.tk.Label(
            box, text=caption, bg=BG_COLOR, fg=MUTED_COLOR, font=("Microsoft YaHei UI", 9),
        )
        caption_label.pack(side="left", anchor="s", pady=(0, 3))
        value = self.tk.Label(
            box, text="--", bg=BG_COLOR, fg=FG_COLOR, font=("Microsoft YaHei UI", 16, "bold"),
        )
        value.pack(side="left", padx=(4, 0))
        return caption_label, value

    def _small_label(self, parent, fg: str = FG_COLOR, side: str | None = None, padx=0):
        label = self.tk.Label(
            parent, text="", bg=BG_COLOR, fg=fg, font=("Microsoft YaHei UI", 9),
        )
        if side:
            label.pack(side=side, padx=padx)
        else:
            label.pack(anchor="w")
        return label

    def _bind_all_widgets(self, widget, no_drag) -> None:
        """整个窗口可左键拖动（刷新、切换按钮除外）、右键弹出菜单。"""
        if widget not in no_drag:
            widget.bind("<ButtonPress-1>", self._start_drag)
            widget.bind("<B1-Motion>", self._drag)
        widget.bind("<Button-3>", self._show_menu)
        for child in widget.winfo_children():
            if not isinstance(child, self.tk.Menu):
                self._bind_all_widgets(child, no_drag)

    def _place_bottom_right(self) -> None:
        self.root.update_idletasks()
        # 开启 DPI 感知后坐标是物理像素，按缩放比例换算（125% 时为 1.25）。
        scale = self.root.winfo_fpixels("1i") / 96
        width = max(self.root.winfo_reqwidth(), round(220 * scale))
        height = self.root.winfo_reqheight()
        x = self.root.winfo_screenwidth() - width - round(24 * scale)
        y = self.root.winfo_screenheight() - height - round(72 * scale)  # 让出任务栏
        self.root.geometry(f"{width}x{height}+{x}+{y}")

    def _start_drag(self, event) -> None:
        self._drag_offset = (
            event.x_root - self.root.winfo_x(),
            event.y_root - self.root.winfo_y(),
        )

    def _drag(self, event) -> None:
        dx, dy = self._drag_offset
        self.root.geometry(f"+{event.x_root - dx}+{event.y_root - dy}")

    def _show_menu(self, event) -> None:
        self.menu.tk_popup(event.x_root, event.y_root)

    def _last_alert(self, page: str) -> str | None:
        try:
            return self.database.get_text(PAGE_ALERT_KEY[page])
        except Exception:  # 状态库临时被占用时下一轮再读
            return None

    def toggle_page(self) -> None:
        """在建行页和国际页之间切换；切过去即视为已查看，清除该页的提醒标记。"""
        if not self.intl_enabled or self._manual_deadline is not None:
            return
        self.page = "intl" if self.page == "ccb" else "ccb"
        self._seen_alert[self.page] = self._last_alert(self.page)
        self.toggle_label.configure(text=PAGE_TOGGLE_TEXT[self.page])
        menu_index = 1  # 菜单顺序：立即刷新、切换页面、关闭小窗口
        self.menu.entryconfigure(menu_index, label=PAGE_MENU_TEXT[self.page])
        self._hint = None
        self.refresh()

    def acknowledge_alert(self) -> None:
        """点击红点确认当前页；另一页告警通过切换到该页确认。"""
        self._seen_alert[self.page] = self._last_alert(self.page)
        self._update_alert_dot()

    def _update_alert_dot(self) -> None:
        pages = PAGES if self.intl_enabled else ("ccb",)
        pending = any(
            self._last_alert(page) not in (None, self._seen_alert.get(page))
            for page in pages
        )
        if pending and not self._alert_pending:
            self._blink_visible = True
        self._alert_pending = pending
        self.dot_label.configure(fg=UP_COLOR if pending and self._blink_visible else BG_COLOR)

    def _blink_alert(self) -> None:
        self._blink_visible = not self._blink_visible
        self.dot_label.configure(
            fg=UP_COLOR if self._alert_pending and self._blink_visible else BG_COLOR,
        )
        self.root.after(ALERT_BLINK_MS, self._blink_alert)

    def _page_schedule(self) -> MonitorSchedule:
        return self.intl_schedule if self.page == "intl" else self.ccb_schedule

    def _set_refresh_icon_color(self, color: str) -> None:
        # 刷新进行中图标保持蓝色，不被鼠标移入移出覆盖。
        if self._manual_deadline is None:
            self.refresh_label.configure(fg=color)

    def _show_hint(self, text: str, color: str, seconds: float | None = None) -> None:
        self._hint = (text, color)
        self._hint_until = time.monotonic() + seconds if seconds else float("inf")
        self.status_label.configure(text=text, fg=color)

    def manual_refresh(self) -> None:
        """请求监控进程立即取一次报价，并在拿到新报价前给出“刷新中”反馈。"""
        if self._manual_deadline is not None:
            return  # 上一次刷新还在进行，忽略重复点击
        if not self._page_schedule().contains(datetime.now(self.timezone), self.timezone):
            self._show_hint("休市，无新报价", MUTED_COLOR, REFRESH_RESULT_SHOW_SECONDS)
            self.refresh()
            return
        if running_pid(lock_path()) is None:
            self._show_hint("监控未运行", WARN_COLOR, REFRESH_RESULT_SHOW_SECONDS)
            self.refresh()
            return
        try:
            refresh_request_path().write_text("1", encoding="utf-8")
        except OSError as error:
            logger.warning("写入刷新请求失败: %s", error)
            self._show_hint("刷新失败", WARN_COLOR, REFRESH_RESULT_SHOW_SECONDS)
            return
        self._manual_base_epoch = self._last_snapshot.observed_at_epoch if self._last_snapshot else None
        self._manual_deadline = time.monotonic() + MANUAL_REFRESH_TIMEOUT_SECONDS
        self.refresh_label.configure(fg=ACCENT_COLOR)
        self._show_hint("刷新中…", ACCENT_COLOR)
        self.refresh()

    def _finish_manual_refresh(self, text: str, color: str) -> None:
        self._manual_deadline = None
        self._manual_base_epoch = None
        self.refresh_label.configure(fg=MUTED_COLOR)
        self._show_hint(text, color, REFRESH_RESULT_SHOW_SECONDS)

    def refresh(self) -> None:
        try:
            builder = build_intl_snapshot if self.page == "intl" else build_snapshot
            snapshot = builder(
                self.database,
                datetime.now(self.timezone),
                self.timezone,
                settings.short_window_seconds,
                settings.long_window_seconds,
                settings.quote_stale_seconds,
                self._page_schedule(),
            )
            self._update_alert_dot()
            if self._manual_deadline is not None:
                base = self._manual_base_epoch
                got_new = snapshot.observed_at_epoch is not None and (
                    base is None or snapshot.observed_at_epoch > base
                )
                if got_new:
                    self._finish_manual_refresh("已更新", ACCENT_COLOR)
                elif time.monotonic() >= self._manual_deadline:
                    self._finish_manual_refresh("刷新超时", WARN_COLOR)
            self._last_snapshot = snapshot
            self._render(snapshot)
        except Exception as error:  # 状态库被占用等临时问题，下一轮重试
            logger.warning("桌面小窗口刷新失败: %s", error)
            self.status_label.configure(text="读取状态失败", fg=WARN_COLOR)
        finally:
            if getattr(self, "_after_id", None):
                self.root.after_cancel(self._after_id)
            # 手动刷新等待期间加快轮询；提示到期后尽快恢复正常显示。
            delay = self.refresh_ms
            if self._manual_deadline is not None:
                delay = MANUAL_REFRESH_POLL_MS
            elif self._hint is not None and self._hint_until != float("inf"):
                remaining_ms = int((self._hint_until - time.monotonic()) * 1000)
                delay = max(100, min(delay, remaining_ms))
            self._after_id = self.root.after(delay, self.refresh)

    def _render(self, snapshot: WidgetSnapshot) -> None:
        buy = f"{snapshot.buy_price:.2f}" if snapshot.buy_price is not None else "--"
        sell = f"{snapshot.sell_price:.2f}" if snapshot.sell_price is not None else "--"
        short_text, short_color = format_window_change(snapshot.short_change, snapshot.short_change_pct)
        long_text, long_color = format_window_change(snapshot.long_change, snapshot.long_change_pct)
        day_text, day_color = format_change(snapshot.day_change)
        if snapshot.day_change_pct is not None:
            sign = "+" if snapshot.day_change_pct > 0 else ""
            day_text = f"{sign}{snapshot.day_change_pct:.2f}%  {day_text}"
        # 两个价格都按今日涨跌着色；没有昨收基准时退回按短窗口涨跌着色。
        if snapshot.day_change is not None:
            price_color = day_color
        else:
            price_color = short_color if snapshot.short_change else FG_COLOR
        if self.page == "intl" and snapshot.symbol == "FX_IDC:XAUUSD":
            buy = f"{snapshot.buy_price:.3f}" if snapshot.buy_price is not None else "--"
            if snapshot.day_change is not None:
                day_text = f"{snapshot.day_change:+.3f}"
                if snapshot.day_change_pct is not None:
                    day_text = f"{snapshot.day_change_pct:+.2f}%  {day_text}"
        self.buy_label.configure(text=buy, fg=price_color)
        if self.page == "intl":
            # 国际页左侧显示行情来源和价格，右侧显示报价单位。
            self.buy_caption.configure(text="ICE" if snapshot.symbol == "FX_IDC:XAUUSD" else (snapshot.symbol or "国际").split(":")[0])
            self.sell_caption.configure(text="")
            self.sell_label.configure(
                text="美元/盎司", fg=MUTED_COLOR, font=("Microsoft YaHei UI", 9),
            )
        else:
            self.buy_caption.configure(text="买")
            self.sell_caption.configure(text="卖")
            self.sell_label.configure(
                text=sell, fg=price_color, font=("Microsoft YaHei UI", 16, "bold"),
            )
        self.day_label.configure(text=f"今日 {day_text}", fg=day_color)
        self.short_label.configure(
            text=f"{_window_label(settings.short_window_seconds)} {short_text}", fg=short_color,
        )
        self.long_label.configure(
            text=f"{_window_label(settings.long_window_seconds)} {long_text}", fg=long_color,
        )
        self.time_label.configure(text=snapshot.source_timestamp)
        # 手动刷新的提示（刷新中…/已更新/刷新超时）优先于状态提示，到期后恢复。
        if self._hint is not None and time.monotonic() < self._hint_until:
            text, color = self._hint
            self.status_label.configure(text=text, fg=color)
            return
        self._hint = None
        self.status_label.configure(
            text=status_hint(snapshot.status),
            fg=WARN_COLOR if snapshot.status_is_warning else MUTED_COLOR,
        )

    def run(self) -> None:
        self.root.mainloop()


def main() -> int:
    logging.basicConfig(level=settings.log_level.upper(), format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    database = StateDatabase(settings.sqlite_path)
    database.initialize()
    try:
        DesktopWidget(database).run()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())

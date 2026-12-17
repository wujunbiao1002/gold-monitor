from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """服务运行配置。本地从 .env 加载，生产环境由容器环境变量注入。"""

    poll_interval_seconds: int = Field(default=30, ge=1)
    # 三条阈值均以百分数配置，0.5 表示 0.5%。
    price_change_threshold: float = Field(default=1.0, gt=0)
    short_window_seconds: int = Field(default=300, ge=60)
    short_window_threshold: float = Field(default=0.5, gt=0)
    long_window_seconds: int = Field(default=900, ge=60)
    long_window_threshold: float = Field(default=1.0, gt=0)
    alert_cooldown_seconds: int = Field(default=300, ge=0)
    price_history_retention_hours: int = Field(default=24, ge=1)
    source_failure_alert_threshold: int = Field(default=3, ge=1)
    source_failure_alert_cooldown_seconds: int = Field(default=1800, ge=60)
    quote_stale_seconds: int = Field(default=180, ge=60)
    quote_stale_alert_cooldown_seconds: int = Field(default=1800, ge=60)
    send_on_startup: bool = True
    # 建行监控时段（北京时间），格式见 app/services/trading_hours.py。
    ccb_monitor_hours: str = "MON 09:10-24:00;TUE-FRI 00:00-24:00;SAT 00:00-02:30"

    # 国际金价（美元/盎司）：作为参考展示，并独立按三条规则提醒。
    intl_gold_enabled: bool = True
    intl_gold_symbols: str = "FX_IDC:XAUUSD,OANDA:XAUUSD,TVC:GOLD"
    intl_monitor_hours: str = "MON 06:00-24:00;TUE-FRI 00:00-24:00;SAT 00:00-06:00"
    intl_threshold: float = Field(default=1.0, gt=0)
    intl_short_window_threshold: float = Field(default=0.5, gt=0)
    intl_long_window_threshold: float = Field(default=1.0, gt=0)
    # 不填时沿用建行的同向冷却时间和连续失败提醒次数。
    intl_cooldown_seconds: int | None = Field(default=None, ge=0)
    intl_failure_alert_threshold: int | None = Field(default=None, ge=1)

    # 桌面置顶小窗口：仅在有图形桌面时启动，Docker/无显示环境自动跳过。
    desktop_widget_enabled: bool = True
    desktop_widget_refresh_seconds: int = Field(default=5, ge=1)
    desktop_widget_opacity: float = Field(default=1.0, ge=0.3, le=1.0)
    # 小窗口“今日涨跌”的昨收基准更新间隔（秒），从公开分时接口获取。
    daily_reference_refresh_seconds: int = Field(default=300, ge=60)

    feishu_enabled: bool = True
    app_id: str = Field(default="", repr=False)
    app_secret: str = Field(default="", repr=False)
    receive_id: str = Field(default="", repr=False)
    receive_id_type: str = "open_id"

    sqlite_path: Path = Path("data/gold_monitor.db")
    log_level: str = "INFO"
    log_path: Path = Path("logs/gold-monitor.log")
    log_timezone: str = "Asia/Shanghai"
    log_max_mb: int = Field(default=10, ge=1)
    log_backup_count: int = Field(default=7, ge=1, le=30)

    ccb_gold_url: str = (
        "https://gold3.ccb.com/webtran/static/trendchart/"
        "getAccountData.gsp?dateType=timeSharing&sec_code=999933"
    )
    ccb_quote_sources: str = "ngjs01,public_trend"
    ngjs01_session_page_url: str = (
        "https://gold3.ccb.com/chn/home/gold_new/cpjs/index.shtml"
    )
    ngjs01_session_init_url: str = (
        "https://gold3.ccb.com/tran/WCCMainPlatV5?"
        "CCB_IBSVersion=V5&SERVLET_NAME=WCCMainPlatV5&TXCODE=100119"
    )
    ngjs01_url: str = (
        "https://gold3.ccb.com/tran/WCCMainPlatV5?"
        "CCB_IBSVersion=V5&SERVLET_NAME=WCCMainPlatV5&TXCODE=NGJS01"
    )
    request_timeout_seconds: int = Field(default=20, ge=1)
    request_retry_count: int = Field(default=3, ge=1, le=5)
    notification_retry_count: int = Field(default=3, ge=1, le=5)

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        hide_input_in_errors=True,
    )


settings = Settings()

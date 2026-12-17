# Gold Monitor · 金价监控

同时跟踪建设银行积存金（元/克）和国际现货金（美元/盎司）。可用桌面置顶小窗查看报价，也可在服务器上运行，通过飞书接收涨跌、报价延迟和数据源异常提醒。两路行情各自保存告警基准和历史。

[配置模板](.env.example) · [自动部署与迁移](deploy/README.md) · [隐私与安全](SECURITY.md) · [Apache-2.0](LICENSE)

## 运行效果

在桌面小窗中点击「国际」或「建行」切换行情。两页都显示当日、近 5 分钟和近 15 分钟的涨跌幅与涨跌额。

| 建行积存金（元/克） | 国际现货金（美元/盎司） |
| :---: | :---: |
| ![建行小窗显示积存金买入价、卖出价和三个时段的涨跌](docs/assets/ccb-widget.png) | ![国际金价小窗显示 ICE 报价和三个时段的涨跌](docs/assets/international-widget.png) |

开启[飞书通知](#配置飞书)后，两个市场分别判断是否达到提醒阈值。下面两张卡片记录了同一分钟内的两次提醒，建行积存金在 5 分钟内上涨 0.51%，国际金价上涨 0.53%。

| 建行积存金 · 5 分钟涨幅 | 国际现货金 · 5 分钟涨幅 |
| :---: | :---: |
| <img src="docs/assets/feishu-ccb-5min.jpg" width="320" alt="建行积存金 5 分钟上涨 0.51%，卡片附国际金价参考"> | <img src="docs/assets/feishu-international-5min.jpg" width="320" alt="国际金价 5 分钟上涨 0.53%，卡片附建行买卖价"> |

报价过期时，系统会提示延迟时长，暂停使用旧报价发送价格预警。累计涨跌提醒则以上一次成功通知的价格为基准。

| 建行报价延迟 | 国际金价 · 较上次提醒上涨 |
| :---: | :---: |
| <img src="docs/assets/feishu-quote-delay.jpg" width="320" alt="飞书提示建行报价延迟约 28 分钟，暂停使用旧报价预警"> | <img src="docs/assets/feishu-price-alert.jpg" width="320" alt="飞书提示国际金价较上次提醒上涨 1.00%，并附建行买卖价"> |

## 快速开始

安装 Python 3.10 或更高版本、`curl` 和 Git。桌面小窗需要 Tk 与图形桌面。容器使用 Python 3.12。首次使用先克隆仓库。

```bash
git clone https://github.com/wujunbiao1002/gold-monitor.git
cd gold-monitor
```

**Windows（PowerShell）**

```powershell
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
.\run.bat
```

**Linux / macOS（Bash）**

```bash
cp -n .env.example .env
./run.sh
```

脚本首次运行会创建 `.venv` 并安装依赖，后台启动后显示进程号。使用新目录时请重新创建虚拟环境。状态保存在 `data/gold_monitor.db`，运行日志位于 `logs/gold-monitor.log`。示例配置每轮等待 15 秒，保留 72 小时的报价历史。

| 操作 | Windows PowerShell | Bash |
| --- | --- | --- |
| 前台排查，按 Ctrl+C 停止 | `.\run.bat --foreground` | `./run.sh --foreground` |
| 查看进程状态 | `.\.venv\Scripts\python.exe -m app.service_control status` | `.venv/bin/python -m app.service_control status` |
| 停止后台服务 | `.\stop.bat` | `./stop.sh` |
| 重新安装依赖后启动 | `.\run.bat --reinstall` | `./run.sh --reinstall` |

修改 `.env` 后先停止再启动。停止脚本会请求服务正常退出，60 秒后仍未退出才强制停止。一个数据目录只运行一个实例。

## 配置飞书

示例默认 `FEISHU_ENABLED=false`、`DESKTOP_WIDGET_ENABLED=true`，无需申请飞书应用即可查看行情。关闭飞书后照常采集、更新小窗并保留上次通知基准与冷却时间。已有部署继续读取自己的环境变量。

需要推送时，给飞书自建应用启用机器人和发送消息权限，确保接收人或群聊可接收机器人消息。仅在本机或服务器的 `.env` 中填写以下配置。

| 配置 | 填写方式 |
| --- | --- |
| `FEISHU_ENABLED` | 改成 `true` |
| `APP_ID` 和 `APP_SECRET` | 自建应用的标识和密钥 |
| `RECEIVE_ID_TYPE` 和 `RECEIVE_ID` | 个人用 `open_id` 和相应的用户标识，群聊用 `chat_id` 和相应的群标识 |

建行首次没有基准时默认发送一次报价。设置 `SEND_ON_STARTUP=false` 可先记录基准，等达到阈值后再通知。国际金价首次只记录基准。

## 桌面置顶小窗口

在 Windows/macOS 或有 `DISPLAY` 的 Linux 桌面上运行 `run.bat` / `run.sh` 时，服务会额外打开一个置顶的无边框小窗口（默认位于屏幕右下角），显示：

- 第 1 行：`买` 积存价（左）和 `卖` 赎回价（右），单位元/克，两个价格都按今日涨跌着色（涨红跌绿）
- 第 2 行：今日涨跌幅和涨跌额（当前买入价相对昨收价，例如 `今日 +3.44%  +25.52`），右端为刷新按钮 `⟳`
- 第 3、4 行：分别显示 5 分钟、15 分钟滚动涨跌幅及涨跌额
- 第 5 行：建行报价时间（只显示时分秒）；正常运行时不显示状态，休市或异常时在时间后追加提示（`休市`、`数据未更新`、`采集失败 N 次`）

操作方式：左键拖动窗口；点击第 2 行右端的 `⟳` 立即刷新；右键菜单可立即刷新或关闭小窗口。为防止误触，关闭只能通过右键菜单。

启用国际金价（`INTL_GOLD_ENABLED=true`，默认开启）时，`⟳` 左侧多一个切换按钮，文字是要切到的页面（`国际` / `建行`），右键菜单也有对应的切换项。国际页结构相同：第 1 行 `国际 3570.76 美元/盎司`，第 2 行今日涨跌幅和涨跌额（取自接口），第 3、4 行分别显示 5 分钟、15 分钟涨跌，第 5 行国际报价时间和状态。小窗口每次启动都显示建行页。

小窗告警与飞书各自保存累计基准、方向和冷却时间，共用各市场的三条百分比阈值。小窗首次建立独立基准后，行情达到阈值时红点每 0.5 秒明灭闪烁，当前页和另一页的告警都会提示。点击红点确认当前页告警，切换到另一页时确认该页告警，全部确认后停止闪烁。关闭飞书或飞书发送失败时，小窗仍可触发告警。

Windows 小窗使用无边框直角外观，支持置顶和拖动。

小窗口是独立进程，只读取 SQLite 状态库，不请求建行接口、不发送飞书消息。主报价源 NGJS01 不返回昨收价，因此监控进程会在交易时段每 `DAILY_REFERENCE_REFRESH_SECONDS` 秒（默认 300，最小 60）从公开分时接口取一次昨收价写入状态库，供小窗口和建行飞书卡片显示今日涨跌；这一步失败只写日志，不影响监控和飞书提醒，小窗口显示 `今日 --`。关闭小窗口不影响监控；监控服务退出时小窗口会一并关闭。需要单独重新打开时执行：

```bat
.venv\Scripts\python.exe -m app.desktop_widget
```

设置 `DESKTOP_WIDGET_ENABLED=false` 可关闭此功能；`DESKTOP_WIDGET_REFRESH_SECONDS`、`DESKTOP_WIDGET_OPACITY` 分别调整刷新间隔和不透明度（默认 1.0 不透明，调低会让文字变淡）。Docker 等无图形环境会自动跳过。

## 测试与容器运行

在项目根目录使用安装了依赖的 Python 环境。测试使用本地样本和模拟通知，无需飞书凭据。

```bash
python -m pip install -r requirements.txt
python -m pytest -q
```

本地用 Docker 运行时，先按上文准备 `.env`，再在 Bash 中构建和启动。Compose 使用项目根目录下的 `.env`、`data/` 和 `logs/`，容器关闭桌面窗口，无需映射端口。

```bash
docker build -t ghcr.io/wujunbiao1002/gold-monitor:local .
IMAGE_TAG=local docker compose --project-directory . -f deploy/gold-monitor.compose.yml up -d --wait
docker logs --tail 50 gold-monitor
```

停止本地容器可执行 `IMAGE_TAG=local docker compose --project-directory . -f deploy/gold-monitor.compose.yml down`。

生产环境在设备上维护 `compose.yml` 和 `.env`。已有部署需先将 `gold-monitor` 的 `image` 改为引用 `IMAGE_TAG`。GitHub Actions 通过 SSH 更新服务，健康检查通过后只更新 `.env` 中的 `IMAGE_TAG`。详见 [部署与数据迁移](deploy/README.md)。

## 日志

日志会同时输出到控制台和 `logs/gold-monitor.log`；飞书消息与日志默认都以 `Asia/Shanghai`（中国标准时间）显示。单文件最大 10 MB，保留 7 个滚动备份；可通过 `.env` 中的 `LOG_PATH`、`LOG_TIMEZONE`、`LOG_MAX_MB`、`LOG_BACKUP_COUNT` 调整。

## 百分比告警配置

六个阈值均填写百分数，例如 `0.5` 表示 0.5%，`1` 表示 1%。原有阈值配置键已改为百分比含义，升级时请同步更新已有配置。

| 规则 | 建行配置 | 国际配置 | 默认值 |
|---|---|---|---|
| 5 分钟 | `SHORT_WINDOW_THRESHOLD` | `INTL_SHORT_WINDOW_THRESHOLD` | 0.5 |
| 15 分钟 | `LONG_WINDOW_THRESHOLD` | `INTL_LONG_WINDOW_THRESHOLD` | 1 |
| 累计 | `PRICE_CHANGE_THRESHOLD` | `INTL_THRESHOLD` | 1 |

涨跌幅按 `(现价 - 基准价) / 基准价 × 100%` 计算。滚动规则使用窗口起始价格，累计规则使用上次成功提醒价格，国际金价首次运行只记录初始基准价。上涨和下跌达到阈值均提醒，比较使用未四舍五入的百分比。飞书标题显示触发规则的百分比，正文的今日涨跌幅使用昨收价。修改配置后重启服务生效。

## 运行语义

- 建行监控时段由 `CCB_MONITOR_HOURS` 配置，默认北京时间周一 09:10 至周六 02:30（`MON 09:10-24:00;TUE-FRI 00:00-24:00;SAT 00:00-02:30`）；时段外暂停请求建行接口，清零失败计数且不发送数据源异常告警。写法见 `.env.example`，写错时服务启动失败，日志会指出错误的段；重启后生效。
- 触发规则为双向：相对上一次成功通知价累计涨跌幅达到 `PRICE_CHANGE_THRESHOLD`（默认 1%），或 5 分钟/15 分钟滚动涨跌幅分别达到 `SHORT_WINDOW_THRESHOLD`（默认 0.5%）/ `LONG_WINDOW_THRESHOLD`（默认 1%） 时发送提醒。
- 同方向提醒受 `ALERT_COOLDOWN_SECONDS` 限制；达到阈值的反向波动不受该冷却限制，会立即提醒。
- SQLite 会保留最近 `PRICE_HISTORY_RETENTION_HOURS` 小时的报价历史，用于计算滚动窗口变动。
- 建行在非交易时间返回空报价时，仅记录日志，不发送价格提醒。
- 建行接口需要旧式 TLS 重协商；Docker 内的采集 Curl 会加载专用兼容配置，且仅对该子进程生效。
- 网络与服务端暂时性错误会有限重试；飞书发送成功后才更新“上次通知价格”。
- 连续采集失败达到 `SOURCE_FAILURE_ALERT_THRESHOLD`，或建行报价超过 `QUOTE_STALE_SECONDS` 未更新时，发送橙色系统告警卡片；同类系统告警按各自冷却时间限频。
- SQLite 保存最后采集价格、最后成功通知价格、连续失败次数和通知事件，容器重启后保持阈值判断基准。
- 轮询间隔与报价源更新时间不同，重复报价不会重复触发价格提醒。

## 国际金价

国际金价取自 TradingView 公开行情接口（现货金，美元/盎司，不做汇率换算），代码按 `INTL_GOLD_SYMBOLS` 顺序尝试，默认使用网页 ICE 行情 `FX_IDC:XAUUSD`，从同一行情流读取现价和前一次收盘，计算今日涨跌；网页行情不可用时依次使用 `OANDA:XAUUSD`、`TVC:GOLD`，备用源显示自己的涨跌，不混用 ICE 昨收。它与建行是两条独立的监控线，共用 `POLL_INTERVAL_SECONDS` 和 `⟳` 立即刷新，各自捕获异常，互不影响：

- 只在 `INTL_MONITOR_HOURS` 时段内、且接口显示开盘时判断提醒；休市时保留最后报价供小窗口显示，但不写历史、不提醒。
- 提醒规则与建行相同（累计、5 分钟、15 分钟、同方向冷却），阈值单独配置：`INTL_THRESHOLD`（默认 1%）、`INTL_SHORT_WINDOW_THRESHOLD`（默认 0.5%）、`INTL_LONG_WINDOW_THRESHOLD`（默认 1%）；冷却 `INTL_COOLDOWN_SECONDS` 不填时与建行相同。
- 首次运行只记录基准价，不发提醒。基准、冷却、失败计数和价格历史都与建行分开保存。
- 飞书提醒是单独的卡片，标题如 `国际金 · 15 分钟下跌 1.02%（36.42）`；在建行交易时段内会附带建行当前买入/卖出价。建行提醒卡片也会附一行 `参考：国际 3570.76 -0.52%`（国际报价超过 10 分钟未更新时省略）。
- 连续失败达到 `INTL_FAILURE_ALERT_THRESHOLD`（不填时与建行相同）后发送 `国际金价数据源异常` 系统提醒，冷却时间同 `SOURCE_FAILURE_ALERT_COOLDOWN_SECONDS`。
- 设置 `INTL_GOLD_ENABLED=false` 可整体关闭，建行部分行为不变。

## 报价源与切换

通过 `CCB_QUOTE_SOURCES` 配置报价源优先级，使用逗号分隔：

```env
CCB_QUOTE_SOURCES=ngjs01,public_trend
```

- `ngjs01`：页面同源的实时买卖报价。服务会访问公开页面以创建匿名临时会话，Cookie 仅保存在系统临时目录，不会写入 `.env`、日志或数据库。
- `public_trend`：无需会话的公开分时行情接口，使用 `CCB_GOLD_URL` 配置地址，适合作为备用源。

主源返回无效响应、会话失效或网络请求失败时，服务会在同一轮自动尝试下一个源，并在日志中记录实际生效的报价源。可改为 `CCB_QUOTE_SOURCES=public_trend` 暂时停用 NGJS01；未知源名称会使服务在启动时失败，避免静默使用错误配置。

## 许可与数据来源

本项目代码使用 [Apache License 2.0](LICENSE)。行情来自第三方服务，可能延迟、中断或变更。使用前请确认数据源的使用条件，提醒仅供参考。

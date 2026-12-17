# 独立部署 Gold Monitor

[GitHub Actions](../.github/workflows/gold-monitor.yml) 先运行测试和配置检查。拉取请求只执行检查。推送应用、测试、依赖、容器或部署配置到 `main` 时自动运行，也可在 Actions 中选择 **Test and deploy gold-monitor**，从 `main` 手动运行。仅修改 Markdown 文档不会发布。

工作流从仓库根目录构建镜像，使用 `ghcr.io/<owner>/<repo>:<提交 SHA>` 和 `:latest` 两个标签。部署按 SHA 拉取。若原同名包拒绝新仓库写入，流水线将使用独立的 `ghcr.io/<owner>/<repo>/runtime` 包，并将实际使用的镜像和 SHA 写入服务器清单。没有设置部署私钥时跳过镜像发布和 SSH 步骤，适合只需本地使用的副本。

## 接管现有服务

1. 确认原流水线已停止发布这个服务，检查现用镜像标签、Compose 项目名、数据挂载和环境文件。备份配置与数据库，记录可回退的 SHA。
2. 若原有项目名和服务名均为 `gold-monitor`，可省略 `DEPLOY_SERVER_PATH`，脚本会从现有容器的 Compose 标签读取原工作目录，继续使用该目录里的 `.env`、`data/`、`logs/`。同一 Compose 项目可直接更新。旧实例若由脚本、systemd 或其他 Compose 项目管理，请先停掉旧实例，确认不会自动重启，再交给新项目，避免双发通知。切勿同时启动两个实例写同一 SQLite 文件。
3. 若需要移动数据，停止服务后复制整个 `data/` 目录，包括可能存在的 SQLite WAL 和 SHM 文件。确认权限及 `SQLITE_PATH` 指向原数据库，保留历史报价、上次成功通知的基准与冷却状态。
4. 在新仓库单独设置下表的 Secrets。如果希望继续使用原 GHCR 同名包，检查包设置中的 **Manage Actions access**，为这个仓库授予写权限。先验证新仓库能发布和拉取，再移除不再需要的旧授权。保留旧版本镜像供回退。

## 首次安装

服务器需要 Docker、支持 `up --wait` 的 Compose v2 或更高版本、SSH，以及可用 `sudo -n` 执行 [部署脚本](deploy.sh) 中命令的专用账户。服务只出站访问行情、飞书和镜像源，无需暴露应用端口。

在服务器准备一个独立目录，例如 `/srv/gold-monitor`。在其中创建 `data/`、`logs/` 和仅授权用户可读的 `.env`。按 [配置模板](../.env.example) 填写，保留如下容器内路径。需要推送时在服务器本地配置飞书。

```dotenv
DESKTOP_WIDGET_ENABLED=false
SQLITE_PATH=data/gold_monitor.db
LOG_PATH=logs/gold-monitor.log
```

| 新仓库的 Actions Secret | 内容 |
| --- | --- |
| `DEPLOY_SERVER_HOST` | SSH 主机名或地址 |
| `DEPLOY_SERVER_PORT` | 可选，默认 22 |
| `DEPLOY_SERVER_USER` | SSH 部署用户 |
| `DEPLOY_SERVER_SSH_SECRET_KEY` | 专用部署私钥，包含首尾行和换行 |
| `DEPLOY_SERVER_KNOWN_HOSTS` | 必须设置已通过可信渠道核实的 OpenSSH known_hosts 条目，非标准端口使用 `[host]:port` |
| `DEPLOY_SERVER_PATH` | 首次安装必填，已有同名 Compose 容器可自动识别。服务目录的绝对路径，使用字母、数字、点、下划线、短横线和斜杠 |

以上配置位于仓库 Settings → Secrets and variables → Actions → Secrets。主机信息使用 Secrets。为兼容现有配置，已核实的主机公钥也支持同名 Variable，优先使用 Secret。若缺少 `DEPLOY_SERVER_KNOWN_HOSTS`，工作流将在建立 SSH 连接前停止。非标准端口的主机名和端口必须与部署目标一致。运行时 `.env` 不上传到 GitHub。镜像读写使用工作流自带的 `GITHUB_TOKEN`，需要允许 `packages: write`。

## 验证与回退

部署脚本检查服务器 `.env`，上传 [Compose 清单](gold-monitor.compose.yml)，使用临时 Docker 登录目录，校验配置、拉取镜像并等待目标服务健康，再保存 `compose.yml`。服务名和项目名均为 `gold-monitor`。健康检查确认监控进程存在，实际报价与通知请结合监控时段和日志确认。

```bash
docker inspect --format '{{.Config.Image}} {{.State.Health.Status}}' gold-monitor
docker logs --tail 50 gold-monitor
```

如果部署失败，检查 Actions 失败步骤和当前容器状态。更新已启动但健康检查失败时需要手动回退。在服务器的服务目录中执行以下命令，替换镜像所有者和 SHA。若启用了独立包，请使用 `ghcr.io/<owner>/gold-monitor/runtime:<sha>`。私有包需先具备读取权限。

```bash
export DEPLOY_IMAGE='ghcr.io/<owner>/gold-monitor:<sha>'
docker compose -p gold-monitor -f compose.yml pull gold-monitor
docker compose -p gold-monitor -f compose.yml up -d --no-deps --wait gold-monitor
```

首次部署失败且尚无 `compose.yml` 时，可将本仓库的清单复制到服务目录并命名为 `compose.yml`。更新配置后如需重建，指定已验证的 SHA 再执行 `up`，自动部署生成的清单默认固定到上次部署的 SHA，直接下载的仓库模板默认使用原包的 `latest`。回退镜像前确认数据格式兼容。

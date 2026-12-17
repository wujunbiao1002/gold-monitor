# 独立部署 Gold Monitor

[GitHub Actions](../.github/workflows/gold-monitor.yml) 先运行测试和配置检查。拉取请求只执行检查。推送应用、测试、依赖、容器或部署配置到 `main` 时自动运行，也可在 Actions 中选择 **Test and deploy gold-monitor**，从 `main` 手动运行。仅修改 Markdown 文档不会发布。

工作流从仓库根目录构建镜像，使用 `ghcr.io/<owner>/<repo>/runtime:<提交 SHA>` 和 `:latest` 两个标签。部署按 SHA 拉取。使用独立的 `runtime` 包，避免依赖原镜像包的权限。服务器清单固定到该次发布的 SHA。没有设置部署私钥时跳过镜像发布和 SSH 步骤，适合只需本地使用的副本。

## 接管现有服务

1. 确认原流水线已停止发布这个服务，检查现用镜像标签、Compose 项目名、数据挂载和环境文件。备份配置与数据库，记录可回退的 SHA。
2. 将 `DEPLOY_SERVER_PATH` 设为原服务目录的绝对路径，工作流会使用该目录下的 `.env`、`data/`、`logs/` 和 `compose.yml`。只有两处都未配置时，脚本才从现有同名 Compose 容器的标签读取工作目录。旧实例若由脚本、systemd 或其他 Compose 项目管理，请先停掉旧实例，确认不会自动重启，再交给新项目，避免双发通知。切勿同时启动两个实例写同一 SQLite 文件。
3. 若需要移动数据，停止服务后复制整个 `data/` 目录，包括可能存在的 SQLite WAL 和 SHM 文件。确认权限及 `SQLITE_PATH` 指向原数据库，保留历史报价、上次成功通知的基准与冷却状态。
4. 在新仓库按下表配置部署参数。若无法发布镜像，检查 `runtime` 包设置中的 **Manage Actions access**，确认当前仓库有写权限。先验证新仓库能发布和拉取，再移除不再需要的旧授权。保留旧版本镜像供回退。

## 首次安装

服务器需要 Docker、支持 `up --wait` 的 Compose v2 或更高版本、SSH，以及可用 `sudo -n` 执行 [部署脚本](deploy.sh) 中命令的专用账户。服务只出站访问行情、飞书和镜像源，无需暴露应用端口。

在服务器准备一个独立目录，例如 `/srv/gold-monitor`。在其中创建 `data/`、`logs/` 和仅授权用户可读的 `.env`。按 [配置模板](../.env.example) 填写，保留如下容器内路径。需要推送时在服务器本地配置飞书。

```dotenv
DESKTOP_WIDGET_ENABLED=false
SQLITE_PATH=data/gold_monitor.db
LOG_PATH=logs/gold-monitor.log
```

在新仓库 Settings → Secrets and variables → Actions 中配置下表。六项配置均支持 Repository secrets 和 Repository variables，同名 Secret 为空或缺失时才读取 Variable。请将真实部署私钥保存在 Secrets 中。Variables 缺少 Secret 的保密和日志遮蔽保护，其他工作流也可能读取它们。

| 配置项 | GitHub 存放位置 | 内容 |
| --- | --- | --- |
| `DEPLOY_SERVER_HOST` | Variables 或 Secrets | SSH 主机名或地址，省略协议和端口 |
| `DEPLOY_SERVER_PORT` | Variables 或 Secrets | 可选，默认 22 |
| `DEPLOY_SERVER_USER` | Variables 或 Secrets | SSH 部署用户 |
| `DEPLOY_SERVER_SSH_SECRET_KEY` | 推荐 Secrets，兼容同名 Variable | 完整的多行部署私钥，保留首尾行和换行。两处都为空时仅执行检查，跳过镜像发布和 SSH 部署 |
| `DEPLOY_SERVER_KNOWN_HOSTS` | 推荐 Secrets，兼容同名 Variable | 已核实的服务器主机公钥（.pub）或 OpenSSH known_hosts 条目 |
| `DEPLOY_SERVER_PATH` | Secrets 或 Variables | 首次安装必填。填写包含 `.env` 的服务目录绝对路径，可用字母、数字、点、下划线、短横线和斜杠。配置的路径无效或 `.env` 不可读时停止部署 |

通过可信的服务器控制台读取 `/etc/ssh/ssh_host_ed25519_key.pub`，将以 `ssh-ed25519` 开头的完整一行直接粘贴到 `DEPLOY_SERVER_KNOWN_HOSTS`。工作流会用 `DEPLOY_SERVER_HOST` 和 `DEPLOY_SERVER_PORT` 补齐地址，忽略行末注释。请使用服务器主机公钥，保管好服务器私钥。

如果已有完整的 known_hosts 条目，也可原样填写与目标主机和端口匹配的那一行。

```text
host.example.org ssh-ed25519 <主机公钥内容>
[host.example.org]:2222 ssh-ed25519 <主机公钥内容>
```

第一行适用于默认端口 22，第二行适用于自定义端口 2222。缺少主机公钥或校验失败时，SSH 更新会停止。仓库 Variables 可以被其他工作流引用，需保密的主机信息请放在 Secrets。当前工作流通过 [可复用部署任务](../.github/workflows/deploy.yml) 的 Secrets 接口传入 SSH 配置，部署任务仅申请仓库与镜像读取权限。运行时 `.env` 保存在服务器。发布镜像的任务使用内置 `GITHUB_TOKEN`，需要允许 `packages: write`。

## 验证与回退

部署脚本检查服务器 `.env`，上传 [Compose 清单](gold-monitor.compose.yml)，使用临时 Docker 登录目录，校验配置、拉取镜像并等待目标服务健康，再保存 `compose.yml`。服务名和项目名均为 `gold-monitor`。健康检查确认监控进程存在，实际报价与通知请结合监控时段和日志确认。

```bash
docker inspect --format '{{.Config.Image}} {{.State.Health.Status}}' gold-monitor
docker logs --tail 50 gold-monitor
```

如果部署失败，检查 Actions 失败步骤和当前容器状态。更新已启动但健康检查失败时需要手动回退。在服务器的服务目录中执行以下命令，替换镜像所有者和 SHA。如需回退到迁移前的镜像，使用旧包名和迁移前记录的 SHA。私有包需先具备读取权限。

```bash
export DEPLOY_IMAGE='ghcr.io/<owner>/gold-monitor/runtime:<sha>'
docker compose -p gold-monitor -f compose.yml pull gold-monitor
docker compose -p gold-monitor -f compose.yml up -d --no-deps --wait gold-monitor
```

首次部署失败且尚无 `compose.yml` 时，可将本仓库的清单复制到服务目录并命名为 `compose.yml`。更新配置后如需重建，指定已验证的 SHA 再执行 `up`，自动部署生成的清单默认固定到上次部署的 SHA，直接下载的仓库模板默认使用独立包的 `latest`。回退镜像前确认数据格式兼容。

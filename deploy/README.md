# 独立部署 Gold Monitor

[GitHub Actions](../.github/workflows/gold-monitor.yml) 先运行测试和配置检查。拉取请求只执行检查。推送应用、测试、依赖、镜像构建文件、部署脚本或工作流到 `main` 时自动运行，也可在 Actions 中选择 **Test and deploy gold-monitor**，从 `main` 手动运行。仅修改 Markdown 文档或 [Compose 模板](gold-monitor.compose.yml) 不会发布。

工作流从仓库根目录构建镜像，发布到 `ghcr.io/<owner>/gold-monitor`，同时推送提交 SHA 和 `latest` 两个标签。未设置部署私钥时，工作流只执行检查。

## 设备上的 Compose 配置

在服务目录自行维护 `compose.yml` 和 `.env`。自动部署要求两个文件都已存在。工作流通过 SSH 在设备上运行部署脚本，临时使用本次提交的完整 SHA 拉取并启动 `gold-monitor`。健康检查通过后只把这个 SHA 写入 `.env` 的 `IMAGE_TAG`，保留其他配置和原有 `compose.yml`。

**已有部署请在下次发布前**用 `docker inspect --format '{{.Config.Image}}' gold-monitor` 记录当前镜像。备份配置后，在 `compose.yml` 的 `services.gold-monitor` 下修改 `image`。如果用 `env_file` 加载了 `.env`，请同时在原有的 `environment` 中加上下面的 `IMAGE_TAG`，保留桌面组件等其他设置，让容器内的版本号与本次镜像一致。若由其他 GitHub 账户或组织发布，将 `wujunbiao1002` 替换为实际包所有者的小写名称。

```yaml
image: ghcr.io/wujunbiao1002/gold-monitor:${IMAGE_TAG:?IMAGE_TAG is required}
environment:
  IMAGE_TAG: "${IMAGE_TAG}"
```

若要在下次自动发布前手动运行 Compose，在 `.env` 中写入 `IMAGE_TAG=<当前标签>`，只填冒号后的标签。首次自动部署可省略此项，部署成功后脚本会补上。之后手动重建时 Compose 会读取已保存的版本。

## 接管现有服务

1. 确认原流水线已停止发布这个服务，检查现用镜像标签、Compose 项目名、数据挂载和环境文件。备份配置与数据库，记录可回退的 SHA。
2. 将 `DEPLOY_SERVER_PATH` 设为原服务目录的绝对路径，工作流会使用该目录下的 `.env`、`data/`、`logs/` 和 `compose.yml`。只有两处都未配置时，脚本才从现有同名 Compose 容器的标签读取工作目录。旧实例若由脚本、systemd 或其他 Compose 项目管理，请先停掉旧实例，确认不会自动重启，再交给新项目，避免双发通知。切勿同时启动两个实例写同一 SQLite 文件。
3. 若需要移动数据，停止服务后复制整个 `data/` 目录，包括可能存在的 SQLite WAL 和 SHM 文件。确认权限及 `SQLITE_PATH` 指向原数据库，保留历史报价、上次成功通知的基准与冷却状态。
4. 在新仓库按下表配置部署参数。如果已有同名镜像包，检查 `gold-monitor` 包设置中的 **Manage Actions access**，确认当前仓库有写权限。先验证新仓库能发布和拉取，再移除不再需要的旧授权。保留旧版本镜像供回退。

## 首次安装

Linux 设备需要 Python 3.6 或更高版本（仅用标准库）、Docker、支持 `up --wait` 的 Compose v2 或更高版本、SSH，以及可用 `sudo -n` 执行[部署脚本](deploy.sh)中命令的专用账户，包括通过 `sudo -n python3` 执行[更新脚本](update_service.py)。`.env` 使用普通文件，避免在发布过程中同时编辑。服务只出站访问行情、飞书和镜像源，无需暴露应用端口。

在服务器准备一个独立目录，例如 `/srv/gold-monitor`。将 [Compose 模板](gold-monitor.compose.yml) 复制到这个目录并命名为 `compose.yml`，按需调整镜像所有者和挂载。创建同级的 `data/`、`logs/` 和仅授权用户可读的 `.env`。按 [配置模板](../.env.example) 填写，保留如下容器内路径。需要推送时在服务器本地配置飞书。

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
| `DEPLOY_SERVER_PATH` | Secrets 或 Variables | 首次安装必填。填写包含 `.env` 和 `compose.yml` 的服务目录绝对路径，可用字母、数字、点、下划线、短横线和斜杠。配置的路径无效或文件不可读时停止部署 |

通过可信的服务器控制台读取 `/etc/ssh/ssh_host_ed25519_key.pub`，将以 `ssh-ed25519` 开头的完整一行直接粘贴到 `DEPLOY_SERVER_KNOWN_HOSTS`。工作流会用 `DEPLOY_SERVER_HOST` 和 `DEPLOY_SERVER_PORT` 补齐地址，忽略行末注释。请使用服务器主机公钥，保管好服务器私钥。

如果已有完整的 known_hosts 条目，也可原样填写与目标主机和端口匹配的那一行。

```text
host.example.org ssh-ed25519 <主机公钥内容>
[host.example.org]:2222 ssh-ed25519 <主机公钥内容>
```

第一行适用于默认端口 22，第二行适用于自定义端口 2222。缺少主机公钥或校验失败时，SSH 更新会停止。仓库 Variables 可以被其他工作流引用，需保密的主机信息请放在 Secrets。当前工作流通过 [可复用部署任务](../.github/workflows/deploy.yml) 的 Secrets 接口传入 SSH 配置，部署任务仅申请仓库与镜像读取权限。运行时 `.env` 保存在服务器。发布镜像的任务使用内置 `GITHUB_TOKEN`，需要允许 `packages: write`。

## 验证与回退

部署脚本使用临时 Docker 登录目录，校验设备上的配置、拉取镜像并等待目标服务健康。服务名和项目名均为 `gold-monitor`。请在设备的 `compose.yml` 中保留模板的 `healthcheck`。健康检查确认监控进程存在，实际报价与通知请结合监控时段和日志确认。

```bash
docker inspect --format '{{.Config.Image}} {{.State.Health.Status}}' gold-monitor
docker logs --tail 50 gold-monitor
```

拉取、启动或健康检查失败时，`.env` 会保留原值，但容器可能已切换。检查 Actions 失败步骤和当前容器状态。需要回退时，确认数据格式与目标版本兼容，并将服务目录 `.env` 中的 `IMAGE_TAG` 设为已验证的旧 SHA。如果该值已是目标版本，直接在服务目录中执行以下命令即可。若回退到迁移前的旧包，还需在 `compose.yml` 中恢复旧包名。私有包需先具备读取权限。

```bash
unset IMAGE_TAG
docker compose -p gold-monitor -f compose.yml pull gold-monitor
docker compose -p gold-monitor -f compose.yml up -d --no-deps --wait gold-monitor
docker inspect --format '{{.Config.Image}} {{.State.Health.Status}}' gold-monitor
```

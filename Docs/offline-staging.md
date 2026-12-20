# 隔离预发联调：只用合成支付

这份 Docker Compose 配置模拟预发进程拓扑，但**不是正式部署配置**。必须显式选 `staging` profile；应用内部固定 `APP_ENV=test`、`MOCK_MODE=1`，因为本项目的 `APP_ENV=staging` 代表已配置真实服务的预发环境。不要把本配置改成公网入口，也不要用真实顾客、正式账单、商户号、证书或真实密钥。

## 启动与确认

需要 Docker Engine 28+ 和支持 profiles、依赖健康条件的 Compose v2。镜像构建可能需要从镜像及 Python 包仓库获取依赖。API、数据库和任务进程只连接内部网络。另有一个不加载密钥的非特权静态中继，唯一同时连接入口网络的容器，只转发至内部 API。数据库与应用均不直接发布端口，只有中继发布至本机 `127.0.0.1:8765`（可改端口，不能改绑定地址）。不要加对外代理，不要用旧版本引擎在共享网络测试。

在仓库外的权限受控目录创建四个**本轮专用**文件，从秘密管理器注入内容，并将以下变量设置为本机绝对**路径**（不是值）：

| 路径变量 | 单行文件内容 |
| --- | --- |
| `HOPE_STAGING_DB_PASSWORD_FILE` | 独立随机 PostgreSQL 演练口令，至少 24 字符 |
| `HOPE_STAGING_ADMIN_PASSWORD_FILE` | 独立随机运营台演练口令，至少 24 字符 |
| `HOPE_STAGING_APP_SECRET_FILE` | 独立随机会话密钥，至少 32 字符 |
| `HOPE_STAGING_FIELD_KEYS_FILE` | `stage=` 后接随机 32 字节的 base64url 编码；只用于本演练数据 |

不要在仓库、终端历史、Compose 环境值或截图公开这些内容。Compose 的本地文件 secret 由 Docker 挂载，运行 UID 10001 及 PostgreSQL 容器必须能读取挂载内容；Linux 上保留受控的宿主机目录（例如仅所有者可遍历），按环境授权容器读取挂载文件，不要开放目录访问。若启用 rootless 或用户映射，须实际验证映射的 UID 可读。现有本地卷内 PostgreSQL 口令不随文件自动轮换。

在仓库根目录：

```sh
docker compose -f deploy/compose.staging.yaml --profile staging config --quiet
docker compose -f deploy/compose.staging.yaml --profile staging up -d --build
docker compose -f deploy/compose.staging.yaml --profile staging ps -a
curl --fail http://127.0.0.1:8765/readyz
docker compose -f deploy/compose.staging.yaml --profile staging exec api python -m app.hope.staging smoke
```

预期 `migrate` 退出码为 0，其他长驻服务为 healthy，`/readyz` 返回 `{"ready":true,"mode":"synthetic"}`，冒烟通过管理会话启闭、模拟客户、确认支付与单次发席。可另外在同一机器访问 `/h5` 和 `/admin` 按现有 H5 指南走界面。冒烟会留下本轮合成订单，不会调用、模拟成真实出款或发短信，不使用现有数据库 URL。报表每 60 秒检查一次北京时间到点的复核（10:00 之前 `NOT_DUE` 为正常），预警每 10 秒观察一次；它们只读交易事实并写本地复核元数据，不接入官方账单拉取、退款、分账、短信或其它外发。

## 一键 Compose 冒烟

GitHub Actions 的 **Offline staging Compose smoke** 仅在同仓库 Pull Request 的 GitHub 托管 Linux 运行器运行，无仓库密钥、令牌持久化、部署权限或测试工件。也可由普通 Docker 用户在装有 Node、Playwright 和 Chromium 的 Linux 主机运行：

```sh
# 若 Chromium 不在 Playwright 默认位置，按本机路径设置：
HOPE_CHROMIUM_EXECUTABLE=/path/to/chromium deploy/staging-smoke
```

脚本生成随机项目名、全新命名卷和私有临时秘密文件，不接受既有项目、库地址或正式凭证。检查全部容器健康、迁移完成、真实运行时网络和主机回环就绪；通过浏览器禁止外域请求并重放模拟支付，最后核对恰好两笔合成订单、两个体验及八个名额。仅清理该次随机项目与其挂载卷；失败时也尝试清理，不输出私密内容或容器全量日志。若运行器被强制终止或守护进程失联，在本机只清理能确定属于本次的 `hope-ci-` 项目，不使用全局清理命令。跑过原生进程不等于该工作流已运行，实际结果以 Actions 对应提交为准。

## 迁移和回滚边界

- `db` 健康后，只启动一次 `migrate`。它在执行任何 DDL 前核对 PostgreSQL 18、专用库名、角色及固定的模拟身份域。缺身份域的非空库不视为新库，也不会自动补写身份域。API、业务任务、账单复核和预警均依赖其成功退出，并各自检查本镜像迁移列表；不会静默变更结构。API 的 `/readyz` 重新核对迁移状态。后台健康探针验证近期有成功轮次，不等同于业务积压已清零。
- 带卷升级先停止 `relay api worker bills-local alerts-local`，做本地合成库备份及恢复核验，再构建新镜像并先跑匹配的迁移。迁移失败保持业务停止；不要改迁移记录、回滚单个服务、或把旧程序强行连上新结构。回滚应恢复匹配的镜像、数据库备份和密钥，再跑 `migrate` 与冒烟；通用边界见[升级手册](upgrade-runbook.md)。
- `docker compose -f deploy/compose.staging.yaml --profile staging down` 默认保留命名卷。销毁仅含合成数据的卷须单独确认，不把删除存储写成常规重启步骤。不要共享真实卷或从生产复制内容到本拓扑。
- 容器运行仍需上述实测。没有容器引擎时可用本机 PostgreSQL 18 创建专用 `hope_stage_test`、角色 `hope_stage`（监听 127.0.0.1，独立口令），四个文件使用与表格相同的文件名 `db_password`、`admin_password`、`app_secret`、`field_encryption_keys`。设置 `HOPE_STAGING_SECRET_DIR` 指向外部目录，并设置 `HOPE_SKIP_DOTENV=1 HOPE_STAGING_OFFLINE=1 APP_ENV=test MOCK_MODE=1 WX_CHANNEL=h5 SMS_PROVIDER=mock HOPE_STAGING_DB_HOST=127.0.0.1 HOPE_STAGING_HTTP_PORT=8000`，非默认数据库端口用 `HOPE_STAGING_DB_PORT`；在 `backend` 依次运行 `python -m app.hope.staging migrate`，在各进程运行 `api`（不加 `--container`）、`worker`、`bills-local`、`alerts-local`，再运行 `smoke`。不使用默认公开监听的旧启动命令，也不要把现有商户环境变量传入该运行。仅需本地验证一个轮次时，后台服务支持 `--once`，此模式不生成存活探针文件。
- **仍需正式验收：** 真实微信及短信供应商、托管备份和故障切换、同规格压测、真实支付和分账时延。本拓扑不授予启用收费的许可。

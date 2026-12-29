# 真实联调发布包：默认不启动

这是 Linux 上、由**同机 TLS 反代**访问的候选发布方案。容器默认只跑本机配置预检；即使配置齐全也不打开端口、不连接数据库或供应商。合成演练继续用 [离线 Compose](offline-staging.md)，不要改成真实配置。旧的直接 ASGI 和直接 worker 命令只用于合成环境。真实账户、域名权限、密钥和验收顺序见[联调清单](live-integration-checklist.md)。

## 不需要真实密钥就可以做

1. 构建评审过的代码与依赖：`docker build -t hope-reviewed:local backend`（只需访问公开软件仓库）。记录镜像摘要与提交，发布时不能用另一个未核对版本。镜像由固定 UID/GID `10001:10001` 运行。
2. 断网容器检查冷启动：`docker run --rm --network none hope-reviewed:local`。缺配置应只输出固定配置名和状态并返回 2；不读取 PEM、不向外发请求。Compose 模板可用空的私有测试 env 文件与临时材料目录运行 `docker compose -f deploy/compose.live.yaml --profile '*' config --quiet`，不要展开或转发带实际环境的配置。
3. 先用 [合成 Compose 冒烟](offline-staging.md) 和 [本地备份恢复](local-recovery-rehearsal.md) 复核迁移、健康与代理入口。日志应不含请求原链接、query、cookie、签名和请求体；DeepSeek、微信支付和腾讯云短信都不应被联系。不得把本机回环通过当成公网或真实商户签收。

## 确认预发基础设施后才注入

- 选定独立预发主机、域名、到期告警与 TLS 证书；要求该主机为预发独占、没有不受信任的同机进程，并且只有受控 TLS 反代访问应用的 `127.0.0.1:8000`，不将其直接公开，也不要为了公网访问改成绑定 `0.0.0.0`。Compose 使用 Linux host 网络只是为了共享同机回环，并不等于有 egress 防火墙：部署者须另外限制访问，只向必要微信、腾讯、DeepSeek、内部 DB 开放；反代覆盖可信的 `X-Forwarded-Proto` 值，不转发客户端伪造的头，确认 OAuth/cookies、Webhook 原始请求与安全日志。运营入口另用 VPN 或访问控制保护。不从起源机上直接开放应用端口。
- 创建独立 PostgreSQL 18 主库、TLS `verify-full`、可恢复备份。三份环境分别注入 DSN：迁移账号允许管理专库的 `public` 对象；API 与 worker 分别用专用非 DDL 账号。三份环境设相同的非秘密 `HOPE_LIVE_DB_ROLE_PREFIX`（如 `hope_stage`）；三条 DSN 分别使用它加 `_migrate`、`_api`、`_worker` 之后的角色名。发布入口核对数据库实际角色，串用 DSN 直接禁止。三者都不能是超级用户（也不能有 CREATEROLE / CREATEDB）。在真实迁移前给应用/worker 准备 `public` 的 USAGE；迁移账号给所创建的业务表与序列赋必要 DML/USAGE，同时对现有表和未来表配置。运行账号只需读迁移记录和身份域，不授予修改权；不要把数据库 owner 或迁移账号交给长期进程。按实际账号与权限验证，不只是把三个文件起不同名字。
- Compose 的五个路径变量指向仓库外：`HOPE_RELEASE_MATERIAL_DIR`（挂载 `/run/hope`，只读放 API 私钥／公钥和数据库 CA）；`HOPE_RELEASE_CERT_CACHE_DIR`（挂载 `/run/hope-platform`，仅平台证书模式须可由运行身份写入）；`HOPE_RUNTIME_API_ENV_FILE`、`HOPE_RUNTIME_WORKER_ENV_FILE`、`HOPE_RUNTIME_MIGRATION_ENV_FILE` 为**三份**权限受控的 env 文件；另用 `HOPE_RELEASE_IMAGE` 选已核对镜像。源文件只允许受管运维账号读取；Docker 管理者可读容器配置，权限必须等同密钥管理员。保密 env 文件不可写进 Git、Actions、浏览器构建参数、公开挂载或截图；不要在终端直接粘贴值。DSN 特殊字符需合规编码。服务之间值不要抄错；业务 realm 必须相同，独立测试与正式库不串值。

## 手动分阶段上电

在私有主机设置变量后，先运行同一部署上下文内的 `app.hope.release check`。预检只看结构；`LOCAL_STRUCTURE: OK` 不会验证密钥真伪、证书有效期、目标归属、商户权限或供应商可达性。以下门控变量只让程序按明确步骤执行，不代替运营审批；未批准时不要设置。

| 阶段 | 入口 | 允许做什么 |
|---|---|---|
| 1. 配置 | 镜像默认命令 `python -m app.hope.release check` | 不读密钥文件正文、不连 DB、不初始化支付。 |
| 2. 数据库检查 | 同一容器覆盖命令 `python -m app.hope.release database`，由运行身份单设 `HOPE_LIVE_ALLOW_DB_CHECK=1`；检查 Worker 时另外设 `HOPE_LIVE_DB_CHECK_ROLE=worker` | 只在数据库内确认角色、版本、迁移清单和身份域，无出口供应商。不能用于初始化空库。 |
| 3. 迁移 | 单独 `migrate` 服务，临时设 `HOPE_LIVE_ALLOW_MIGRATE=1` | 仅在确认专库、进入维护窗且现有实例已停写时执行；拒绝无身份域的非空库或较新/不连续的 schema。旧 AAD 另按[升级手册](upgrade-runbook.md) 正式转换和复核，不能看 SQL 过了就恢复进程。 |
| 4. API | 单独 `api` 服务，设 `HOPE_LIVE_ALLOW_API=1` | 迁移齐全才启动，不跑迁移；默认仅回环监听。**API 上电不是无外发：**真实请求可接触 OAuth、支付下单、AI 或短信服务，即使 worker 未开。先由测试方授权并在反代限制测试方，真正的零外发只跑默认预检。初始化支付 SDK 在平台证书模式可能联网，真实阶段才允许。未完成验收前不开放公开顾客入口。 |
| 5. 外发任务 | 单独 `worker` 服务，设 `HOPE_LIVE_ALLOW_WORKER=1` | 与 API 分开，迁移齐全才启动；可以产生渠道调用或动作。未核实恢复后的在途款、退款、短信和支付许可前不启用。官方自动取账、告警值班和托管恢复仍按部署验收另启。 |

实时网关、真实微信、支付通知、短信、账单、TLS、主备切换和实付退款仍须正式验证。若没有已核对的主机/域名/数据库，只能交付可配置的包和离线证据，不能说「只填 Key 就能在生产收款」。

清理任务按所属订单核对记录范围。运行任务的数据库角色需要对 `orders` 表的 `id`、`product_version` 两列有读取权限，发布前会逐列核对。

期限字段权限随迁移 0054 同步检查。API 需读取和写入 `experiences.claim_write_days`（SELECT、INSERT），读取及更新 `seats.write_deadline_at`。Worker 需读取 `seats.id`、`experience_id`、`write_deadline_at` 并具备 `updated_at` 更新权限用于行锁。清理失败时按订单告警。按体验重试时可用 `seat_id` 指定个人任务，未指定时优先处理一条到期失败任务，重复执行前重新核对剩余任务。

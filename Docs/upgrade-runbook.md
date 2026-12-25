# HOPE V1 历史数据库升级与退款待核

本页是实施手册，不修改产品规则。新库按待发布镜像内 `backend/migrations/` 的全量有序清单建表（含结账归属 `0029`、愿望对话 `0030`、账单证据 `0031` 与预下单快照 `0032`）；已经应用早期 `0001` 的 HOPE PostgreSQL 库必须同时完成 SQL 升级和字段密文迁移。旧 SQLite 交易演示库不能直接导入或改身份域后运行 HOPE。

## 新旧订单并存

这是[新版技术设计](technical-design.md#订单规则版本)的切换与回退验收条件。以下目标不代表现有迁移脚本已支持新版，不能用已有迁移编号推断新版已经启用。

1. **切换前留存原始依据。** 按已付、待核、未付在途、已关闭分别清点。记录原订单确认时的产品版本、人数、实付证据、原截止与开封日、身份、邀请与收件权、AI 使用次数、提醒同意及财务归属。只保存必要的核验标识和计数，不在报告中复制私密正文。核对总量与各状态合计，证据不足的项目列为待核，不能按新规则回填。
2. **按订单处理。** 旧单保留原有日期、有效权益和已绑定身份。原收银台未结束、支付通知延迟或旧客户端重进时，仍按已建订单处理。未建单的旧报价重新确认。API、后台任务、H5 和报表须对同一订单选用同一版本。原交易和摊主激活流程不因取消顾客代写而变化。
3. **隔离恢复核对。** 新单保留实付后 72 小时和固定周年日。逐笔核对待领、已领、撤回重制、未封失效、朋友联合封存、买家仅有回赠，以及待发送与已退订的提醒。对照切换前后总数、金额、已生效配对与双方可读集合。每对恰好两条有效来信。保护已核准的独立删除结果，不能用备份重新授予已失效权限。
4. **回退。** 已产生新版订单时，不将其交给只识别旧规则的程序，不用旧快照覆盖已确认事实。暂停受影响的新写入，保留在途证据，逐个版本核对订单和外部任务，再恢复支持相应版本的服务。下文的历史字段映射仅用于已有数据。

## 离线升级：停写 → 备份 → SQL → 密文 → 校验 → 恢复

1. 进入维护期，停止所有 HOPE API、Worker、短信发送进程、定时任务和其他数据库写入方。保留旧实例配置、旧版代码和全部历史加密密钥；不要改变 AppID、商户号或 mock/live 身份域。
2. 对目标库执行 `pg_dump --format=custom`，保存部署配置与加密密钥到独立的受控密钥存储，核对备份可恢复。不要把备份、密钥或生产 `.env` 提交到 Git。
3. 使用新版本、原身份域配置和指向原库的 `DATABASE_URL`，从 `backend/` 执行：

   ```sh
   .venv/bin/python -m app.hope.crypto_migrate --writers-stopped
   .venv/bin/python -m app.hope.crypto_migrate --writers-stopped --verify-only
   ```

   第一条在迁移锁下先应用尚未执行的 SQL，再在一个事务中迁移密文。第二条仅在已应用待发布镜像内所有 SQL 迁移的数据库中执行只读校验，不运行迁移、不初始化身份域或写记录；发现缺少 SQL 迁移即停止，待迁移密文计数必须全部为 0。正式部署先走发布门禁，再使用此检查。程序不向供应商发送请求。
4. SQL 约束针对历史行立即验证。如果价格、购买人、席位模式、归属或已成功退款金额不一致，升级会原子回滚并报错。不要删除历史行或绕过约束；由负责人核对原始证据、修正真正的数据问题后重试。未知密钥、未知 AAD、损坏密文或 CAS 冲突也会回滚本次密文事务，禁止在错误状态下恢复服务。
5. 在隔离恢复库中，用合成或经过授权的样本复测原微信找回、AI 草稿封存、已封愿望、分享约定、便笺、礼物、重答与结局。确认旧 `options_json`、`metadata_json`、`buyer_private_memo` 的明文副本已清空，并复测删除与退订记录。校验通过后恢复 API，核清外部在途单后再恢复外发 Worker。
6. 如需回滚，保持停写，恢复匹配的数据库备份、代码及密钥；不要仅回退代码读取新 AAD。恢复备份须重放备份后已确认的删除、撤回和退订，不得恢复已删除正文或重发已取消短信。

迁移工具会短时获取私密资源表写入屏障，并对每个更新字段检查原值；即使误留写入进程，也不会静默覆盖新稿或重新写入刚删除的内容。锁等待超过 5 秒失败，应查清写入方后重试；此保护不能替代停写和备份。

## 结账归属、愿望对话、报表与连接池

- 保留历史编号 `0016`–`0018` 和 `0025` 为空；升级检查的是镜像中已打包迁移文件的顺序前缀。不要回填空位或改写历史文件，新迁移只能在末尾增加。
- `0029` 记录非秘密的结账推广资格 ID；既有能确定归属的订单沿用原资格，不重写佣金、不重发渠道请求。旧摊主自购订单无法确定原具体扫码资格时，通过原单号查回，不用同一个结账键默认为任意新资格。保持停写、备份、版本一致，锁等待超过 5 秒应检查仍在写入的进程，不强行上线。
- `0030_wish_open_guidance.sql` 将追问次数约束改为非负。不要改写或跳过 `0029`。先完成迁移，再同步发布 API 与 H5。在隔离恢复库确认旧试写仍能继续、第五问可保存和重进、旧封存与费用记录不变。已有超过四问的数据时，不能直接恢复旧上限。详见[试写与换题](ai-and-reminder-guardrails.md#试写与换题)。
- `0031_unfreeze_bill_proof.sql` 在分账意图中保留渠道核验取得的商户解冻凭证；旧行的默认空对象不是证据，不从原到账、布尔已解冻或账单行猜测，不事后回填佣金。无足够证据的账单仍待人工核对。
- `0032_frozen_prepay_contract.sql` 为新预下单留存不含密钥的原请求指纹，用于限定同号同参重试，不反推历史 AppID、回调或渠道参数。旧行此字段为空，仅查证，不能据此重发或创建替代订单。旧镜像不会写这两类新证据；同批迁移/API/Worker 一致发布，停写、保存备份并对在途单人工核对，按上文恢复流程回滚。
- 正式业务连接新增借出存活检查及会话级 SQL、锁等待、闲事务上限（60/10/60 秒）；执行写入迁移的独立进程不沿用业务限时；只读校验连接仍有上述限时，大库若超时应先在隔离恢复库调整和演练，不可把失败的核验当作已通过。仍须评估 API、通知、Worker 的连接预算与复用，实地演练切主、未完成交易和连接耗尽，不把借出活性检查当作主备路由校验。
- 核对运营资金流水、推广成交统计和摊主明细：确认的款仍留在资金流水，未履约待核款和自购不计推广成交；分前全退仍可追溯原成交。运营漏斗的开封相关计数与累计使用报告共用同一披露规则。

## 0033–0036：角色权限和会话预算清理

- 完成备份、一致版本及停写后由专用迁移角色运行。`0036` 增加 `starts_at` 索引供 Worker 分批删除旧预算；锁获取超过 5 秒整笔失败。不要修改已登记迁移、临时给运行角色建表权限或吞掉冲突索引。
- 检查实际运行角色，而非管理角色：API 对 `gift_claim_confirmation_windows`、`hope_h5_sessions`、`hope_high_cost_windows` 须有 `SELECT/INSERT/UPDATE`，另对 `hope_h5_sessions` 需 `DELETE` 供登出及彻底删除；Worker 对 `oauth_nonces`、`hope_h5_sessions`、`hope_high_cost_windows` 均须有 `SELECT/DELETE`。清理需要并发安全的 `FOR UPDATE SKIP LOCKED`，因此前两表分别授予 `UPDATE (expires_at)`，最后一表授予 `UPDATE (starts_at)`，不必对整表授予 `UPDATE`。检查旧库的默认授权是否覆盖新增表；缺少时由库主按上述最小范围补授，不向普通运行角色授予表所有权。
- 迁移结束后，用 API 和 Worker 各自直接登录的最小权限连接（不能用管理员连接后 `SET ROLE` 代替）和对应的 `HOPE_LIVE_DB_CHECK_ROLE=api` / `worker` 调用发布 `database` 预检。任何 `BLOCKED` 均停止上线。在隔离恢复库验证正常授权通过、撤去一种所需权限会失败，再验证 API 登录/撤销、Worker 完整三表首轮清理、领取模拟任务和可选巡检，不向真实商户或短信接口发请求。
- 如显式选择 `alerts` Compose profile，还须同一受控 Worker 环境设置 `HOPE_LIVE_ALLOW_ALERTS=1`，它只扫描本地事实，不发支付或短信；不默认启动。保留既有 Worker 实际登录与环境文件；用 `HOPE_LIVE_DB_CHECK_ROLE=alerts` 单独核对巡检合同。启动前检查 [ALERT_SCAN_COLUMNS](../backend/app/hope/alerts_permissions.py) 列级最小授权与 `hope_financial_watch_id_seq` 的 `USAGE`：只查所列业务事实，只写 `hope_watch_scans` 和 `hope_financial_watch` 的巡检字段；不因启用它额外授予客户数据、账单表或 Worker 清理权限。既有 Worker 写入/清理授权独立检查，不启动巡检的环境无新增授权要求。隔离库须实际运行一轮、证实预警落库与缺少所需权限时拒绝启动，再申请正式启用。资金任务独立轮询，短信同时最多处理 1 项，停止时不再启动新项。

## 完整字段 AAD 矩阵

| 资源 / 字段 | 早期 AAD | 新 AAD |
| --- | --- | --- |
| 摊主手机号 / 姓名 | `dist:{openid}:phone/name` | 不变；本来就按字段区分，迁移时校验 |
| 席位购买人备注 | 明文或 `seat_memo:{seat_id}:{buyer_id}` | `seats:{seat_id}:{buyer_id}:memo`；清空旧明文 |
| 草稿原话、正文、分析、候选、slots | `draft:{seat_id}` | `wish_drafts:{seat_id}:{original_input/current_wish/ai_analysis/ai_candidate/slots}` |
| AI 内容、选项、元数据 | `aiturn:{seat_id}:{step}`、`aiturn_opt:{seat_id}:{step}`、`aiturn_meta:{seat_id}:{request_id}`，或旧 JSON 明文 | `ai_turns:{seat_id}:{step}:content/options`、`ai_turns:{seat_id}:{request_id}:meta`；清空全部旧 JSON 副本 |
| 封存原话、问答、分析、回看题、旧答、正文 | `seal:{seat_id}:{owner_id}` | `sealed_wishes:{seat_id}:{owner_id}:{original_input/qa_history/ai_analysis/revisit_q/revisit_a/final_wish}` |
| 代写礼物正文 | `gift:{experience_id}:{seat_id}` | `gifted_wishes:{experience_id}:{seat_id}:body` |
| 已绑定 / 待领取便笺 | `note:{experience_id}:{sender_id}:{recipient_id}` / `note_inv:{invite_id}` | `sealed_notes:{experience_id}:{sender_id}:{recipient_id}:body` / `sealed_notes:inv:{invite_id}:body` |
| 分享句 / 回应 | `share:{seat_id}:{target_id}:{version}` / `sresp:{share_id}:{responder_id}` | `shared_sentences:{seat_id}:{target_id}:{version}:sentence` / `shared_responses:{share_id}:{responder_id}:body` |
| 免费祝福 | `blessing:{sealed_id}:{author_id}` | `free_blessings:{sealed_id}:{author_id}:body` |
| 重答 / 结局反思 | `open:{sealed_id}:{owner_id}` / `outcome:{sealed_id}:{owner_id}` | `wish_openings:{sealed_id}:{owner_id}:new_answer` / `wish_outcomes:{sealed_id}:{owner_id}:reflection` |
| 已确认短信订阅 | `smssub:{experience_id}:{user_id}` | `sms_subscriptions:{experience_id}:{user_id}:phone` |

迁移 `0023` 清空并禁止写入验证码表中不再需要的手机号密文。验证码摘要、过期时间、额度计数和现有订阅不变。旧备份或 WAL 中的历史密文仍需按保留策略管理。先停旧版本写入；需要回退时恢复匹配的程序和库，不让旧程序写入新结构。

业务读取严格使用新 AAD，不在线降级尝试旧 AAD。已删除或已清空的密文保持空值；迁移不恢复原文。

## 退款对账和人工待办

- 快速退款任务耗尽后，不再重发退款；持久登记 `REFUND_RECONCILE_SLOW`，每 6 小时仅查询原退款单，预算 28 次。期间未知退款继续预占核准额度。
- 低频查询也耗尽时，记录 `REFUND_SLOW_POLL_EXHAUSTED_MANUAL_ALERT` 或 `JOB_BUDGET_EXHAUSTED` 审计待办；待核队列保留该退款，不能把任务 FAILED 当作退款失败或额度释放的证据。
- 负责人每天访问 `/h5/admin`，登录后查看“退款查询与人工待核”。“仅查询原单并对账”对应 `POST /api/hope/admin/refunds/{out_refund_no}/reconcile`，只查原号、不发款；结果仍未知时可恢复低频查询，成功则与回调共用事实状态机结案。按单号输入框可查询队列当前页以外的历史单。
- 终态核验原交易号、原订单号、商户退款单号、微信退款号、总额、核准金额及币种。通知按官方契约不要求 `amount.currency`，但必须核对商户号和原订单的 CNY 快照。不合法的 CLOSED/ABNORMAL 不能释放额度。
- 分账余额查询只是准备阶段，外发前二次检查业务与任务租约。已经进入外发阶段的分账返回 404 不代表以后不会出款，退款审核须等待明确的接收方 SUCCESS/CLOSED；已验证出款不因旧任务失效而丢失，并在退款已完成时补记公司承担的固定 300 分佣金。
- 超过微信接口期限的线下退款只在实际执行后录入凭证。后台核验实际金额与核准额完全一致，保留审核人与凭证，不从购买人的退款中扣已付佣金。

当前开发快照已运行现有 PostgreSQL 实库测试、小程序回归及 H5/后台脚本语法检查；真实 DOM、确定性交错时序和完整早期 DDL 升级矩阵尚待补齐，见 `development-status.md`。微信实单、正式短信、托管主备和峰值压测仍必须按技术设计在获准的正式环境验收，模拟结果不能替代这些上线证据。已在隔离环境验证原始 M1 DDL 的合成资源升级，未覆盖所有过渡及生产布局；暂不据此用于生产升级。

## 0005：摊主核验记录

`0005_vendor_attestation.sql` 会把没有管理员核验记录、原先却标记为已核验的摊主转为待核验。它不撤回微信接收方登记，不迁移归属，也不改历史订单或佣金。发布前在隔离库演练并列出受影响的摊主；恢复收款前，运营逐位完成线下核验并在 `/h5/admin` 登记凭证编号。只登记编号，不录证件号码、联系方式或证件照片。

出码时分清两种材料：下载的 ZIP 是给顾客扫码的公开二维码；页面单次显示的私密激活链接只发给对应摊主，不放进 ZIP、不公开。发码统计是系统生成量，不能代替线下已发放数量。

退款恢复使用原商户退款单号和原金额。只有微信明确返回原记录不存在、且本地复查仍未确认受理时，首次退款任务才会尝试原号重送；慢查询和人工查单继续只查，不换号补发。升级后应先用模拟网关验证，再按受控实单流程核对。

## 备份后的隐私回放（隔离恢复专用）

1. **先停入站和外发。** 恢复到独立 PostgreSQL 实例，并保持用户流量、API、定时任务、支付、分账、短信和账单 Worker 全部关闭。此命令不是网络隔离机制。候选库只经回环地址访问（如进入隔离恢复机后本地运行），命名为 `hope_restore_*`。不得连接生产主库、只读副本或日常预发库。准备与备份匹配的应用版本和迁移（包括 `0019_privacy_recovery_replay.sql` 及本版回放防护读取的 `0037_product_rules.sql`）；此命令不会自动跑迁移或启动服务。
2. **单独留存在业务数据库之外。** 运营按变更窗口持续留存已确认撤回邀请、删私密内容和短信退订的最小事实，使用访问受限、另行保留的只追加归档。灾备责任人从可信归档核对完整覆盖范围和备份编号，再签发一个版本 1 清单。现有应用不会自动生成或上传这份生产归档；如果未建立留存、无法确认窗口完整或原始事实缺失，必须保持恢复库隔离。不得把恢复后的数据库自身当成备份后事实来源。
3. **清单只写确认事实。** UTF‑8 JSON 固定 `version:1`、`scope:"hope-privacy-recovery"`，以及 `backup_id`、`backup_at`（备份事实截止）、`through`（确认事实截止）、`realm`（当前应用保存的 `h5|AppID|商户号|mock/live`）和顺序明确的 `events`。每个事件记录原始唯一 `event_id`（UUID）、`confirmed_at`、`action`、内部 `user_id` 与其创建时间 `user_created_at`；时间采用带偏移的 RFC3339。 `DELETE_OWN` 另外带原始 `deletion_receipt`（完成删除的回执）；`REVOKE_INVITE` 只带被撤回的邀请行 `target_id`、`target_created_at`、邀请的 `seat_version`（填入 `target_version`）；`CANCEL_SMS` 带订阅的 `target_id`、`target_created_at`、确认取消前的同意版本（填入 `target_version`）。不写愿望、便笺、联系方式、OpenID、邀请令牌、签名私钥、密码或数据库连接。不要把未确认的通知当成功。`DELETE_OWN` 只用于旧版已确认的整户删除。若需要实际执行整户删除，而该账号是新版体验的买家或持有人，工具拒绝整批回放。新版按笔申请处于 `PENDING` 时不能当作完成回执。保留隔离并逐笔复核，不能用旧事件替代按笔审批或删除。其他未支持的撤权事件须另行核验。
4. **独立授权、先预览。** 签发人在受控环境使用组织批准的 Ed25519 签名密钥，对 JSON 文件原始字节生成 64 字节的独立二进制签名。公钥采用 PEM，通过独立可信渠道预先固定，不能取自清单或未经核验的同目录材料。操作员用本地受保护的环境变量 `HOPE_RECOVERY_DATABASE_URL` 传入回环地址、明确端口以及隔离库账号，不把连接写进历史、清单或日志。运行（默认只预览并整笔回滚）：

   ```sh
   python backend/scripts/replay_privacy_recovery.py \
     --manifest /protected/recovery/receipts.json \
     --signature /protected/recovery/receipts.sig \
     --trusted-key /protected/keys/recovery-ed25519-public.pem \
     --backup-id <已另行核对的备份编号> \
     --isolated-confirmation ISOLATED_NO_TRAFFIC_OR_WORKERS
   ```

5. **核准后才执行。** 复核预览计数和已签发回执数量，用完全相同的清单加 `--apply` 回放。清单内任何身份、版本、归属或状态冲突都会整批回滚；重复执行同一签名清单不会重复删除或撤回。若目标确实是在备份后创建、在早期副本中不存在，单列 `absent_after_backup`，不计入 `applied`；已生效的事件也单列 `already_effective`。命令不会解除隔离或补发外部事件。核验已完成删除/不可读取、已撤回邀请码、短信停发和清空号码，核对财务状态无变化；另走付款查证、账单、双机和恢复签收，再决定是否开放服务。真实腾讯云按时点恢复、主备切换和副本权限须独立演练，不由这一工具替代。

- 定时清理还需 Worker 对 `hope_admin_login_limits` 具有 `SELECT, DELETE, UPDATE(window_started_at)`。登录失败只记窗口起点和达到限制的脱敏事件。
- 字段密钥轮换：仅切换首选写入密钥，完整旧钥环必须受保护地保留；活动礼物认领短码的密文与核对哈希必须同批轮换，并用原短码（无须重发）完成合成验证；若不能验证则保留旧钥并核对或重签。过期/已作废的短码不用于核对。此迁移不能证明其他全部新版字段、验证码哈希及历史备份可脱离旧钥。在所有保留期备份以原钥环恢复并逐类校验前，禁止删除历史密钥。

### 0044–0048：本轮收敛范围与上线前提

- 只运行版本内有序迁移。已批准退款不会被当成已经退钱。已付与人工线下付款两个回执如果都存在，须按两笔真实资金核对，禁止自动再付或抹去既有记录。确认了实付、但时间不可信的历史单保留原证据和既有体验，不从不可信日期断定是否超 365 天。
- 按笔隐私申请先显示受理；经办人核对影响后调用管理入口完成；按笔清理仅处理申请人私密内容，不动他人收到的独立副本或账务。运营用 `GET /api/hope/admin/privacy-requests`、`POST /api/hope/admin/privacy-requests/{回执}/complete`（须确认影响）；举报通过 `GET /api/hope/admin/content-reports`、`POST /api/hope/admin/content-reports/{编号}/disposition` 记录处理结果，不授予查看愿望正文的权限。这些是受认证及 CSRF 保护的管理入口。
- 灾备必须保留**独立于源实例和备份**的加密只追加回执或完整的连续 WAL 归档。已有账号级删除、撤销邀请、短信取消的签发流程不变。新增 `backend/scripts/export_scoped_receipts.sql` 只读提取所选时间窗口的按笔删除回执与两种微信提醒结果：传入明确的 `since`、`through`，用 `psql -XqAt` 抽取 JSON 行，核对无空档后按时间合并到现有带签名清单。只准在已批准的独立归档及恢复流程中使用，不在应用或仓库保存签名私钥。**同库回执表本身不算异地备份。** 无独立事实或缺时间窗口，不准开放发送。
- `WECHAT_STOP` 绑定原用户、体验、授权代次、模板指纹、同意时刻及一次授权 scene（普通模式为空）；普通模板受理须有 msgid，一次授权成功不能伪造 msgid。曾尝试发送但无法确认结果的只隔离，不重发。`DELETE_EXPERIENCE` 只接受匹配用户、体验、原申请编号/时间和完成时刻的签发事件。旧全户回执不得扩大到 V2。恢复脚本对没有独立最新许可的旧 ACTIVE/SENDING 一律停发；如仍需提醒，应重新取得该笔同意，严禁手工批量改 ACTIVE。
- 开启微信提醒时，先验批准模板、账号和 HTTPS 回跳，再用实际 API/Worker 角色验证读写：由固定表触发器以窄权追加回执；业务角色不需要自行写、删回执或使用其序列。普通与一次授权的原表权限不可以互相替代；当授权发放、开封资格或结果不明时不重发。单独的 alerts 角色需 `wechat_unlock_reminders(experience_id,status,profile,unlock_date)` 和 `wechat_reminder_workers(profile,verified_at)` 的 SELECT。先启动 Worker 验证模板，取得当前配置指纹的新鲜心跳，再打开用户入口；未启用微信提醒时不要提供模板配置，其他服务正常启动。
- 现有告警队列增加待核的微信明确失败/未知结果、接近开封日结束仍未发送、心跳中断和写入截止清理失败。对报警但未确认发出结果的微信提醒不要重置重发。仅截止清理可经 `POST /api/hope/admin/experiences/{体验号}/retry-expiry-cleanup` 幂等重排原任务；不是退款、分账等资金任务的通用重跑器。alerts 只需 `background_jobs(job_type,dedupe_key,status)` 的 SELECT；定时清理对 `hope_admin_sessions` 也需 SELECT/DELETE 和 UPDATE(expires_at)。
- 本次没有读取生产配置。微信支付若采用公钥模式，只验证现有匹配检查，不改验签策略；若实际采用平台证书模式，再按实际版本核实刷新控制，不推定现网是哪一种。保留容器及 CI 的 Noto CJK 字体和合成凭证测试，无需另写字体降级系统。

恢复时，解锁日仍在将来、且从未尝试过发送的旧微信授权被撤销；用户可以在原入口重新明确授权（新的授权实例）。到期、发送中、结果未知或已有发送证据的旧授权不得通过这个路径重发。启用微信提醒时，分别使用 API、发件 Worker、巡检角色执行数据库预检；一次性授权表仅须给 API，不属于 Worker/巡检。0047 的固定触发器用迁移属主落业务回执，不需授予运行角色在回执表中自行造记录的权限。

0048 只修复有正面历史证据的遗留状态：整户删除回执晚于仍 ACTIVE 的旧授权才撤销，较新授权、在途和终态不动；原期限清理任务曾提前记录成功且仍存在实际待清理内容，才重新安排同一任务到原截止点。无需清理的成功态及财务任务不受影响。保留这些旧业务回执和原授权记录，不声称历史消息从未发送。上线仍按既有先停写、备份、迁移、核验步骤办理。

字段轮换同时核实并重新计算仍持有号码密文的短信订阅行指纹；即使密文已是首选钥，旧指纹也须迁移。两者原身份不一致则整批拒绝，不回显号码。已擦除密文的历史行不恢复，不修改同意或发送状态；历史备份和其它验证码仍依原钥保留规程办理。

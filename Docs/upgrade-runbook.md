# HOPE V1 历史数据库升级与退款待核

本页是实施手册，不修改产品规则。新库按 `0001`–`0015` 建表；已经应用早期 `0001` 的 HOPE PostgreSQL 库必须同时完成 SQL 升级和字段密文迁移。旧 SQLite 交易演示库不能直接导入或改身份域后运行 HOPE。

## 离线升级：停写 → 备份 → SQL → 密文 → 校验 → 恢复

1. 进入维护期，停止所有 HOPE API、Worker、短信发送进程、定时任务和其他数据库写入方。保留旧实例配置、旧版代码和全部历史加密密钥；不要改变 AppID、商户号或 mock/live 身份域。
2. 对目标库执行 `pg_dump --format=custom`，保存部署配置与加密密钥到独立的受控密钥存储，核对备份可恢复。不要把备份、密钥或生产 `.env` 提交到 Git。
3. 使用新版本、原身份域配置和指向原库的 `DATABASE_URL`，从 `backend/` 执行：

   ```sh
   .venv/bin/python -m app.hope.crypto_migrate --writers-stopped
   .venv/bin/python -m app.hope.crypto_migrate --writers-stopped --verify-only
   ```

   第一条在迁移锁下先应用尚未执行的 SQL，再在一个事务中迁移密文。第二条仅验证，不修改记录；待迁移计数必须全部为 0。程序不向供应商发送请求。
4. SQL 约束针对历史行立即验证。如果价格、购买人、席位模式、归属或已成功退款金额不一致，升级会原子回滚并报错。不要删除历史行或绕过约束；由负责人核对原始证据、修正真正的数据问题后重试。未知密钥、未知 AAD、损坏密文或 CAS 冲突也会回滚本次密文事务，禁止在错误状态下恢复服务。
5. 在隔离恢复库中，用合成或经过授权的样本复测原微信找回、AI 草稿封存、已封愿望、分享约定、便笺、礼物、重答与结局。确认旧 `options_json`、`metadata_json`、`buyer_private_memo` 的明文副本已清空，并复测删除与退订记录。校验通过后恢复 API，核清外部在途单后再恢复外发 Worker。
6. 如需回滚，保持停写，恢复匹配的数据库备份、代码及密钥；不要仅回退代码读取新 AAD。恢复备份须重放备份后已确认的删除、撤回和退订，不得恢复已删除正文或重发已取消短信。

迁移工具会短时获取私密资源表写入屏障，并对每个更新字段检查原值；即使误留写入进程，也不会静默覆盖新稿或重新写入刚删除的内容。锁等待超过 5 秒失败，应查清写入方后重试；此保护不能替代停写和备份。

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
| 短信订阅 / 验证手机号 | `smssub:{experience_id}:{user_id}` / `smsv:{user_id}` | `sms_subscriptions:{experience_id}:{user_id}:phone` / `sms_verifications:{user_id}:phone` |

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

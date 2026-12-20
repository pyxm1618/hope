# 移动 H5 本地浏览器回归

首版面向微信内移动 H5，不是原生 App，也不以桌面后台为设计基准。保留现有运营后台及 legacy 入口。仅在回环地址和隔离测试库运行；微信身份、支付、模型和短信采用模拟配置，禁止使用生产配置或真实渠道凭据。

## 需求 → 页面 → 接口 → 边界

| 手机操作 | 使用的既有服务端契约 | 本地可核对的边界 |
| --- | --- | --- |
| 从摊位扫码或固定首页选择人数、开封日与告知 | `checkout/quote`、`checkout/intents/{key}`、`orders`、`orders/{no}`、`orders/mine` | 报价来自服务端；失效摊位不降级。按钮双击、丢失建单响应先恢复同一意图。已有待付记录可单独查询，查单不发起支付。确认成功后「开始写」「送给朋友」定位原单。 |
| 我的愿望 → 自填/手写 → 封存 | `wishes/mine`、`seats/{id}/draft`、`ai/turn`、`ai/restart`、`ai/tone`、`share`、`seal` | 检查本人确认、话题切换和试写后重答，身份、版本、费用预算和时限由服务端裁决。给谁看哪一句、改稿影响、封存日与不可逆操作均需核对；关闭输入框不提交。离开清除私密显示，旧请求晚到不能覆盖新席。 |
| 我送出的愿望 → 自填邀请、便笺、代写礼物 | `experiences/{id}/sent`、`seats/{id}/invite`、`gifts/card/{token}`、`gifts/claims/{id}/confirm`、`experiences/{id}/notes` | 首位合资格者确认才领席，次日可独立领取留言；旧邀请可撤回，礼物须申请及双方核短码。公开卡不含正文。 |
| 独立找回 → 短信提醒/取消 → 到期读回 | `return-card.png`、`sms/verify-code`、`sms-reminder`、`wishes/{id}/open`、`open-items`、`outcome` | 原微信从首页找回；本人主动订阅，不影响免费开封。本人有原题时先答或明确跳过才回显；只收件可直接打开，原稿超时不影响独立收件。免费祝福到期停止收集。 |
| 私密激活 → 我的摊位 → 查账和工单 | `vendor/activation/{preview,apply,status}`、`vendor/dashboard`、`vendor/reports/*`、`vendor/orders/{ref}/case` | 项目方核验后才可推广。本人稳定摊主编号与运营相同；停码不显示公开码，不抹掉历史；按原支付期间和实际到账分开。查询失败标记旧数据。 |
| 微信内导航、弱网和换身份 | 本页路由及 `session` | 屏幕内返回、底部页签、触控目标、安全区；返回页面重新取数据而非缓存私密文稿；会话变更清除旧视图。网络错误允许手动重查，不静默重放写请求。 |

## 复现

需要 PostgreSQL 18 本地测试库（库名须以 `_test` 结尾）、Node、Playwright 和 Chromium。Playwright 须可从 Node 的模块路径解析；已有浏览器可设置 `HOPE_CHROMIUM_EXECUTABLE`。在仓库根目录执行：

```sh
HOPE_SKIP_DOTENV=1 HOPE_BROWSER_SMOKE=1 TEST_DATABASE_URL=postgresql://localhost/hope_test \
  python -m pytest -q backend/tests/test_hope_h5_browser_smoke.py
node --test backend/tests/test_hope_studio_ui.cjs backend/tests/test_hope_vendor_live.mjs
```

- **320 px / 慢网收银**：冻结用户确认的人数、金额、日期、来源和条款；在慢查单期间改动状态不建单。付款确认响应遗失且无本机标记时，重进先回原单；另购需单独确认。覆盖返回终态仍带旧参数、过期/不完整参数、离页后才就绪的模拟 Bridge，均不可唤起收银台。手机时间单独快/慢一年；近期订单由服务端判定，收银可用期限取服务端剩余时间并用单调时钟扣除往返。独立推进服务端超过 15 分钟后，慢表仍不能恢复旧收银台。没有真实微信支付。
- **320 px / 六人行程**：真实 Chromium 触屏仿真、无 sessionStorage、丢失真实本地 POST 响应后恢复同一单、五位受邀人、第六席便笺、卡片、晚到 AI、封存、返回、断网重试、换身份清屏；覆盖不支持原生对话框的降级。
- **360 px / 异步四阶段**：模拟购买日、次日、付款满 24 小时及开封日零点。操作真实页面完成 AI 问答和私密封存、免费祝福、赠礼、晚领、本人短信订退、收件人重开浏览器独立找回、先答再读及重发礼物/短码核对。
- **360 px / 摊主**：从私密激活开始，用隔离的项目方和模拟微信完成收款关系登记。真实页面查看本人待结佣金、切换日期、打开逐笔明细、提交工单；暂停后旧账仍可查，公开码不显示、新扫码不可购买。

这些检查不包括微信 iOS/安卓真机、右上角分享、真实 JSAPI 收银台、渠道回调、微信零钱到达时间、真实模型或短信送达。禁止将本地模拟的“成功”视为实单签收。

# HOPE 跨年愿望

完整产品需求、技术设计与上线验收见：
- [`Docs/README.md`](Docs/README.md)
- [`Docs/product-requirements.md`](Docs/product-requirements.md)
- [`Docs/technical-design.md`](Docs/technical-design.md)

正式联调从[账号权限、密钥清单与零外发预检](Docs/live-integration-checklist.md)开始，不要把合成测试环境改成收款环境。

隔离验收入口：
- [离线联调环境](Docs/offline-staging.md)
- [真实 Chromium 回归](Docs/local-browser-smoke.md)
- [混合负载演练](Docs/mixed-load-rehearsal.md)
- [本机恢复与隐私重放](Docs/local-recovery-rehearsal.md)


## HOPE 本地运行（PostgreSQL + 微信 H5 + 独立后台任务）

1. 准备 PostgreSQL 数据库（生产目标 PostgreSQL 18；本地集成测试兼容 14–18）：
```sh
createdb hope_dev
createdb hope_test
```

2. 安装依赖并启动 HOPE 服务与后台 Worker。以下只监听本机并使用模拟环境；实际部署参数与凭据从受管环境注入，不提交到仓库。
```sh
cd backend
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
pip install pytest  # 仅开发测试需要

# 启动 H5 + API 服务
APP_ENV=development WX_CHANNEL=h5 MOCK_MODE=true PUBLIC_BASE_URL=http://127.0.0.1:8000 \
  DATABASE_URL=postgresql://localhost/hope_dev \
  uvicorn app.hope.server:app --host 127.0.0.1 --port 8000

# 另开终端启动独立后台任务进程（分账、超时关单、退款快/低频对账、到期清理与短信提醒）
APP_ENV=development WX_CHANNEL=h5 MOCK_MODE=true PUBLIC_BASE_URL=http://127.0.0.1:8000 \
  DATABASE_URL=postgresql://localhost/hope_dev \
  python -m app.hope.worker

# 另外运行本地告警扫描器（不构建微信支付客户端，也不查单或发款）
APP_ENV=development WX_CHANNEL=h5 MOCK_MODE=true PUBLIC_BASE_URL=http://127.0.0.1:8000 \
  DATABASE_URL=postgresql://localhost/hope_dev \
  python -m app.hope.alerts_worker
```

独立扫描器每 10 秒读取本地事实。启用前先应用数据库迁移；运营在 /h5/admin/bills 查看发现时间和处理记录。如果扫描器未运行或停摆，页面保留最后成功扫描时间，不宣称账务正常。正式部署时可由服务管理器单独监督扫描器，不应放到付款请求或分账任务里同步运行。

已有 HOPE PostgreSQL 库须先按 [`Docs/upgrade-runbook.md`](Docs/upgrade-runbook.md) 停写、备份并执行 SQL 与全字段密文升级，再恢复服务。退款待核后台入口 `/h5/admin`，使用本实例管理员密码；凭证只保存在页面内存中，查单不会重复发款。

### 摊位扫码绑定

在 HOPE 后台 `/h5/admin#ops-codes` 选择一张未绑定的推广码，点击「生成激活码」，将 6 位数字字母组合私发给这位摊主。摊主用本人微信扫描原二维码，输入激活码、勾选推广协议、点击「确认绑定」。微信收款关系登记成功后自动进入工作台。本人再扫这张码进入工作台，其他人扫码进入选购。

本地验证用隔离的 PostgreSQL、模拟微信、Chrome 和 Playwright。在 `backend` 目录按[浏览器回归说明](Docs/local-browser-smoke.md)配置测试环境，执行 `HOPE_BROWSER_SMOKE=1 python -m pytest -q tests/test_hope_stall_bind.py`。

---

## 原交易与分销底座（SQLite 兼容演示，与 HOPE 独立）

原 `app.main:app` 仅保留给旧交易演示与历史小程序对照（见 `Docs/README.md`）。以下说明仅适用于旧交易底座（30% 比例分佣），**HOPE 一律使用固定 ¥3（300 分）分账与 PostgreSQL**。

## 本机联调（不收真钱）

在仓库根目录运行：
```sh
cd backend
python -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
PUBLIC_BASE_URL=http://127.0.0.1:8000 WX_CHANNEL=h5 MOCK_MODE=true uvicorn app.main:app --host 127.0.0.1 --port 8000
```
保持 `PUBLIC_BASE_URL=http://127.0.0.1:8000`。访问 `/admin`，生成新推广码。摊主在一个浏览器会话打开 `/q/{完整码}` 并阅读授权说明、确认领取；顾客在另一个浏览器会话打开同一个地址，选套餐、确认并模拟支付。扫码失败、码停用/过期或收款人未就绪不应退化成无佣订单。自然入口 `/h5`，分享拉新入口 `/h5/share`，续购入口 `/h5/renew`；后三者不携带摊主归因。来源由服务端在微信授权前保存并绑定到结账会话；静态推广码本身无法鉴别纸面扫码还是复制了同一条推广链接。只把不带推广码的分享入口用于站内拉新。

使用原小程序适配器时，另启 `WX_CHANNEL=mini` 的实例并配置单独数据库和入口域名。微信开发者工具导入仓库里的 `miniprogram`；开发版连接本机，体验版和正式版只连接配置的 HTTPS 地址。旧项目的普通二维码跳小程序规则只适用于旧小程序域名，不要为 H5 域名配置跳转。原有 `WX_CHANNEL` 未配置的部署继续按 mini 处理。

## 上线前（不妨碍模拟开发）

- 两种 AppID 的 OpenID 不通用。每个部署绑定一种渠道、一套 AppID/商户号及独立数据库；保留旧小程序实例、原商户回调地址及原库处理历史订单。**禁止修改旧库的 AppID 后直接跑 H5。** 新 H5 实例使用新库、新码，由真实摊主重新授权加入对应服务号的分账接收方。若需保留旧码或历史归属，须先核实新旧主体、设计显式映射，不能凭同名或相同字符串导入。未标记的历史库仅限在原小程序配置上首次升级，备份后确认配置来源。多渠道后台分别查看各自账本，不会自动合账。
- H5 设置 `WX_CHANNEL=h5`、`MOCK_MODE=false`、已备案的 `PUBLIC_BASE_URL`、服务号的 `WX_APPID` 与 `WX_APPSECRET`、同商户的 APIv3 资料，配置网页授权域名、支付授权目录、AppID 与商户号绑定和公开 HTTPS 通知地址。H5 在微信浏览器内通过 JSAPI 唤起，不是外部浏览器的微信「H5 支付」产品。域名、服务号认证未就绪时可先使用本地 MOCK，不能据此验收真实支付。严禁暴露 MOCK 实例到公网。
- 只有当前有效摊主码直接带来的新购才分佣 30%，以分为单位向下取整；单笔应付金额、套餐、佣金和来源均在下单时固定。自购默认不分佣。商户后台的最大分账比例必须支持 30%。收到微信成功通知或查单确认后，生产默认等待 65 秒，再由定时任务安排首次分账；受理不是到账，到账以接收方成功明细及零钱账单为准。查询失败持续按原分账单号对账，不能据此解冻或补发。
- 在正式域名和两部已授权的微信设备上分别完成摊主绑定和顾客付款，核对订单、商户回调、接收方和到账流水，分别记录支付、发起、受理和到账时间；另验自然入口、分享、续购及无效码。不得以模拟通过或客户端支付成功作为到账证明。
- 官方案例：[JSAPI 支付接入](https://pay.wechatpay.cn/doc/v3/merchant/4012791870)、[分账请求与异步结果](https://pay.wechatpay.cn/doc/v3/merchant/4012524936)。

## 测试

从仓库根目录运行：
```sh
(cd backend && TEST_DATABASE_URL=postgresql://localhost/hope_test .venv/bin/python -m pytest -q)
node miniprogram/tests/test_miniprogram.mjs
node --check backend/app/h5.js
node --check backend/app/hope/static/app.js
node --check backend/app/hope/static/admin.js
node backend/tests/test_hope_admin_ui.cjs
node backend/tests/test_hope_studio_ui.cjs
```

当前是迁入并继续完善的开发草稿，尚未签收上线；专项并发/DOM 与完整旧库升级回归的待办见 [`Docs/development-status.md`](Docs/development-status.md)。

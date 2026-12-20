# 本地真实浏览器回归（可选）
有本地 PostgreSQL 测试库（库名以 `_test` 结尾）、Node 与 Playwright 时，可运行：

```sh
HOPE_SKIP_DOTENV=1 HOPE_BROWSER_SMOKE=1 TEST_DATABASE_URL=postgresql://localhost/hope_test \
  python -m pytest -q backend/tests/test_hope_h5_browser_smoke.py
```

Playwright 须可从 Node 的模块路径解析；若使用已有 Chromium，可另设
`HOPE_CHROMIUM_EXECUTABLE=/path/to/chromium`。测试在回环地址启动真实应用，以
Chromium 操作正式 H5 页面和真实 PostgreSQL 隔离测试 schema，禁用外部请求。
支付、微信身份和 AI 使用模拟配置，不替代正式微信内真机验收。
覆盖六人订单、会话存储不可用且提交响应遗失、旧单恢复、五次领取、第六席定向寄信、
跨页面晚到 AI 响应及封存确认。

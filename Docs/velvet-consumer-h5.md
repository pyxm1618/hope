# 时光存折 · 顾客端 H5 画面与验证入口

参考[视觉登记](frozen-consumer-visual-register.md)与[订单规则](product-requirements.md)。图号只用于对照，操作由订单、本人身份和权限决定。

## 画面对照

| 进度 | 原号 | 用户能做的事 | 主要代码 |
| --- | --- | --- | --- |
| 01 | 01 | 有效直扫新客先看海报，点「准备好了吗？」才播放《折年》。起播后可静音或跳过 | app.js、j/assets/winter-wish.webp、j/assets/daylight.mp4 |
| 02–03 | 02、03 | 介绍首页不设声音开关。从情侣、父母、挚友预选份数，进回访码确认框看金额、限制与两份文件，主动勾选后同意并支付 | j/checkout.js、j/hope-purchase.css |
| 04–06 | 08、11、13 | 写下原话，主动请求梳理。三选一、自己回答、上一题或直接写正文 | j/folio-studio.js、j/hope-studio.js |
| 07–08 | 15、16 | 成功包装无跳过，礼盒下方显示开封日。提醒页可设微信和短信并保存回访码 | app.js、j/folio.js、j/hope-parcel.js |
| 09–12 | 17、18、19、20 | 有余量时送出礼物，写祝福，补称呼和落款，核对完整信件后生成邀请卡 | j/hope-gifts.js、j/folio-b.js |
| 13–16 | 21、22、23、24 | 私发邀请，点「立即领取」即绑定当前微信，写自己的愿望并回赠 | j/hope-gifts.js、j-friends.js、app.js |
| 17–18 | 25、26 | 分别修改愿望和回赠，一起锁好。赠送人从「邀请记录」查看已制卡名额 | j/hope-gifts.js、app.js |
| 19–22 | 27、28、30 | 本人购买与朋友赠送在「我的愿望」一份一页。点「订单」查本人购买。到期拆封后直接读本人原文 | j/folio-album.js、j/hope-parcel.js |
| 23–24 | 31、32 | 选择一封来信，首读拆开、再读直接显示 | j/folio-album.js、j/hope-album.css |
| 订单售后 | — | 列表和详情显示完整单号。可送时点「赠送给好友」。按有无申请、商家退款与受理状态给出适用操作 | j-mine.js、cases.js、app.js |
| 27 | 38 | 梳理中断保留输入，按实际额度和状态提示 | j/hope-studio.js、app.js |
| 29–30 | 41、42 | 过期邀请不可领取。公开介绍卡只分享产品 | j/hope-gifts.js、j/folio-b.js |
| 31–32 | 43、44 | 付款结果在原处确认。失去会话后按入口和微信环境恢复 | app.js、j/checkout.js、j/hope-recovery.css |

## 四处容易走偏的行为

- 情侣、父母、挚友分别预选送 1、2、3 份，另含本人一份。「下一步」下不放协议链接。按钮用服务器报价，确认前不下单。付款取消且已核实未付时可恢复原份数。未得到匹配的渠道未付回执时，保留查原单入口，不再次调起收银台。
- 付款和领取前说明 DeepSeek 的用途和发送范围。点「请 AI 帮我理一理」才主动提交，不额外弹窗。自动保存不发送给模型。
- 邀请卡和公开介绍卡使用各自的二维码。制卡不会自动发送。私人卡预览与下载取自同一画布，卡面不含祝愿正文。回赠落款由本人核对，已保存的署名优先。
- 封存依据服务器回执。动效使用公共素材，内容授权仍在服务端。开封前不预取私信正文，只有当前收信人选中的信才取称呼和正文。跳过拆封动效、切入后台、减少动态和图片失效时，读写结果仍以接口为准。

## 复验

完整检查沿用 [offline-regression.yml](../.github/workflows/offline-regression.yml)。使用隔离 PostgreSQL 18、本地 Chrome、合成账号及模拟外部服务。在 backend 目录设置 TEST_DATABASE_URL、HOPE_BROWSER_SMOKE=1 和浏览器环境后运行。只在专用测试库执行。

```sh
python -m pytest -q
```

要复查浏览器实图，可将 HOPE_VISUAL_DIR 指向新建的本地目录再运行下列用例。截图可能含一次性测试邀请，只保存在本地。微信收银台、系统分享、长按保存、通知到达和真机键盘需在相应环境中另验。

```sh
python -m pytest -q tests/test_hope_frozen_visual.py tests/test_hope_frozen_multiletter.py tests/test_hope_frozen_a_states.py tests/test_hope_frozen_asset_loading.py
```

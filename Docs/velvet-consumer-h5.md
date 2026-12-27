# 时光存折 · 顾客端 H5 画面与验证入口

沿用[冻结登记](frozen-consumer-visual-register.md)的 44 个原号和[新订单规则](product-requirements.md)。原号 04、05、06、07、09、10、12、14、34、35、37、39 仍按登记并入关联操作。其余 32 项分四批，原号 43 的付款状态在购买弹层内呈现。进度号只用于对稿。用户看到的流程由订单、本人身份和当前权限决定。

## 画面对照

| 进度 | 原号 | 用户能做的事 | 主要代码 |
| --- | --- | --- | --- |
| 01 | 01 | 首次有效扫码播放《折年》，可跳过 | index.html、j/assets/daylight.mp4、daylight.jpg |
| 02–03 | 02、03 | 从礼物介绍进入赠送份数，核价、看开封日和规则、主动同意 | j/checkout.js、j/hope-purchase.css |
| 04–06 | 08、11、13 | 写下原话，同意后再交给 AI。回答追问，修改和保存自己的愿望 | j/folio-studio.js、j/hope-studio.js |
| 07–08 | 15、16 | 封存成功后看实际日期，保存纪念卡，分别选择微信和短信提醒 | app.js、j/folio.js、j/hope-parcel.js |
| 09–12 | 17、18、19、20 | 有余量时送出礼物，写祝福，在绒带和吊签署名，核对卡面与密封内容 | j/hope-gifts.js、j/folio-b.js |
| 13–16 | 21、22、23、24 | 私发邀请，点「立即领取」后确认当前微信，写自己的愿望并回赠 | j/hope-gifts.js、j-friends.js、app.js |
| 17–18 | 25、26 | 分别修改愿望和回赠，一起锁好。赠送人管理已发邀请 | j/hope-gifts.js、app.js |
| 19–22 | 27、28、29、30 | 按来源找回记录，到期打开自己的愿望，可重答或跳过原题 | j/folio-album.js、j/hope-parcel.js |
| 23–24 | 31、32 | 选择一封来信，首读拆开、再读直接显示 | j/folio-album.js、j/hope-album.css |
| 25 | 33 | 圈选进展，选填后记并保存，重访时可修改 | j/hope-outcome.js |
| 26–27 | 36、38 | 选择润色语气、对照原稿、决定是否采用。连接中断时保留输入 | j/hope-studio.js、app.js |
| 28–30 | 40、41、42 | 按真实称呼撤回待领邀请，过期后可重新购买，公开介绍卡只分享产品 | j/hope-gifts.js、j/folio-b.js |
| 31–32 | 43、44 | 付款结果在原处确认。失去会话后按入口和微信环境恢复 | app.js、j/checkout.js、j/hope-recovery.css |

## 四处容易走偏的行为

- 购买场景只选份数。按钮用服务器报价，确认前不下单。付款取消且已核实未付时可恢复原份数。未得到匹配的渠道未付回执时，保留查原单入口，不再次调起收银台。
- 首次使用梳理功能时，点「帮我理一理」只展开同意内容。润色结果经本人采用才写回。用户界面统一写 AI，网络协议沿用既有服务标识。
- 邀请卡和公开介绍卡使用各自的二维码。制卡不会自动发送。私人卡预览与下载取自同一画布，卡面不含祝福正文和备注。领取时的署名只给本人回赠草稿使用，已保存的回赠署名优先。
- 封存依据服务器回执。动效使用公共素材，内容授权仍在服务端。开封前不预取私信正文，只有当前收信人选中的信才取称呼和正文。跳过、切入后台、减少动态和图片失效时，读写结果仍以接口为准。

## 复验

完整检查沿用 [offline-regression.yml](../.github/workflows/offline-regression.yml)。使用隔离 PostgreSQL 18、本地 Chrome、合成账号及模拟外部服务。在 backend 目录设置 TEST_DATABASE_URL、HOPE_BROWSER_SMOKE=1 和浏览器环境后运行。只在专用测试库执行。

```sh
python -m pytest -q
```

要复查浏览器实图，可将 HOPE_VISUAL_DIR 指向新建的本地目录再运行下列用例。截图可能含一次性测试邀请，只保存在本地。微信收银台、系统分享、长按保存、通知到达和真机键盘需在相应环境中另验。

```sh
python -m pytest -q tests/test_hope_frozen_visual.py tests/test_hope_frozen_multiletter.py tests/test_hope_frozen_a_states.py tests/test_hope_frozen_asset_loading.py
```

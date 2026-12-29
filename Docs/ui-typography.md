# 时光存折 UI 字体

顾客端共用规则位于 `backend/app/hope/static/j/typography.css`。修改同类文字的字体、字重、字号、字距或行高时，从这里的角色和选择器入手。各页原有的纸面行距、短屏和键盘状态可在需要时使用紧凑档。圈选、选中颜色、装饰和动效与选字独立。

|角色|390px 参考值|范围|
|---|---|---|
|品牌|XiSong 16 / 600|左上中文品牌。影片、烫金和英文标志单列|
|页面与弹层标题|XiSong 32、26 / 600|长句、礼盒旁的窄标题可缩小。仪式题字按原版面独立放大|
|说明与辅助|XiSong 16、14 / 400|可见范围、截止日、计数。重要状态可用 600|
|主次操作|XiSong 21 / 600、16 / 400|同一行并列的两个修改操作同重。分栏和多链接页脚保留较小字号|
|纸面文字|XiHand 22 / 400|马善政手写体。长文 20，信纸保持原有行距。题写、二选一手写大字和状态四选一分别成组|
|署名|LongCang 28 / 400|长名和窄标签可缩小，编辑、列表、信末和邀请卡使用相同选字顺序|
|交易、权限与后台|系统黑体 400、600|协议和授权 15，业务数字沿用系统字体。编号可以等宽，英文标志保留品牌体|

小程序沿用 `miniprogram/app.wxss` 的系统字体和 rpx。首页与绑定页的隐私弹窗、首页与订单页的同级商品名应分别一致。服务端生成的凭证沿用部署镜像的完整中文字体。

## 字库和回退

`hope-type.css` 加载项目原有的首屏及扩展子集。`type-pages.css` 补齐两档 Noto Serif SC 和 Long Cang 的其余字符，并声明完整马善政的真实字符范围。字体按精确的 Unicode 范围分开，浏览器只请求所需文件。购买首屏的固定手写赠言沿用马善政小子集。原有资源仍保留。文件由已有的同源内容指纹和白名单提供，不调用在线字体服务。

`typography.js` 依据字表和字体加载状态处理整条动态内容。签名优先使用 LongCang，其次为 XiHand、XiSong、系统字体。手写正文从 XiHand 开始，问题和普通文本从 XiSong 开始。原文和输入法组合文本不得重写。邀请卡画布在已有的准备阶段加载字体，绘制时只用已就绪的字族。罕见字、异体序列或表情可能由设备选择额外的字体。字体请求不包含原文，但按需请求的资源路径能表明使用了哪些字符区段。

## 构建与验证

原始字体和哈希见 `backend/scripts/build_folio_font_subset.py` 和 `backend/scripts/build_album_signature.py`。在装有 fontTools 和 Brotli 的离线构建环境中，把两档 Noto Serif SC TTF 和 `LongCang-Regular.ttf` 放入同一目录。从仓库根运行下列命令。应用运行和 CI 无需新增依赖。

```sh
python backend/scripts/build_type_pages.py --sources "$FONT_SOURCES"
```

脚本读取已经发布的基础切片，不重写它们。原始字体、基础切片或分包策略发生变化时，一起核对 `router.py` 的字体白名单、生成的 CSS、文件数量以及两个字重的字符并集。保留字体许可。新增手写或签名入口时，将 DOM 选择器加入相应的整段规则。

按 `Docs/local-browser-smoke.md` 配置隔离的测试数据库和本地 Chromium，运行下列检查。

```sh
cd backend
HOPE_BROWSER_SMOKE=1 python -m pytest -q tests/test_hope_typography.py tests/test_hope_frozen_visual.py tests/test_hope_gift_reference.py
```

检查固定文案覆盖、字重、真实渲染字形、字体加载失败、并列按钮和写信双方的提示。发布前还需用微信 iOS 和 Android 复核首屏、弱网、输入法、长署名与保存图片。

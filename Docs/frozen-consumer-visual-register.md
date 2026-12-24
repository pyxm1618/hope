# 时光存折 · 用户端视觉还原登记

参考包 SHA-256：`593bdb0cef211afff15a27fffb2914a0be3c08ce48bdff3ca36a2d9033413e9a`。2026-12-24 冻结，共 44 个原编号，其中 32 份保留图、12 个不再单独出图。编号不是路由。基线 main `9e7ba41`；单独跟踪 PR11，不将其视为已合并。下表记录已实现的页面/状态与复核入口。工程覆盖不代表审核通过；两轮审核分别针对确切提交。模板的示例姓名、日期、额度、提问、回答、礼卡、二维码不作为可发布内容。

|原号及含义|旧真实入口或状态|本轮落点 / 保留的业务约束|核验|
|---|---|---|---|
|01 首次扫码|checkout/intro + daylight 电影|仅有效首次扫码，其他情况照原业务跳过|A|
|02 购买介绍|checkout/j-front（旧选择人数）|改：礼盒双图与介绍；“开始许愿”只进选择，不下单|A|
|03 选择送给谁|checkout/j-front + j-order|改：原页面弹层；场景与赠送份数独立，展示服务端实时档位、同意后原支付|A|
|04 多人|原更多人数选择器|并03：步进器覆盖所有实际档位，不产生邀请对象|A|
|05 开封日期|原只读字段 unlock-date、calendar|并03：显示动态只读日期，后端报价仍校验|A|
|06 确认订单|原 j-order 单独整页|并03：实付金额、开封日期、条款、重复单授权仍校验|A|
|07 第一句写给谁|购买成功后→studio|不加额外选择，按实际授权席位进入08|A（已付→输入）|
|08 写愿望|studio/opening → ai/turn|改：直接输入、确认后送 AI，邀请仅有权限时可用|B|
|09 AI授权|sendAi → decide|并08：首次知情同意仍必须，不默认勾选|B|
|10 键盘态|原输入/原生键盘|沿用08内真实触控输入，不做独立页|B|
|11 追问|studio/questioning|改：按实际轮次呈现选项或自由回答；三联不同时显示|B|
|12 追问另一态|studio/questioning|并11：不固定必须跑足三轮|B|
|13 正文|studio/ready|改：正文真实输入可存、锁；第一席/受赠席不同出口|B|
|14 二次封存|btn-confirm-seal / decide|并13/25，保留必要明确确认、不可提前开封|B|
|15 锁好了|studio/sealed|改：动态真实预定开封日与锁牌；保护回访码|C|
|16 提醒|home/reminder、wechatReminder|改：一次微信确认/提醒状态/短信条件，不能虚构已关注|C|
|17 还想起了谁|sealed → sent，按剩余可用席位|改：出现条件和取消入口都保留|B|
|18 写祝愿|sent → mobile.form:写给朋友的一句祝愿|改：祝愿 120 字；不生成邀请号|C|
|19 称呼与落款|sent → mobile.form:预览私人邀请卡|改：双方12字、备注仅本人|C|
|20 制卡前核对|sent → decide:确认制作邀请卡|改：分清现在可见/明年能读，生成前无卡号|C|
|21 私人邀请卡|sent → showShareCard(kind=invite)|改：实际私信链接和码，只私发；不展示祝愿正文|C|
|22 收到私邀|invite → friends.invite|改：实名展示仅限实际授权字段，不提前展示正文|C|
|23 免费领取|invite → mobile.form → claim|改：显示原邀请，明确确认才领取，不重复收款|C|
|24 回信|受赠席封存流程 reply|改：回赠仅给原邀请人|C|
|25 一起锁好|受赠席 seal 执行前核对|改：本人愿望+回赠同锁，防重复/过时提交|C|
|26 我的邀请|sent → sentHeader/sentItem|改：剩余名额优先，仅未领取有效邀请可以撤回|C|
|27 历史记录|home → mine.archive/archiveCard|改：真实多个订单、权限、分页、删除申请、提醒状态|待，与PR11交叉|
|28 一年后回访|home arrival → unlock|改：已到期状态，不额外造日期|D|
|29 再答那道题|unlock → journey.revisit|改：没有真实适用旧题直接开愿望，非必经|待，与PR11交叉|
|30 打开愿望|unlock → journey.reveal|改：保留原话/对照条件，不按内容配插图|待，与PR11交叉|
|31 收到的来信|unlock → 权限过滤的 sealed note 列表|改：0/1/N，不固定收件人|D|
|32 拆开来信|unlock → 受权 note open|改：不提前看下一封；下一封必须实际可开|D|
|33 后来的记录|unlock → mine.outcome|改：不假设看海；真实状态和自填更新|D|
|34 稿不合适|studio/feedback|并11：保留修改/重问和原稿，取消独立屏|B|
|35 从原话中挑一句|studio/phrases|并13：保留本席授权原话与显式选择，不盲替换|B|
|36 换语气|studio/ready → mobile.form(tone)|改：底部弹层保留原文，采纳需新契约|待，与PR11交叉|
|37 换话题确认|restartGuide → decide|不设独立页，重启破坏性动作保留明确确认|B|
|38 暂时没连上|studio/paused|改：暂时失败留原话，重试同一次；与全局不足、额度耗尽区分|B|
|39 个人上限|studio/paused 或 ready|并13：有后端个人额度耗尽证据才可使用个人兜底|B|
|40 撤回邀请|sent → bRev / decide|改：点前确认，只影响有效待领旧卡和该祝愿|C|
|41 邀请过期|invite → friends.invite(EXPIRED)|改：不可领取，提供历史或普通介绍入口|D|
|42 产品介绍卡|home → share-acquire|改：无私邀权限的普通入口，与21互不替代|D|
|43 付款未决|checkout → checkoutMessage/payment/recovery|改：只核查原单，不创建新单|A|
|44 找回|固定首页、session-stop、回访凭证|改：原微信找已有记录，保留求助路径|D|

**A / 首批验证**：`backend/tests/test_hope_frozen_visual.py::test_frozen_purchase_paths`，2026-12-24 本机独立 PostgreSQL 测试库与真实 Chrome，390×693 / 390×844 / 320×568。02 静态礼盒和三个示意人物从原图裁出（不含文字、数字或二维码），实际标题/动作/价格/信息均为 DOM。03 检查三个场景、父母可调回一份、随份数变更原报价、最多五份赠礼、变更清除确认、关闭返回再进入、最终仅一笔原模拟订单。支持只运行某一组不触外网、微信、Kimi、短信或生产。临时 PNG 不提交业务仓。

**B / 写愿望**：同文件 `test_frozen_studio_paths`。真实测试订单→授权→503保留原话→同一请求重试→有选项/自由回答→更正作为反馈而非另一道题的答案→保存500字→确认锁上→有余额则展示17，稍后仍可从15找回入口。36更换语气及取消未发请求已测；采用新稿与后端 #11 的提案/采用接口单独记录，不把未合并功能作为已交。

**C / 私人礼物与提醒**：`test_frozen_gift_paths` 的 `hope_frozen_gifts.cjs`。真实报价买方与独立接收身份、12字称呼、120字祝愿，制卡前后分别查看卡号；未领可撤回、已领不可撤、朋友零下单；自己愿望与只给邀请人的回赠分别可返回改，再同锁。16短信采用本地合成通道测试开→重开→撤→重开，不等于线上腾讯已发送；微信一次性授权另用 `test_browser_wechat_once` 模拟腾讯页面跳回，不访问外网。

**D / 一年后**：同一用例将真实本地测试库时钟调至周年再跑 `hope_frozen_open.cjs`。真实原问与旧答→今天回答→原愿望；收到的仅是列表，主动点开才请求读取。保存后来记录、再次读取、条件下重写；未领取的原邀请过期不再可领。42普通分享链接与原邀请私码隔离。44失去会话后不残留私密正文、固定首页重新登录。

**截图**：所有保留图对应 `HOPE_VISUAL_DIR/{原号}-390x693.png`；03分三个状态，43在320×568（另由独审核验390×693）。每张截图仅使用授权本地合成身份。实际组件：02/03/43在 `j/checkout.js`；08/11/13/38在 `j/folio-studio.js`；15–26、36、40–42在 `app.js`、`j-friends.js`、`j/folio.js`；27–33在 `j/folio-album.js` 与 `j-mine.js`；统一样式 `j/folio.css`。01/44的会话/首次播放控制由 `app.js` 保留。生产不使用测试账户或画板样例文案。

补充验收：混合邀请（2份已领、1份待领、2份可送）、周年0/1/2封、下一封真实归属、36未选/已选/取消、21单独微信发送、普通链接与私邀隔离均使用合成账号和本地数据库。入口命令：`HOPE_BROWSER_SMOKE=1 pytest -q tests/test_hope_frozen_visual.py tests/test_hope_frozen_multiletter.py`。原始编号01/02/03/08/11/13/15–33/36/38/40–44都有运行截图，不含被取消的12个独立画面。以上为开发证据，不代替两轮独立验收或线上验收。

**与其他开发线的边界**：过期邀请只要渠道明确返回 EXPIRED，就用41显示不能领取；若没有日期、姓名或版本，就不显示这些字段，不追加任何查询。其他状态不借此推断为过期。当前视觉基线不是PR #11。其实际进入主线后须检查36换语气的明确采用/拒绝与写入版本、29及30过时旧题/简析不可见、22/32对获授权内容的举报，以及27订单级删除再次申请；不得以临时合树或回归通过替代实际双审。

## 共用字体与内容版本

冻结参考PNG没有原始字体元数据/矢量源，不能宣称与其字体文件逐字节一致。当前对公开的固定界面文案采用同一份本地字形文件；冻结32张原图在本机 Vision OCR，合并三组静态文案与独立审核同文夹具、常用姓名字符，不使用任何线上私密愿望、姓名或业务数据。字库逐字形可核验，稀有/字体源本身没有的动态字符使用宋体或楷体系本地回退，不显示假的字。

- Noto Serif SC 400，Adobe © 2017–2024，Google Fonts 官方交付：`https://fonts.gstatic.com/s/notoserifsc/v36/H4cyBXePl9DZ0Xe7gG9cyOj7uK2-n-D2rd4FY7SCqyWv.ttf`，SHA256 `a513b97fa1503422d78ee1f40415db736926e2d0d8d99701bdcede8cf6f6058e`。
- Noto Serif SC 600，同源官方交付：`https://fonts.gstatic.com/s/notoserifsc/v36/H4cyBXePl9DZ0Xe7gG9cyOj7uK2-n-D2rd4FY7RcrCWv.ttf`，SHA256 `a296d053443fb478924d9d7ef3b57054ac791acab0b1f48f56e1028478911562`。
- Ma Shan Zheng 400（MaShanZheng Project Authors © 2018），Google Fonts 官方交付：`https://fonts.gstatic.com/s/mashanzheng/v18/NaPecZTRCLxvwo41b4gvzkXaRMQ.ttf`，SHA256 `7aeadc89ef360fd53085a83a08c0062b08dae43d0b70c367c4170bf1f1f53696`。

三份TTF均为明确 SIL Open Font License 1.1；衍生字体更名 Hope Folio Serif / Hand，保留原版权许可，源码仓仅保存使用的子集及原许可 `backend/app/hope/static/j/assets/OFL.txt`。实际固定字1069项；Serif每重量核心475映射、附加595映射，核心60064/60788字节，附加109768/111396字节。Hand核心146映射28852字节、附加869映射329876字节；源缺失个别生僻姓名字及少数特殊标点，原可靠字体回退不禁止。具体每文件真实 cmap、字节及SHA见 [frozen-folio-font-manifest.json](frozen-folio-font-manifest.json)。可复现构建 `backend/scripts/build_folio_font_subset.py --sources <已校验原TTF目录>`（仅离线、需要 fontTools 与 Brotli），输入 [frozen-folio-font-characters.txt](frozen-folio-font-characters.txt)。生成源哈希不符直接拒绝。首屏预载仅三份核心字体；附加字库用互补 unicode-range 按需要加载。后端沿已有不可变资源版本发 CSS/字体/插画，不为私人内容扩大缓存。

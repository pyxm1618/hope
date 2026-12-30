# 时光存折 · 用户端视觉还原登记

参考包 SHA-256 `593bdb0cef211afff15a27fffb2914a0be3c08ce48bdff3ca36a2d9033413e9a`。2026-12-24 冻结，共 44 个原编号、32 份参考图。以下仅列现行画面与核对项，编号不代表路由。姓名、日期、回答与二维码以实际数据为准。

|原号及含义|核对位置|业务约束|分组|
|---|---|---|---|
|01 首次扫码|海报 → daylight 电影|限有效直扫新客。点按后有声播放，实际起播才登记并显示静音和跳过|A|
|02 购买介绍|checkout/j-front|无声音开关或常驻底栏。点按进入选择，不下单|A|
|03 选择送给谁|checkout/j-order|情侣送 1 份，父母送 2 份，挚友送 3 份，挚友为两个女孩。下方只放调节和下一步|A|
|04 多人|原更多人数选择器|并03：步进器覆盖所有实际档位，不产生邀请对象|A|
|05 开封日期|原只读字段 unlock-date、calendar|并03：显示动态只读日期，后端报价仍校验|A|
|06 确认订单|回访码确认框 j-review|核实期限、AI 处理、售后限制、协议和总金额。主动勾选已保存，必要时另行确认重复购买|A|
|07 第一句写给谁|购买成功后→studio|不加额外选择，按实际授权席位进入08|A（已付→输入）|
|08 写愿望|studio/opening → ai/turn|直接输入，有名额可先送礼。去掉下方的重复截止提示|B|
|09 AI 授权|并入起笔页操作|付款和领取前说明范围，点「请 AI 帮我理一理」提交。没有独立弹窗，仅保存不外发|B|
|10 键盘态|原输入/原生键盘|沿用08内真实触控输入，不做独立页|B|
|11 追问|studio/questioning|一题三个回答，支持自己回答、上一题、直接写愿望|B|
|12 追问另一态|studio/questioning|并11：不固定必须跑足三轮|B|
|13 正文|studio/ready|改：正文真实输入可存、锁；第一席/受赠席不同出口|B|
|14 二次封存|btn-confirm-seal / decide|并13/25，保留必要明确确认、不可提前开封|B|
|15 锁好了|studio/sealed|包装不可跳过，小金锁与开封页一致，礼盒下显示真实开封日|C|
|16 提醒|封存后或隐私政策内管理|按本人、按笔设置或取消微信及短信提醒，展示回访码，不虚构已关注|C|
|17 还想起了谁|sealed → sent，按剩余可用席位|改：出现条件和取消入口都保留|B|
|18 写祝福|礼物管理 → 写祝福|必填，解除 120 字限制，隐藏字数角标和常规保存状态。失败明示|C|
|19 称呼与落款|制卡预览|称呼和署名各 1–12 字|C|
|20 制卡前核对|称呼与落款 → 核对完整信件|显示称呼、祝福与落款。确认成功后才封信并生成邀请卡|C|
|21 私人邀请卡|sent → showShareCard(kind=invite)|改：实际私信链接和码，只私发；不展示祝愿正文|C|
|22 收到私邀|invite → friends.invite|改：实名展示仅限实际授权字段，不提前展示正文|C|
|23 免费领取|邀请卡内|领取前可查协议和隐私政策，点「立即领取」即绑定当前微信，无二次确认或收费|C|
|24 回信|受赠席封存流程 reply|改：回赠仅给原邀请人，1–120 字|C|
|25 一起锁好|受赠席 seal 执行前核对|改：本人愿望+回赠同锁，防重复/过时提交|C|
|26 邀请记录|买家查看已制卡名额|待领可打开原卡再次私发，已领取仅查看领取信息|C|
|27 我的愿望|本人回访 → 订单|自购与获赠上下翻阅，按状态继续写、送礼或开封。待核时优先查原单，提醒与删除从隐私政策进入|D|
|28 一年后回访|home arrival → unlock|改：已到期状态，不额外造日期|D|
|30 打开愿望|周年开封|直接展示封存原文，保留标点、换行和缩进，长文可滚动|D|
|31 收到的来信|unlock → 权限过滤的 sealed note 列表|改：0/1/N，不固定收件人|D|
|32 拆开来信|unlock → 受权 note open|改：不提前看下一封；下一封必须实际可开|D|
|34 稿不合适|studio/feedback|并11：保留修改/重问和原稿，取消独立屏|B|
|35 从原话中挑一句|studio/phrases|并13：保留本席授权原话与显式选择，不盲替换|B|
|37 换话题确认|restartGuide → decide|不设独立页，重启破坏性动作保留明确确认|B|
|38 暂时没连上|studio/paused|改：暂时失败留原话，重试同一次；与全局不足、额度耗尽区分|B|
|39 个人上限|studio/paused 或 ready|并13：有后端个人额度耗尽证据才可使用个人兜底|B|
|41 邀请过期|invite → friends.invite(EXPIRED)|改：不可领取，提供历史或普通介绍入口|D|
|42 产品介绍卡|普通产品分享|与私人邀请分开，不在「我的愿望」增加独立保存分享页|D|
|43 付款未决|checkout → checkoutMessage/payment/recovery|改：只核查原单，不创建新单|A|
|44 找回|固定首页、session-stop、回访凭证|原微信找已有记录。须核实无愿望且无订单才去新购介绍|D|

核对时使用[移动端回归](local-browser-smoke.md)的隔离环境。覆盖多张已制卡邀请、周年零封至多封来信、逐封授权、会话失效和微信私发。使用合成账号，按当前页面保存截图。

## 共用字体与内容版本

冻结参考PNG没有原始字体元数据/矢量源，不能宣称与其字体文件逐字节一致。当前对公开的固定界面文案采用同一份本地字形文件；冻结32张原图在本机 Vision OCR，合并三组静态文案与独立审核同文夹具、常用姓名字符，不使用任何线上私密愿望、姓名或业务数据。字库逐字形可核验，稀有/字体源本身没有的动态字符使用宋体或楷体系本地回退，不显示假的字。

- Noto Serif SC 400，Adobe © 2017–2024，Google Fonts 官方交付：`https://fonts.gstatic.com/s/notoserifsc/v36/H4cyBXePl9DZ0Xe7gG9cyOj7uK2-n-D2rd4FY7SCqyWv.ttf`，SHA256 `a513b97fa1503422d78ee1f40415db736926e2d0d8d99701bdcede8cf6f6058e`。
- Noto Serif SC 600，同源官方交付：`https://fonts.gstatic.com/s/notoserifsc/v36/H4cyBXePl9DZ0Xe7gG9cyOj7uK2-n-D2rd4FY7RcrCWv.ttf`，SHA256 `a296d053443fb478924d9d7ef3b57054ac791acab0b1f48f56e1028478911562`。
- Ma Shan Zheng 400（MaShanZheng Project Authors © 2018），Google Fonts 官方交付：`https://fonts.gstatic.com/s/mashanzheng/v18/NaPecZTRCLxvwo41b4gvzkXaRMQ.ttf`，SHA256 `7aeadc89ef360fd53085a83a08c0062b08dae43d0b70c367c4170bf1f1f53696`。

三份TTF均为明确 SIL Open Font License 1.1；衍生字体更名 Hope Folio Serif / Hand，保留原版权许可，源码仓仅保存使用的子集及原许可 `backend/app/hope/static/j/assets/OFL.txt`。实际固定字1069项；Serif每重量核心475映射、附加595映射，核心60064/60788字节，附加109768/111396字节。Hand核心146映射28852字节、附加869映射329876字节；源缺失个别生僻姓名字及少数特殊标点，原可靠字体回退不禁止。具体每文件真实 cmap、字节及SHA见 [frozen-folio-font-manifest.json](frozen-folio-font-manifest.json)。可复现构建 `backend/scripts/build_folio_font_subset.py --sources <已校验原TTF目录>`（仅离线、需要 fontTools 与 Brotli），输入 [frozen-folio-font-characters.txt](frozen-folio-font-characters.txt)。生成源哈希不符直接拒绝。首屏预载仅三份核心字体；附加字库用互补 unicode-range 按需要加载。后端沿已有不可变资源版本发 CSS/字体/插画，不为私人内容扩大缓存。


## A 组严格对照与素材交付

逐页用实际 DOM 核对。首次海报与影片分开检查，三联参考按真实状态逐屏验收。320 像素短屏和 390 像素常规屏分别检查键盘、字体回退、加载失败与二维码。模拟结果不能替代微信真机验收。

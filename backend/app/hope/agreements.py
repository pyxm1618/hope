"""Versioned H5 texts. Keep signed editions immutable, including the historical checkout notices."""
from __future__ import annotations

import hashlib
from pathlib import Path
from html import escape
import json

from fastapi import HTTPException
from fastapi.responses import HTMLResponse, PlainTextResponse

from .config import AFTER_SALES_TERMS_VERSION

VENDOR_VERSION = "HOPE_VENDOR_V2_2026"
PRIVACY_VERSION = "HOPE_PRIVACY_V3_2026"
IDENTITY = "北京元漫科技有限公司（时光存折运营方）"
WEBSITE = "https://yuanmankeji.com/#contact"
CONTACT = ("付款人可从原订单申请售后，收礼人可在隐私政策中选择「管理提醒与个人信息」联系运营方。无法登录、没有订单或涉及个人信息时，可使用元漫科技官网“联系我们”"
           "公布的公司邮箱，主题写“时光存折”和事项。请勿发送密码、验证码、完整支付凭据或愿望正文。"
           "联系入口 https://yuanmankeji.com/#contact")
DATES = "2026 年 12 月 30 日修订。发布后施行，不追溯减损原有权益。"
SUMMARY = ("付款成功后 30 天内，首购者须封存自己的愿望，朋友须领取。加送只含朋友名额。朋友从首次领取起另有 7 天完成愿望和回赠。"
           "封存后不可自行修改或提前查看。逾期仅未完成部分失效。因个人原因反悔、未使用、未领取或逾期，原则上不退款。依法或依约应退的除外。"
           "实际付款日次年同日北京时间零点免费开封。停服将提前通知并安排取回、继续履行或退款。")
SUPPORT_EMAIL = "xiaogailv@yuanmankeji.com"
BUYER = (
    ("一、服务与费用",
     "时光存折提供愿望梳理、封存、赠送和到期阅读服务。收礼人自愿领取，无须付款。推广人员无权代收费用、变更约定或查看私人内容。\n"
     "请在下单前核对所购份数、是否含本人名额和总价，有误可返回修改。订单提交成功时合同成立，经你确认的订单内容是本协议的一部分。付款成功后开通服务。一次付清，不自动续费。付款后本单份数固定，加送单独下单，不改变原订单。可申请开具发票。"),
    ("二、履行期限与开封",
     "自付款成功起 30 天内，朋友须领取礼物。如订单包含你本人的愿望，你也须在此期限内封存。每位朋友从首次领取起另有 7 天完成愿望和回赠。逾期仅未完成部分失效。旧订单的期限按原约定执行。\n"
     "封存后不能自行修改或提前查看。自实际付款日次年同月同日零时起可开封，不另收费。2 月 29 日对应次年 2 月 28 日。时间均为北京时间。"),
    ("三、赠送与保管",
     "请将邀请私发给指定朋友。称呼不能锁定收礼人，首位符合条件并确认领取的人取得名额。误发或被他人领取，请及时联系我们。\n"
     "每个人只能阅读自己的愿望。收礼人按期封存愿望和回赠后，双方才能在到期时读到彼此的祝福。请用原微信访问。无法登录时可联系核验，身份无法确认时不提供私人内容。提醒由本人自选，未收到不影响开封。开封后可回看，保存和删除规则见《隐私政策》。"),
    ("四、AI 与内容权益",
     "封存自己的愿望通常需要先用 AI 梳理。拒绝发送相关文字可能无法封存。AI 梳理有使用上限，达到上限后可自行写完。遇到故障请通过邮箱联系我们。草稿会自动保存，发送给 AI 的范围见《隐私政策》。\n"
     "AI 提问或建议旁标有“AI 生成”，内容可能有误，请自行核对。请勿恶意删除、伪造或篡改标识，对外发布时请依法声明。请勿冒用他人身份或提交违法、侵权内容。你保留原有内容权益，仅授权我们为履行本协议作必要使用。未经另行授权，我们不会用你的内容做公开宣传或自行训练模型。"),
    ("五、退款与补救",
     "我们按约提供服务后，仅因个人反悔、未使用、未送出、朋友未领取或个人逾期，原则上不予退款。依法或依约应退的除外。适用预付式消费司法解释且无法定例外时，消费者可自付款之日起 7 日内请求返还预付款本金。\n"
     "误扣、重复扣款核实后及时退还。因服务故障、内容丢失或未按期开封等未按约履行的，你可依法要求继续履行、补救、解除合同、退款或赔偿。\n"
     "付款人可从原订单或通过邮箱申请售后。我们核对履行情况及已退金额，说明退款依据、金额和范围。应退款项优先原路退还，不扣推广佣金。原路无法退回时另行核验办理。整单解除并全额退款后，未用名额和未领取邀请失效。已领取和已封存的权益分别核实。"),
    ("六、未成年人",
     "未成年人应在与其年龄、智力相适应的范围内使用，必要时由监护人代理或同意。不满 14 周岁请勿自行提交信息或领取礼物，请监护人先联系我们。"),
    ("七、变更与停止服务",
     "重要变更将提前提示，依法需要时重新征得同意。新版不追溯减损原有权益。终止经营时，我们将依法提前公示并通知用户，安排取回可读内容。未到期订单按约履行，无法履行的依法退款并承担相应责任。"),
    ("八、责任与争议",
     "双方依法承担各自的违约责任。因第三方原因造成我们违约的，我们依法向你负责。适用中国大陆法律。发生争议可协商、申请调解、向有关部门投诉或依法向有管辖权的人民法院起诉。"),
    ("联系我们", f"售后、发票或复核请发邮件至 {SUPPORT_EMAIL}。请勿发送密码、验证码或愿望正文。"),
)

VENDOR = (
    ("一、合作人与权限", "请核对本页编号和本人收款微信。摊主是本次登记的推广合作人。代表单位推广须取得有效授权并核实收款安排。仅可使用指定物料、如实介绍服务和引导顾客扫码。"),
    ("二、登记与生效", "确认提交即授权我们将当前微信登记为本编号的微信支付分账接收方，查询并核对本合作款项。不包括扣划你的零钱。申请提交成功时协议成立，核验、登记成功且编号启用后才可推广。登记待确认时请勿重复绑定。"),
    ("三、推广边界", "不得代收代退、代顾客操作、另行加价、承诺收益或永久保存、保证提醒送达、索取验证码、冒用身份、发展下级代理、刷单或串通退款。顾客通过官方页面付款和申请售后。"),
    ("四、每单如何计佣", "顾客直接扫描有效推广码，在该次扫码资格有效的 30 分钟内创建归属本编号的新购订单，并在订单有效期内付款成功，每笔合资格订单佣金 3 元。10 元和 30 元订单均为 3 元，不按人数或比例计算。一次扫码资格只计一单，原单续付不重复计佣。"),
    ("五、不计佣情形", "自然访问、普通分享链接购买、领取礼物、加送、自购、未支付、虚假交易和经核实无真实推广事实的订单不计佣。不得擅自复制、转借、替换或散发推广码。归属有争议时共同核对扫码、订单、支付和双方提交的其他证据。"),
    ("六、到账与税费", "符合条件的订单由我们自动申请微信分账，无需提现。正常情况下，预计自付款成功起 3 分钟内转入微信零钱。实际时间受渠道处理、售后或异常核实影响，以到账记录为准。发起和受理均不等于到账，按对应收款人的成功记录核实。可在工作台逐单对账。渠道异常时我们核对、通知并依法解决，不免除应付义务。双方依法据实入账、纳税，依法应扣缴时由扣缴义务人办理并提供凭证。"),
    ("七、顾客退款", "分账前已全额退款且确认未分出的，不计佣。退款或分账仍在途时先查明结果。部分退款复核剩余权益与可分额度，仍符合计佣条件的按每单 3 元结算。已正常到账的个人佣金不因普通售后追回，公司承担该笔费用。错付、无权取得或因违规产生的佣金按下一条处理。不得因佣金处理影响顾客依法应得退款。"),
    ("八、异常款项与赔偿", "有具体异常证据时可暂缓结算争议部分并说明理由、金额和复核渠道，不影响无争议款项。查明重复付款、错付或不应计佣的，摊主应返还无权取得的部分。因虚假宣传、刷单、串通骗佣等违约造成损失的，依法按实际损失及因果关系追偿，不重复受偿。抵销须有合法依据并依法通知。"),
    ("九、对账复核", "可凭工作台查询编号或核验身份后向我们提出异议。3 个工作日内首次反馈，复杂事项说明原因并每 7 个工作日更新进度，结论说明依据，误判及时更正并补付。"),
    ("十、保密与风险报告", "仅为对账使用必要记录。不得识别、另行联系顾客或传播交易资料。激活码、核对码限本人按指引使用。发现泄露、冒领、错绑或收款异常，应立即停止相关推广并联系管理员。登记和结算所需信息见隐私政策。"),
    ("十一、暂停与退出", "一个微信同时只能绑定一个有效编号。遗失、换人或变更收款微信时，联系管理员停用并核验，按需作废旧码、另发新码，不改写历史归属。重大违规或账户风险可暂停新增推广并通知复核。双方均可通知终止后续合作，撤下物料、清理资料并结清已发生款项。保密、对账与依法追偿义务继续有效。"),
    ("十二、变更和争议", "重要变化应提前提示并就后续合作重新确认。双方按有效证据核对款项，违约方依法承担责任。适用中国大陆法律，双方可协商、调解或向有管辖权的人民法院起诉。"),
)
PRIVACY = (
    ("一、适用范围",
     "我们是时光存折的个人信息处理者。本政策适用于访问者、购买人、收礼人和推广人员。我们在订立和履行你参与的合同、履行法定义务所需的范围内处理信息。需要同意的事项由本人决定，不能由赠送人代为同意。"),
    ("二、我们处理哪些信息",
     "登录与找回。通过微信授权获得本服务的用户标识，结合扫码来源、会话标记、访问时间和必要的安全记录核对身份、防止重复交易。无法核验时不能下单、领取或查看私人内容。\n"
     "下单与售后。记录订单及交易编号、份数、金额、时间、协议版本、支付与退款结果和你提交的材料，用于交付、对账和处理争议。\n"
     "愿望与赠礼。为保留进度，愿望、问答、祝福及回赠的未发送文字也会加密保存到服务器。称呼、署名、邀请关系和领取状态用于制作邀请和交付。打开邀请的人可能看到称呼和署名。建议使用昵称。付款人不能查看朋友的愿望。生效的祝福只交付给对应收件人。\n"
     "提醒。你可按单分别开启或取消微信、短信提醒。微信提醒使用微信标识、订阅及必要的关注状态、订单和开封日期。短信使用手机号、验证码核验记录、发送时间和回执。只用于验证和开封提醒。不开启或取消均不影响开封。\n"
     "推广结算。为核验资格、结算和处理异议，记录推广人员的微信标识、摊位编号、核验及绑定记录、归属订单、收款关系和结算状态。推广人员可见所涉订单的查询编号、时间、金额、分账和退款状态，看不到愿望正文。"),
    ("三、何时发送给 AI",
     "自动保存草稿不会触发 AI 梳理。你主动请求梳理或发送回答时，我们通过接口发送这份愿望的相关文字及必要的上下文，接收问题和建议。不会另附微信标识、手机号、祝福或回赠。请勿把这些信息写入发送的文字。你可以停止发送。未经梳理可能无法封存。\n"
     "AI 服务由杭州深度求索人工智能基础技术研究有限公司提供，联系邮箱为 privacy@deepseek.com。该公司通过接口处理输入和输出，并按其开放平台政策开展安全防护。该政策说明，除另有书面约定外，输入和输出经加密、去标识化后，可能用于模型训练、评估和改进。同意梳理不包含对非必要训练的授权。你可向我们或该公司提出异议。"),
    ("四、其他服务提供方",
     "深圳市腾讯计算机系统有限公司通过微信接口处理微信标识、所选分享内容、订阅状态和通知参数，提供登录、分享和提醒。可从微信“帮助与反馈”联系。\n"
     "财付通支付科技有限公司通过支付接口处理微信支付标识、商户、订单、金额、交易及收款关系，办理支付、退款和结算。客服电话 95017。\n"
     "腾讯云计算（北京）有限责任公司提供计算、存储和短信服务，托管业务记录及加密内容。使用短信时，短信服务商和对应运营商处理号码、模板参数和发送结果。腾讯云客服电话 4009100100。\n"
     "我们约定并监督受托处理的范围。向其他独立处理者提供个人信息的，依法告知并取得所需的单独同意。"),
    ("五、保存与安全",
     "信息在中国大陆处理和存储。若需向境外提供，将先依法履行相应手续。我们通过身份验证、加密和访问限制保护信息。发生泄露、丢失等事件时及时补救，依法报告并通知。\n"
     "会话凭证到期失效。草稿更新时替换，封存、失效或删除时清理对应草稿。为供开封和回看，我们保管已生效内容，直至依法删除、你结束保管或服务终止，以先发生者为准。既有历史内容按原约定处理。\n"
     "提醒号码加密保存，在退订、无可提醒内容或发送处理结束后清理。发送状态不明时，核对期最长为提交后 24 小时。交易、售后、结算和操作凭证保留至履约、争议处理及法定留存期届满。届满后删除或匿名化。暂不能删除的，仅存储并采取必要的安全保护措施。"),
    ("六、敏感信息与儿童",
     "请勿填写不必要的身份、健康、金融或行踪信息。结算涉及的金融账户信息仅用于核验收款和结算，泄露可能造成财产损失，不提供必要信息将无法收款。处理敏感信息时，我们说明必要性和影响，采取严格保护并依法取得单独同意。\n"
     "不满 14 周岁请勿自行提交信息。监护人请先联系我们。我们依法取得监护人同意并采取专门保护措施后方可处理儿童信息。发现误提交的，可申请限制处理或删除。"),
    ("七、你的权利与联系方式",
     "你有权依法查阅、复制、更正、补充个人信息，限制或拒绝处理，撤回同意，要求删除、注销账号或在符合法定条件时转移个人信息。撤回不影响此前依法进行的处理。删除可能影响双方祝福，不会一并删除他人的独立记录。\n"
     "如需行使上述权利、取消提醒或投诉，请发邮件至 "
     f"{SUPPORT_EMAIL}，说明事项即可。请勿发送密码、验证码或愿望正文。我们核验必要信息后依法及时处理，拒绝时说明理由。你可申请复核、向有关部门投诉或依法起诉。"),
    ("八、政策更新",
     "重要变更会事先告知。基于同意处理的信息，如处理目的、方式或种类改变，我们将重新征得你的同意。"),
)

# The historical texts are transcription of the original offer, not new promises.
V3_NOTICE = '本服务为定制化数字封存体验，实际付款后全员共用 72 小时，每人须与 AI 梳理自己的愿望，邀请双方须互写祝愿，封存后不可更改，不支持自助无理由退款；逾期未填写或未送出名额不自动退款。如遇重复扣款、误扣、系统故障、未按约交付或依法应处理的情形，可随时在订单页发起申诉，我们将逐单核实处理。保存、退出与停止服务：实际付款日次年同月同日北京时间零点免费开封（闰日对应 2 月 28 日），开封后不会在当天清空；服务存续期间可保留历史记录，也可从「我的存折」申请删除自己的私密内容。无法代删他人独立记录，交易记录依法留存。如需要停止服务，将提前通知取回方式，并为未到期订单安排履约或售后。'
V4_NOTICE = '付款后 30 天内，请写完自己的愿望，并让朋友领取礼物。每位朋友从领取起有 7 天写完愿望和回赠。每人须与 AI 梳理愿望。封存后不可更改，不支持自助无理由退款。逾期未领取或未完成的部分失效，不自动退款。如遇重复扣款、误扣、系统故障、未按约交付或依法应处理的情形，可随时在订单页发起申诉，我们将逐单核实处理。保存、退出与停止服务：实际付款日次年同月同日北京时间零点免费开封（闰日对应 2 月 28 日），开封后不会在当天清空；服务存续期间可保留历史记录，也可从「历史记录」申请删除自己的私密内容。无法代删他人独立记录，交易记录依法留存。如需要停止服务，将提前通知取回方式，并为未到期订单安排履约或售后。'
PURCHASE_EDITION = {"HOPE_AFTERSALES_V5_2026": "purchase-v5", "HOPE_AFTERSALES_V6_2026": "purchase-v6",
                    AFTER_SALES_TERMS_VERSION: "purchase-v7", "HOPE_AFTERSALES_V4_2026": "purchase-v4",
                    "HOPE_AFTERSALES_V3_2026": "purchase-v3"}
AI_POLICY = "https://cdn.deepseek.com/policies/zh-CN/deepseek-open-platform-privacy-policy.html"
DOCUMENTS = {
    "purchase-v7": ("用户协议", AFTER_SALES_TERMS_VERSION, BUYER),
    "vendor-v2": ("摊主推广协议", VENDOR_VERSION, VENDOR),
    "privacy-v3": ("隐私政策", PRIVACY_VERSION, PRIVACY),
    "purchase-v4": ("购买规则（历史版本）", "HOPE_AFTERSALES_V4_2026",
                    (("一次付清，不自动续费。", V4_NOTICE),)),
    "purchase-v3": ("保存与售后说明（历史版本）", "HOPE_AFTERSALES_V3_2026",
                    (("自己固定一份，也可以不送。人数和金额按本次选择确定，一次付清，不自动续费。晚领不顺延。", V3_NOTICE),)),
}
# Archived editions retain their original date, contact details and notice.
_ARCHIVE = json.loads(Path(__file__).with_name("agreements_20261229.json").read_text(encoding="utf-8"))
_ARCHIVE.update(json.loads(Path(__file__).with_name("agreements_20261230.json").read_text(encoding="utf-8")))
for key, page in _ARCHIVE.items():
    DOCUMENTS[key] = (page["title"], page["version"], page["sections"])

OPERATOR = (
    ("运营方及个人信息处理者", "北京元漫科技有限公司"),
    ("经营地址", "北京市昌平区西关路20号1号楼11层1-1206"),
    ("网站备案", "京ICP备2024069371号-3"),
    ("售后和个人信息申请", f"{SUPPORT_EMAIL}\n付款人也可从原订单申请售后。请勿发送密码、验证码或愿望正文。"),
)


def _sections(key):
    title, version, sections = DOCUMENTS[key]
    if key in _ARCHIVE:
        return sections
    if key in {"purchase-v3", "purchase-v4"}:
        return ((title, version), *sections)
    if key == "vendor-v2":
        return ((title, f"{IDENTITY}\n{version}　{DATES}"), *sections, ("联系我们", CONTACT))
    return ((title, f"{IDENTITY}\n{version}　{DATES}"), *sections)


def text_copy(key):
    return "\n\n".join(f"{title}\n{body}" for title, body in _sections(key)) + "\n"


def _link(url, title):
    return f'<a href="{url}" rel="noreferrer" target="_blank">{title}</a>'


def article(key):
    sections = OPERATOR if key == "operator" else _sections(key)
    labels = ""
    if key not in {"operator", "purchase-v7", "privacy-v3"}:
        labels = f'<a download href="/h5/legal/{key}.txt">下载全文</a>　<a href="/h5/legal/operator" data-legal>主体信息</a>'
    edition = DOCUMENTS[key][1] if key != "operator" else "operator"
    paragraphs = []
    for i, (heading, content) in enumerate(sections):
        if i == 0 and key != "operator":
            # The title is supplied by the containing sheet or public page.
            content = content.replace(edition, f"第 {key.rsplit('-v', 1)[1]} 版", 1)
        else:
            paragraphs.append(f'<h3>{escape(heading)}</h3>')
        if key == "operator" and heading == "网站备案":
            paragraphs.append('<p>' + _link("https://beian.miit.gov.cn/", escape(content)) + '</p>')
        elif key in {"purchase-v7", "privacy-v3"}:
            for line in content.splitlines():
                paragraphs.append(f'<p>{escape(line)}</p>')
        else:
            paragraphs.append(f'<p>{escape(content)}</p>')
    body = "".join(paragraphs)
    body = body.replace(WEBSITE, _link(WEBSITE, "元漫科技官网 · 联系我们")).replace(
        AI_POLICY, _link(AI_POLICY, "AI 开放平台隐私政策"))
    actions = f'<div class="legal-actions">{labels}</div>' if labels else ""
    if key == "purchase-v7":
        body += '<p><a download href="/h5/legal/purchase-v7.txt">下载协议</a></p>'
    return f'<div class="legal-copy" data-edition="{escape(edition)}">{actions}{body}</div>'


def _page(key):
    title = "主体信息" if key == "operator" else DOCUMENTS[key][0]
    related = ""
    if key not in {"purchase-v7", "privacy-v3", "operator"}:
        related = ('<nav aria-label="相关文件"><a href="/h5/legal/purchase-v7">用户协议</a>'
                   '<a href="/h5/legal/vendor-v2">摊主推广协议</a>'
                   '<a href="/h5/privacy">隐私政策</a><a href="/h5/legal/operator">主体信息</a></nav>')
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="referrer" content="no-referrer"><title>{title} · 时光存折</title>
<link rel="stylesheet" href="/h5/static/legal.css"></head>
<body class="legal-public"><main><header>时光存折</header><h1>{title}</h1>
<article>{article(key)}</article>{related}</main></body></html>"""


def register_pages(app):
    @app.get("/h5/privacy")
    def privacy_policy():
        return HTMLResponse(_page("privacy-v3"))

    @app.get("/h5/legal/{key}")
    def public_agreement(key: str):
        if key.endswith(".txt") and key[:-4] in DOCUMENTS:
            return PlainTextResponse(text_copy(key[:-4]), headers={"Content-Disposition": f'attachment; filename="hope-{key}"'})
        if key != "operator" and key not in DOCUMENTS:
            raise HTTPException(404, "找不到这个版本的文件")
        return HTMLResponse(_page(key))


def attach_to_pages(pages):
    for name in ("index.html", "stall_bind.html", "code_activation.html"):
        page = pages[name]
        pages[name] = page.replace("</head>", (
            f'<meta name="hope-vendor-terms" content="{VENDOR_VERSION}">'
            f'<meta name="hope-buyer-terms" content="{AFTER_SALES_TERMS_VERSION}">'
            '</head>'
        )).replace("<!-- HOPE_VENDOR_TERMS -->", article("vendor-v2")).replace(
            "<!-- HOPE_BUYER_TERMS -->", article("purchase-v7"))


def record_acceptance(conn, now, user_id, key, resource, resource_id, action):
    # One event per successful new action. Do not record text, invitation tokens or payment details.
    proof = {"version": DOCUMENTS[key][1], "sha256": hashlib.sha256(text_copy(key).encode()).hexdigest(),
             "privacy_notice": PRIVACY_VERSION, "action": action}
    conn.execute("""INSERT INTO audit_events
        (actor_type,actor_id,event_type,resource_type,resource_id,metadata_json,created_at)
        VALUES ('USER',%s,'TERMS_ACCEPTED',%s,%s,%s::jsonb,%s)""",
        (str(user_id), resource, str(resource_id), json.dumps(proof), now))

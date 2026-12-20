// 固定画稿，文案和数字仅来自下列样例。与付款和愿望表单不共享状态。
(() => {
  const gallery = document.querySelector('.gallery');
  const icon = (name) => '<i data-icon="' + name + '"></i>';
  const gift = '<div class="package" aria-hidden="true"></div>';
  const qr =
    '<img class="sample" width="84" height="84" src="assets/sample-code.svg" alt="不含链接的样码">';
  const lock = '<span class="locked">' + icon('key') + '仅自己可见</span>';
  const seam = '<div class="seam">' + icon('floret') + '</div>';
  const label = (text) => '<div class="ornament">' + text + '</div>';
  const sub = (text) => '<p class="explain">' + text + '</p>';
  const ink = (text) => '<p class="hand">' + text + '</p>';
  const action = (word, id) => '<a href="#' + id + '">' + word + icon('right') + '</a>';
  const line = (a, b) => '<div class="fieldline"><span>' + a + '</span><b>' + b + '</b></div>';
  const tag = (text) => '<span class="tag">' + text + '</span>';
  const heading = (a, b) => '<div class="salute"><h3>' + a + '</h3><p>' + b + '</p>' + gift + '</div>';
  const ticket = (body) => '<section class="slip">' + body + '</section>';
  const stamp = (mark) => '<div class="postmark"><span>' + icon(mark) + '<em>HOPE</em></span></div>';
  const write = (a, b) => '<div class="message"><h4>' + a + icon('quill') + '</h4>' + ink(b) + '</div>';
  const total = (a, b) => '<div class="bigvalue"><small>' + a + '</small>' + b + '</div>';
  const block = (title, txt) => '<div class="info"><b>' + title + '</b><p>' + txt + '</p></div>';
  const neutral = (txt, ic) => '<div class="hint">' + icon(ic || 'key') + txt + '</div>';
  const no = (n) => String(n).padStart(2, '0');
  let number = 8;
  let group = '';
  function page(caption, title, top, inner, first, last, style = '', when = '2026.12.31') {
    const n = ++number;
    const act = (opt, cls) =>
      opt
        ? '<a class="' +
          cls +
          '" href="#' +
          opt[1] +
          '">' +
          opt[0] +
          (opt[2] === false ? '' : icon(cls === 'primary' ? 'arrow' : 'right')) +
          '</a>'
        : '';
    const isFree = style.includes('free');
    const paper = isFree ? inner : '<div class="paper">' + inner + '</div>';
    gallery.insertAdjacentHTML(
      'beforeend',
      '<section id="j' +
        n +
        '" class="tile" data-group="' +
        group +
        '" data-when="' +
        when +
        '" aria-label="' +
        no(n) +
        ' ' +
        caption +
        '">' +
        '<article class="j-screen additional ' +
        style +
        '"><header class="bar"><a class="back" href="#' +
        group +
        '">' +
        icon('back') +
        '返回</a><h2>' +
        title +
        '</h2>' +
        (top.startsWith('<') ? top : '<span>' + top + '</span>') +
        '</header>' +
        paper +
        '<footer class="actions">' +
        act(first, 'primary') +
        act(last, 'secondary') +
        '</footer></article></section>',
    );
  }

  // J 09–12 · 购买人的三份礼物
  group = 'send';
  function mail(name, way, state, tip, cta, to, emblem) {
    return ticket(
      stamp(emblem) +
        '<h4>给 <b>' +
        name +
        '</b></h4><p>' +
        way +
        '　·　' +
        state +
        '</p><div class="slipbottom"><span>' +
        tip +
        '</span>' +
        action(cta, to) +
        '</div>',
    );
  }
  page(
    '送出管理',
    '我送出的愿望',
    '',
    heading('还有 1 份等领取', '共同开封日　2027.12.31') +
      mail('小满', '请你写', '未使用', '已附一张密封便笺', '再次邀请', 'j11', 'mail') +
      mail('阿宁', '请你写', '已使用', '对方已领取', '写张便笺', 'j14', 'quill') +
      mail('阿川', '我替你许', '已使用', '已封好，暂未送出', '开封日送', 'j15', 'gift') +
      neutral('2027.01.01 21:30 前领取并写完', 'clock2') +
      sub('到时未领取的邀请失效，已封好的礼物会保留。'),
    ['回到我的愿望', 'j21'],
    null,
    'free posted',
  );
  page(
    '写邀请',
    '请你一起许愿',
    action('换方式', 'j12'),
    label('留一份给你') +
      '<h3>小满，和我一起<br>写给明年吧。</h3>' +
      line('收件人备注', '小满') +
      line('我的署名', '小林') +
      write('夹一张密封便笺 · 可选', '去海边看日出那次，<br>你说的话，我一直记得。') +
      neutral('便笺到开封日才能读。') +
      sub('只发给本人。第一位确认领取的人将使用这份名额，领取前可以换人。'),
    ['生成私人邀请卡', 'j11'],
    ['我替对方许愿', 'j12'],
    'stationery',
  );
  function postcard(title, body, kind, extra) {
    return (
      label(kind) +
      '<h3>' +
      title +
      '</h3><div class="cardgift">' +
      gift +
      '</div>' +
      sub(body) +
      '<div class="coded">' +
      qr +
      '<div><b>' +
      extra +
      '</b><p>开封日 · 2027.12.31</p></div></div>'
    );
  }
  page(
    '私人邀请卡',
    '请你写',
    '仅私发',
    postcard(
      '小满，见字如面。',
      '这份礼物，我已经付好了。<br>请在 1 月 1 日 21:30 前领取并写完。',
      '小林的邀请',
      '微信扫码领取',
    ) + neutral('附一张密封便笺，明年再拆。'),
    ['查看邀请卡', 'j13'],
    ['换人或撤回', 'j9'],
    'postcard',
  );
  page(
    '代写礼物',
    '替朋友许愿',
    lock,
    label('写给阿川') +
      '<h3>我希望你……</h3>' +
      write('用自己的话写', '能去那座一直想去的城市，<br>在喜欢的小店里，<br>过一个慢悠悠的下午。') +
      line('署名', '小林') +
      line('什么时候送', '开封日再送') +
      sub('封好后占用一份名额。阿川不用再写。这份礼物会一直留在「我送出的愿望」里。'),
    ['确认并封存礼物', 'j9'],
    ['改为现在送出', 'j15'],
    'stationery',
  );

  // J 13–16 · 收件人
  group = 'receive';
  page(
    '收到邀请',
    '一份邀请',
    '',
    label('小林 请你') +
      '<h3>今晚，许一个愿吧。</h3><div class="gift-stage"><div class="orbit"></div>' +
      gift +
      icon('star') +
      icon('star') +
      '</div>' +
      '<h4>这份礼物，我已经付好了。</h4>' +
      sub('2027.01.01 21:30 前领取并写完<br>2027.12.31 各自免费开封') +
      seam +
      neutral('点开不会占用名额，确认领取后绑定当前微信。'),
    ['确认领取，开始写', 'begin'],
    ['确认领取，先给小林留话', 'j14'],
    'arrival',
  );
  page(
    '互留便笺',
    '密封便笺',
    lock,
    label('给小林') +
      '<h3>明年，替我告诉你。</h3>' +
      write('只有小林会读到', '万一忘词了，就看第一排。<br>我会对口型。') +
      line('署名', '阿宁') +
      line('和愿望一起拆', '2027.12.31') +
      seam +
      sub('寄出后不能修改。即使已经封好自己的愿望，填写期内也能单独寄出这张便笺。'),
    ['确认寄出', 'j21'],
    ['先写自己的愿望', 'begin'],
    'stationery',
  );
  page(
    '收礼核对',
    '小林送来的礼物',
    '私密',
    label('写给阿川') +
      '<h3>确认是你，再拆开。</h3>' +
      sub('请让小林核对下方领取短码。<br>只有你们两人确认后，礼物才会交到你手上。') +
      '<div class="shortcode"><small>我的领取短码 · 示例</small><strong>7 3 8 1</strong>' +
      tag('等待赠送人确认') +
      '</div>' +
      line('开封日', '2027.12.31') +
      sub('不需要付款。邀请失效时，可以请小林重新发送。'),
    ['核对后，打开礼物', 'j16'],
    ['回到我的愿望', 'j21'],
    'verify',
    '2027.12.31',
  );
  page(
    '代写礼物开封',
    '小林的礼物',
    lock,
    stamp('gift') +
      '<h4>阿川，</h4>' +
      ink('我希望你能去那座<br>一直想去的城市，<br>在喜欢的小店里，<br>过一个慢悠悠的下午。') +
      '<div class="signature">小林<br><time>2026.12.31</time></div>' +
      seam +
      neutral('只有你和小林能读到这份礼物。'),
    ['收进我的愿望', 'j21'],
    ['我也想许一个愿', 'start'],
    'letter-open',
    '2027.12.31',
  );

  // J 17–20 · 同伴与圈外朋友
  group = 'friends';
  page(
    '提前分享',
    '分享这一句',
    '',
    label('先让谁读到？') +
      '<h3>毕业前，我想在台上<br>唱完自己写的那首歌。</h3>' +
      sub('只有你选中的人能提前看到这一句。<br>问答和分析始终只属于你。') +
      seam +
      line('阿宁 · 已领取', tag('已选择')) +
      line('小满 · 未领取', '暂不可选') +
      sub('改稿后，这次分享和回应会失效。对方已经看过的内容无法收回。'),
    ['仅分享给阿宁', 'j18'],
    ['保持私密', 'confirm'],
    'sharing',
  );
  page(
    '一句回应',
    '回应小林',
    '仅双方可见',
    label('小林想让你先读') +
      '<h3>毕业前，我想在台上<br>唱完自己写的那首歌。</h3>' +
      seam +
      write('现在就能看到的回应', '演出那天，<br>记得给我留个位置。') +
      sub('小林可以先封存，不用等你。想明年才让对方看到的话，可以另寄便笺。'),
    ['把回应交给小林', 'j21'],
    ['寄一张密封便笺', 'j14'],
    'stationery',
  );
  page(
    '免费祝福卡',
    '请朋友留句祝福',
    '可转发',
    postcard(
      '给明年的我，留句话。',
      '明年拆开愿望的时候，<br>我也想读到你写下的那一句。',
      '来自小林',
      '免费写一句祝福',
    ) + neutral('不占许愿名额，不显示愿望正文。'),
    ['查看祝福卡', 'j20'],
    ['查看封存纪念票', 'sealed'],
    'postcard',
  );
  page(
    '写免费祝福',
    '给小林的祝福',
    '举报',
    label('免费留一句话') +
      '<h3>等小林拆开时，<br>也会读到你的心意。</h3>' +
      write('写给小林', '希望你明年这个时候，<br>已经唱过好多次了。') +
      line('署名', '青禾') +
      line('开封时间', '2027.12.31 00:00') +
      sub('不用付款，不会占用小林的名额。封好后，小林只知道收到了一份祝福。'),
    ['免费封好祝福', 'j32'],
    ['我也想许愿', 'start'],
    'stationery',
  );

  // J 21–24 · 保存、找回和回看
  group = 'mine';
  function archive(state, date, text, button, target, mark) {
    return ticket(
      '<div class="archive-row">' +
        icon(mark) +
        '<span>' +
        state +
        '</span><time>' +
        date +
        '</time></div><div class="slipbottom"><span>' +
        text +
        '</span>' +
        action(button, target) +
        '</div>',
    );
  }
  page(
    '我的愿望',
    '我的愿望',
    action('订单', 'j25'),
    heading('今晚的礼物', '用原微信就能找回') +
      archive('已封存', '2027.12.31 开封', '收到 2 份祝福', '查看纪念票', 'sealed', 'key') +
      archive('待填写', '01.01 21:30 截止', '来自好友的邀请', '继续写', 'begin', 'pen') +
      archive('可以拆了', '2026.12.31', '去年的礼物', '打开', 'j23', 'openletter') +
      archive('已开封', '2025.12.31', '我记录了一段后来', '回看', 'j24', 'bookmark') +
      neutral('可保存回访凭证，也可订阅短信提醒。', 'bell'),
    ['我送出的愿望', 'j9'],
    ['我的摊位', 'j34'],
    'free archive',
  );
  page(
    '短信订阅',
    '开封提醒',
    lock,
    label('只在开封日提醒一次') +
      '<h3>2027.12.31<br>记得回来拆礼物。</h3>' +
      sub('只提醒你自己。号码不会给同伴或摊主。') +
      seam +
      line('手机号', '请输入本人手机号') +
      line('验证码', tag('获取验证码')) +
      block('不留手机号也能打开', '保存封存纪念票。到那天，用原微信扫码进「我的愿望」就能找到。') +
      sub('可随时取消，拒绝订阅不影响开封。'),
    ['确认订阅', 'j21'],
    ['先保存纪念票', 'sealed'],
    'reminder',
  );
  page(
    '回访入口',
    '我的愿望',
    '',
    label('2027.12.31') +
      '<h3>你等的这一天，到了。</h3><div class="gift-stage"><div class="orbit"></div>' +
      gift +
      icon('star') +
      icon('star') +
      '</div>' +
      '<h4>一份愿望，一张便笺</h4>' +
      sub('还有 2 份朋友留给你的祝福。<br>不用等同伴，今天就可以自己拆开。') +
      seam +
      neutral('开封和以后回看都免费。'),
    ['打开这份礼物', 'return'],
    ['提醒同伴回来', 'j21'],
    'arrival',
    '2027.12.31',
  );
  page(
    '记录结局',
    '后来的故事',
    lock,
    label('跨年夜 · 2027') +
      '<h3>这个愿望，后来呢？</h3>' +
      '<div class="outcomes">' +
      ['已实现', '部分实现', '仍在努力', '不再想实现'].map((t) => '<span>' + t + '</span>').join('') +
      '</div>' +
      write('再给自己留一句话', '第二段真的忘词了。<br>还好，第一排有人在唱。') +
      sub('这次记录只留给自己。即使曾经分享过愿望，也不会自动发给朋友。'),
    ['保存这段后来', 'j21'],
    ['再读一次', 'reveal'],
    'stationery',
    '2027.12.31',
  );

  // J 25–28 · 订单、售后与申诉
  group = 'orders';
  const ref = 'H261231-0008';
  const ref2 = 'H261231-0021';
  const receipt = (id, status, cost, detail, to) =>
    ticket(
      '<div class="archive-row"><b>' +
        id +
        '</b><time>' +
        status +
        '</time></div><div class="slipbottom"><strong>¥' +
        cost +
        '</strong>' +
        action('查看详情', to) +
        '</div>' +
        sub(detail),
    );
  page(
    '顾客订单',
    '我的订单',
    action('申诉', 'j28'),
    '<div class="list-title"><h3>最近的订单</h3><p>只显示你付款的记录</p></div>' +
      receipt(ref2, '正在确认', 10, '12.31　21:48　·　基础版', 'j29') +
      receipt(ref, '已支付', 20, '12.31　21:30　·　4 人', 'j26') +
      receipt('H251231-0016', '已支付', 10, '2025.12.31　·　基础版', 'j21') +
      sub('如遇扣款后未开通，请先查看原单状态。'),
    ['回到我的愿望', 'j21'],
    null,
    'free purchases',
  );
  page(
    '订单明细',
    '订单详情',
    '已支付',
    label('支付成功') +
      total('实付', '¥20.00') +
      seam +
      line('订单编号', ref) +
      line('套餐', '4 人 · 含本人') +
      line('支付时间', '2026.12.31 21:30') +
      line('填写截止', '2027.01.01 21:30') +
      line('统一开封', '2027.12.31 00:00') +
      sub('未写完的名额到期失效，不影响已封存的愿望。付款记录不会显示任何人的愿望正文。'),
    ['管理送出的 3 份礼物', 'j9'],
    ['有疑问，提交申诉', 'j27'],
    'records',
  );
  page(
    '提出申诉',
    '订单申诉',
    '',
    label('订单 ' + ref2) +
      '<h3>发生了什么？</h3>' +
      '<div class="outcomes"><span>扣款未开通</span><span>重复扣款</span><span>金额有误</span><span>其他问题</span></div>' +
      block('补充情况', '微信里看到了扣款记录，回到首页还找不到这份订单。') +
      sub('会附上当前订单编号。请勿填写密码、验证码、银行卡号或愿望内容。') +
      neutral('提交后可在原订单里跟进。'),
    ['提交申诉', 'j28'],
    ['再查一次原单', 'j29'],
    'records',
  );
  page(
    '申诉进度',
    '申诉进度',
    '',
    label('已受理') +
      '<h3>我们正在核对原单。</h3>' +
      sub('受理编号　S261231-0003') +
      '<div class="events">' +
      block('21:51　核对中', '正在确认微信扣款记录与开通情况，请勿重复付款。') +
      block('21:50　收到申诉', '关联订单 ' + ref2) +
      '</div>' +
      neutral('处理结果会留在这里。', 'clock2'),
    ['查看原单', 'j29'],
    ['我的订单', 'j25'],
    'records',
  );

  // J 29–32 · 常见分支
  group = 'states';
  function statusCard(eyebrow, mark, title, bodyText, description) {
    return (
      label(eyebrow) +
      '<div class="impression">' +
      icon(mark) +
      '</div><h3>' +
      title +
      '</h3>' +
      sub(bodyText) +
      seam +
      sub(description)
    );
  }
  page(
    '支付未确认',
    '支付结果',
    '',
    statusCard(
      '请勿重复支付',
      'clock2',
      '正在确认这笔付款。',
      '基础版 · ¥10<br>' + ref2,
      '暂时没有收到明确结果。可以先回到订单，稍后查原单，已扣款无需再付。',
    ),
    ['回到我的订单', 'j25'],
    ['扣款后仍未开通', 'j27'],
    'status',
  );
  page(
    'AI 暂时中断',
    '写下心愿',
    '',
    label('暂时没能接上') +
      '<h3>你刚才写的，还在。</h3>' +
      write('已为你保留', '想在毕业前上台唱自己写的歌，又怕紧张到忘词。') +
      block('还可以直接手写', '接着写完，或稍后重试。手写保存不会把内容交给模型。') +
      neutral('填写截止　2027.01.01 21:30', 'clock2'),
    ['保留原文，自己写', 'begin'],
    ['重试这一问', 'ask'],
    'stationery',
  );
  page(
    '领取已过期',
    '一份邀请',
    '',
    statusCard(
      '来自小林',
      'mail',
      '这次邀请已过期。',
      '领取和填写已在<br>2027.01.01 21:30 结束。',
      '本次没有扣款。已封存的愿望和独立收到的便笺仍会保留。',
    ),
    ['去我的愿望看看', 'j21'],
    ['自己另许一个愿', 'start'],
    'status',
    '2027.01.02',
  );
  page(
    '祝福已封好',
    '给小林的祝福',
    '',
    statusCard(
      '已封好',
      'heart',
      '你的话，明年送达。',
      '2027.12.31，小林会读到你的祝福。',
      '开封前，对方只知道多了一份祝福。你不需要购买，也没有占用许愿名额。',
    ),
    ['看看我的愿望', 'j21'],
    ['我也想许愿', 'start'],
    'status',
  );

  // J 33–36 · 按运营验收样例展示不同摊位，绝不在同一工作台合并两家的金额。
  group = 'seller';
  const cutoff = '12.25　00:10';
  const vendorDate = '12.24–25';
  page(
    '摊主激活',
    '核对摊位',
    '激活邀请',
    label('大学城 · 东门') +
      '<h3>小林花摊</h3>' +
      sub('摊位 A　·　顾客码 A') +
      line('每笔直接新购', '固定 ¥3') +
      line('接收方式', '本人微信零钱') +
      block(
        '确认后，向工作人员出示核对码',
        '请核对收款微信。激活邀请在 15 分钟内有效，核验通过前不能推广。不要把核对码印到海报上。',
      ) +
      sub('同一次扫码只计一单。自购、分享、领取、以后再许均不计佣。'),
    ['同意规则，出示核对码', 'j34'],
    ['信息有误，暂不绑定', 'seller'],
    'vendor records',
    '2026.12.24',
  );
  page(
    '摊主工作台',
    '小林花摊 · A',
    '刷新',
    '<div class="period">今天　 昨天　 近 7 天　 累计　 <b>12.24–25</b></div>' +
      ticket(
        '<div class="vstatus">佣金已到账' +
          tag('可推广') +
          '</div><strong class="money">¥6.00</strong>' +
          '<div class="twins"><p>处理中<b>¥0</b></p><p>待核实<b>¥0</b></p><p>本期实际到账<b>¥6</b></p></div>',
      ) +
      ticket(
        '<div class="twins"><p>有效扫码<b>3 次</b></p><p>成交<b>2 笔</b></p><p>成交额<b>¥40</b></p></div>' +
          action('看明细', 'j35'),
      ) +
      ticket(
        '<button class="sharecode" data-preview="code">' +
          qr +
          '<span><b>我的推广码 · A</b><br>直接新购每单 ¥3<br>点按放大</span></button>',
      ) +
      sub('模拟数据 · 北京时间 ' + cutoff + ' 更新'),
    ['查看推广订单', 'j35'],
    null,
    'free vendor workspace',
    vendorDate,
  );
  page(
    '摊主对账',
    '推广订单',
    '筛选',
    '<div class="list-title"><h3>小林花摊 · A</h3><p>12.24 — 12.25　按支付时间倒序</p></div>' +
      ticket(
        '<div class="vstatus">查询编号 A2' +
          tag('佣金已到账') +
          '</div>' +
          line('12.24 23:59:20', '实付 ¥30') +
          line('12.25 00:00:30', '佣金 +¥3'),
      ) +
      ticket(
        '<div class="vstatus">查询编号 A1' +
          tag('佣金已到账') +
          '</div>' +
          line('12.24 21:00:00', '实付 ¥10') +
          line('12.24 21:01:10', '佣金 +¥3') +
          sub('顾客已全额退款，佣金到账记录保留。'),
      ) +
      sub('合计到账 ¥6。按顾客支付日期统计。<br>模拟数据 · ' + cutoff + ' 更新'),
    ['回到我的摊位', 'j34'],
    null,
    'free vendor vlist',
    vendorDate,
  );
  page(
    '分账待核',
    '糖葫芦摊 · B',
    '待核实',
    label('查询编号 B1') +
      total('待核实佣金', '¥3.00') +
      line('付款时间', '12.25 00:00:05') +
      line('顾客实付', '¥15.00') +
      line('到账时间', '—') +
      block('还没有确认到账', '收款明细正在核对。请保留查询编号，无需重复操作。') +
      line('反馈原因', tag('未到账')) +
      sub('模拟数据 · ' + cutoff + ' 更新'),
    ['预览问题反馈', 'j36'],
    ['返回摊主工作台', 'seller'],
    'vendor records',
    vendorDate,
  );
})();
// Supplementary screens depict separate checkpoints. Dialogs keep real-world actions offline.
function demoButton(selector, text, key) {
  const control = document.querySelector(selector);
  control.outerHTML = '<button class="primary" data-preview="' + key + '">' + text + '</button>';
}
demoButton('#j33 .primary', '同意规则，出示核对码', 'verify');
demoButton('#j36 .primary', '提交未到账反馈', 'report');

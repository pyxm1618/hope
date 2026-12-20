// 桌面工作台。示例订单和资金流水来自 Docs/operations-acceptance.md。
(() => {
  const tabs = [
    ['summary', '经营概览', 'stack'],
    ['codes', '推广码', 'expand'],
    ['shops', '摊位明细', 'gift'],
    ['payments', '订单与分账', 'book'],
    ['ledger', '资金流水', 'turn'],
    ['usage', '使用情况', 'people'],
    ['cases', '待处理', 'bell'],
  ];
  const open = (tab, txt) => '<a href="#ops-' + tab + '">' + txt + '<i data-icon="right"></i></a>';
  const nav = tabs
    .map(
      ([id, title, mark]) =>
        '<a href="#ops-' +
        id +
        '"><i data-icon="' +
        (mark === 'book' ? 'page' : mark) +
        '"></i>' +
        title +
        '</a>',
    )
    .join('');
  const badge = (txt, state = '') => '<span class="obadge ' + state + '">' + txt + '</span>';
  const warning = (txt) => badge(txt, 'pending');
  const muted = (txt) => badge(txt, 'paused');
  const card = (title, html, link = '') =>
    '<div class="op-card"><h3>' + title + link + '</h3>' + html + '</div>';
  const hint = (txt) => '<p class="op-hint">' + txt + '</p>';
  const grid = (columns, rows) =>
    '<div class="op-table"><table><thead><tr>' +
    columns
      .split('|')
      .map((txt) => '<th>' + txt + '</th>')
      .join('') +
    '</tr></thead><tbody>' +
    rows.map((row) => '<tr>' + row.map((txt) => '<td>' + txt + '</td>').join('') + '</tr>').join('') +
    '</tbody></table></div>';
  const stats = (rows) =>
    '<div class="op-stats">' +
    rows
      .map(
        ([name, value, desc, id]) =>
          '<a href="#ops-' +
          id +
          '"><small>' +
          name +
          '</small><strong>' +
          value +
          '</strong><span>' +
          desc +
          '</span></a>',
      )
      .join('') +
    '</div>';
  const duo = (left, right) => '<div class="duo">' + left + right + '</div>';
  const meter = (a, n, p, cl = '') =>
    '<div class="meter ' +
    cl +
    '"><span>' +
    a +
    '</span><i><b style="width:' +
    p +
    '%"></b></i><strong>' +
    n +
    '</strong></div>';
  const tasks = (a, b, target = 'cases') =>
    '<div class="op-line"><span>' + a + '</span>' + open(target, b) + '</div>';
  const plain = (a, b) => '<div class="op-line"><span>' + a + '</span><b>' + b + '</b></div>';
  const sample = (a) => '<button class="op-ghost" data-op="' + a + '">' + a + '</button>';
  const people = ['摊位与编号', '扫码', '去重', '成交率', '支付', '成交额', '已到账', '待核实'];
  const rows = [
    [open('payments', '小林花摊 · A'), 3, 2, '66.7%', '2 笔', '¥40', '¥6', '¥0'],
    [open('cases', '糖葫芦摊 · B'), 1, 1, '100%', '1 笔', '¥15', '¥0', warning('¥3')],
  ];
  const booth = grid(people.join('|'), rows);
  const balances = stats([
    ['顾客实付', '¥65.00', '4 笔 · 订单总额 ¥65', 'payments'],
    ['成功退款', '¥10.00', '1 笔 · 分后退款', 'ledger'],
    ['应分佣金', '¥9.00', '3 笔 · 单笔 ¥3', 'payments'],
    ['参考余额', '¥46.00', '已扣退款和应分', 'ledger'],
  ]);
  const summary =
    balances +
    duo(
      card(
        '推广码去向',
        meter('生成', 5, 100) +
          meter('已发出', 3, 60) +
          meter('已绑定', 2, 40) +
          meter('可推广', 2, 40, 'safe') +
          hint('未发 2 张　·　已交付未绑定 1 张'),
        open('codes', '管理推广码'),
      ),
      card(
        '佣金进度',
        '<div class="op-split"><strong>¥6</strong> 已到账　 <span>¥3 待核实</span></div><div class="track"><b></b></div>' +
          plain('处理中', '¥0') +
          tasks('收款明细不符', '核对 B1') +
          hint('全站未结项 1 笔。已到账以指定收款人成功为准。'),
        open('ledger', '查看流水'),
      ),
    ) +
    card(
      '摊位表现',
      booth +
        hint('推广成交 ¥55　·　非推广 1 笔 ¥10　·　扣款待核 0 笔。参考余额未扣手续费、AI、短信和税费。'),
      open('shops', '查看全部'),
    );
  const codes =
    stats([
      ['累计生成', '5 张', '批次 · 平安夜东门', 'codes'],
      ['已发出', '3 张', '本期新增 3 张', 'codes'],
      ['已绑定', '2 张', '本期新增 2 张', 'codes'],
      ['可推广', '2 张', '暂停 0 · 作废 0', 'codes'],
    ]) +
    card(
      '本批次推广码',
      grid('编号|交付对象|位置|绑定|状态|操作', [
        ['A', '小林花摊', '东门南侧', '已绑定', badge('可推广'), sample('暂停推广')],
        ['B', '糖葫芦摊', '东门北侧', '已绑定', badge('可推广'), sample('补印原码')],
        ['C', '果子摊', '东门外', '未绑定', warning('已交付'), sample('私发激活邀请')],
        ...['D', 'E'].map((id) => [id, '—', '—', '未绑定', muted('未发出'), sample('登记交付')]),
      ]) + hint('公开码仅供顾客购买。激活邀请须私发，15 分钟内有效。补印和重复下载不增加已发码数。'),
      sample('生成一批码'),
    ) +
    duo(
      card(
        '绑定核对',
        plain('确认摊位与编号', '果子摊 · C') +
          plain('当面输入核对码', '—　—　—　—') +
          hint('收款关系生效后才可推广，核对码仅在摊主手机展示。'),
      ),
      card(
        '导出',
        plain('本批次 5 张', sample('下载印刷包')) +
          plain('筛选清单', sample('导出推广码 CSV')) +
          hint('印刷文件只有公开顾客码和编号。'),
      ),
    );
  const shops =
    stats([
      ['有效扫码', '4 次', '3 位访客', 'shops'],
      ['扫码成交率', '75%', '按扫码当天归集', 'shops'],
      ['推广成交额', '¥55', '3 笔推广订单', 'payments'],
      ['已到账', '¥6', '待核实 ¥3', 'ledger'],
    ]) +
    card(
      '大学城东门 · 平安夜',
      booth + hint('按首次匹配的有效访问统计成交。B1 的扫码发生在 24 日，支付成功发生在 25 日。'),
      sample('按成交额排序'),
    ) +
    duo(
      card(
        '小林花摊 · A',
        plain('位置', '东门南侧') +
          plain('历次用码', 'A · 当前可推广') +
          plain('两笔佣金到账', '¥6') +
          hint('A1 已成功退款，原分账记录保留。'),
        open('payments', '查订单'),
      ),
      card(
        '糖葫芦摊 · B',
        plain('位置', '东门北侧') +
          plain('历次用码', 'B · 当前可推广') +
          plain('待核实', warning('¥3')) +
          hint('B1 接收明细不符。查证前不能标记到账。'),
        open('cases', '查差异'),
      ),
    );
  const payments =
    card(
      '按支付时间查单',
      '<div class="op-filters">订单号 / 交易号 / 分账单号 / 退款单号 / 查询编号　　⌕　　全部来源　⌄　　全部套餐　⌄　　全部状态　⌄</div>' +
        grid('编号|来源|支付时间|套餐|实付|分账|退款', [
          [
            open('cases', 'B1'),
            '糖葫芦摊 B',
            '12.25 00:00:05',
            '3 人',
            '¥15',
            warning('¥3 待核实'),
            '—',
          ],
          ['A2', '小林花摊 A', '12.24 23:59:20', '6 人', '¥30', badge('¥3 已到账'), '—'],
          ['N1', '自然访问', '12.24 22:00:00', '基础版', '¥10', muted('不计佣'), '—'],
          ['A1', '小林花摊 A', '12.24 21:00:00', '基础版', '¥10', badge('¥3 已到账'), '¥10 已退'],
        ]) +
        hint('共 4 笔。顾客身份、手机号、愿望和便笺均不显示。'),
      sample('导出逐单对账 CSV'),
    ) +
    duo(
      card(
        'A1 · 归属',
        plain('顾客码 A 直接新购', '固定 ¥3') +
          plain('分后退款成本', '¥3') +
          hint('个人佣金已到账，参考余额已扣除，不再扣第二次。'),
      ),
      card(
        'A1 · 处理记录',
        plain('12.24 21:00:00', '支付 ¥10') +
          plain('12.24 21:01:10', '摊主到账 ¥3') +
          plain('12.25 00:05:00', '全额退款 ¥10'),
        open('ledger', '资金流水'),
      ),
    );
  const ledger =
    stats([
      ['支付成功', '+ ¥65', '4 笔', 'payments'],
      ['个人接收成功', '− ¥6', '2 笔', 'ledger'],
      ['退款成功', '− ¥10', '1 笔', 'ledger'],
      ['事件净额', '¥49', '另有待核实 ¥3', 'cases'],
    ]) +
    card(
      '按事件成功时间归集',
      grid('时间|原单|业务事件|去向或来源|金额', [
        ['12.25 00:05:00', 'A1', '成功退款', '退回顾客', '− ¥10'],
        ['12.25 00:00:30', 'A2', '分账到账', '小林花摊 A', '− ¥3'],
        ['12.25 00:00:05', 'B1', '成功支付', '糖葫芦摊 B', '+ ¥15'],
        ['12.24 23:59:20', 'A2', '成功支付', '小林花摊 A', '+ ¥30'],
        ['12.24 22:00:00', 'N1', '成功支付', '自然访问', '+ ¥10'],
        ['12.24 21:01:10', 'A1', '分账到账', '小林花摊 A', '− ¥3'],
        ['12.24 21:00:00', 'A1', '成功支付', '小林花摊 A', '+ ¥10'],
      ]) +
        hint(
          'A2 在 24 日成交、25 日到账。两日合计净额 ¥49，扣除尚在核实的 ¥3 后，参考余额 ¥46。未扣其他成本。',
        ),
      sample('导出资金流水 CSV'),
    );
  const usage =
    card(
      '双人订单 · 独立验收样例',
      hint('使用单独的到期样例。这里只统计份数，不展示个人填写进度或正文。') +
        meter('购买人自填', '1 份', 50) +
        meter('受邀人自填', '1 份', 50) +
        meter('代写', '0 份', 0) +
        meter('超时未完成', '0 份', 0),
    ) +
    duo(
      card(
        '开封率',
        '<div class="op-split"><strong>50%</strong> 已到期 2 份</div>' +
          meter('已打开', '1 份', 50, 'safe') +
          hint('同一份愿望打开两次，仍然只计一份。'),
      ),
      card(
        '统计说明',
        plain('计数单位', '份') +
          plain('分母', '已到期的份数') +
          hint('使用汇总独立于成交笔数，不反推单个同伴的行为。'),
      ),
    );
  const cases =
    card(
      '全站未结项 · 1 笔',
      grid('查询编号|关联摊位|原因|金额|当前状态|下一步', [
        ['B1', '糖葫芦摊 · B', '接收明细不符', '¥3', warning('待核实'), sample('查微信原单')],
      ]),
      open('payments', '返回原单'),
    ) +
    duo(
      card(
        '给摊主的回复',
        plain('受理时间', '12.25 00:09') +
          hint('我们在核对这笔分账，暂时还没有确认到账。处理进度会留在该订单里。') +
          sample('预览回复'),
      ),
      card(
        '内部处理记录',
        plain('经办人', '值班运营') +
          hint('保留原收款人和付款凭证。核实接收结果前不重复打款，不手工改为成功。') +
          sample('登记处理记录'),
      ),
    ) +
    card(
      '其他待处理',
      hint(
        '扣款未交付 0　·　分账超时 0　·　账单差异 0　·　顾客申诉 0　·　提醒异常 0。重复反馈归入同一笔问题。',
      ),
    );
  const contents = [summary, codes, shops, payments, ledger, usage, cases];
  const panels = tabs
    .map(
      ([id, title], i) =>
        '<section data-panel="ops-' +
        id +
        '" hidden><header><div><small>项目方　/　' +
        (i === 5 ? '使用统计' : '平安夜 · 大学城东门') +
        '</small><h2>' +
        title +
        '</h2></div>' +
        badge('模拟数据', 'paused') +
        '</header>' +
        '<div class="op-toolbar"><span>' +
        (i === 5
          ? '到期样例 · 独立统计'
          : '2026.12.24 — 12.25　⌄　　' +
            (i === 1 || i === 2 ? '大学城东门' : '全站') +
            '　⌄　　全部摊位　⌄') +
        '</span><span>' +
        (i === 5 ? '按份去重' : '北京时间　12.25 00:10 更新') +
        '</span></div>' +
        contents[i] +
        '</section>',
    )
    .join('');
  const app = document.querySelector('#operations');
  app.innerHTML =
    '<aside><div class="brand"><i data-icon="brand"></i>HOPE</div><p>运营工作台</p>' +
    nav +
    '</aside><div class="op-content">' +
    panels +
    '</div>';
  app.addEventListener('click', (event) => {
    const button = event.target.closest('[data-op]');
    if (button)
      sheet(button.dataset.op, [
        '此处仅展示运营页面和操作位置，不会修改推广码、查询真实订单、发送回复或导出数据。',
      ]);
  });
})();

// 只有评审页载入此文件。所有数据都是虚构的示例，不请求业务接口。
'use strict';
const $ = (query, root = document) => root.querySelector(query);
const $$ = (query, root = document) => [...root.querySelectorAll(query)];
const tiles = $$('.tile');
const put = (query, text) => $$(query).forEach((el) => (el.textContent = text));

function decorate() {
  for (const tile of tiles) {
    const number = tile.getAttribute('aria-label').slice(0, 2);
    const label = tile.getAttribute('aria-label').slice(3);
    const caption = document.createElement('a');
    caption.className = 'caption';
    caption.href = '#' + tile.id;
    const date = tile.dataset.when
      ? '<time>' + tile.dataset.when + '</time>'
      : Number(number) < 7
        ? '<time>2026.12.31</time>'
        : '<time data-date>2027.12.31</time>';
    caption.innerHTML =
      '<b>J ' + number + '</b><span>' + label + '</span>' + date + '<i data-icon="expand"></i>';
    tile.prepend(caption);
    $('.paper', tile)?.insertAdjacentHTML(
      'afterbegin',
      '<div class="frame" aria-hidden="true">' + '<i data-icon="leaf"></i>'.repeat(4) + '</div>',
    );
  }
  for (const el of $$('.ornament')) {
    el.innerHTML =
      '<i data-icon="branch"></i><span>' + el.innerHTML + '</span><i data-icon="branch"></i>';
  }
  for (const el of $$('[data-icon]')) {
    el.setAttribute('aria-hidden', 'true');
    el.innerHTML = '<svg><use href="#mark-' + el.dataset.icon + '"/></svg>';
  }
}
decorate();

// Hash navigation keeps the review bar outside every phone frame.
let current = -1;
function navigate() {
  current = tiles.findIndex((tile) => tile.id === location.hash.slice(1));
  const focused = current >= 0;
  const target = location.hash.slice(1);
  const isAdmin =
    target === 'ops' ||
    document.querySelector('#operations [data-panel="' + CSS.escape(target) + '"]') !== null;
  const catalog = $$('.catalog a');
  const section = focused
    ? tiles[current].dataset.group || 'all'
    : isAdmin
      ? 'ops'
      : catalog.some((a) => a.hash === '#' + target)
        ? target
        : 'all';
  document.body.classList.toggle('team', isAdmin);
  catalog.forEach((a) => a.setAttribute('aria-current', String(a.hash === '#' + section)));
  tiles.forEach((tile) => (tile.hidden = (tile.dataset.group || 'all') !== section));
  if (isAdmin) {
    $$('#operations [data-panel]').forEach(
      (el) => (el.hidden = el.dataset.panel !== (target === 'ops' ? 'ops-summary' : target)),
    );
    $$('#operations aside a').forEach((a) =>
      a.setAttribute(
        'aria-current',
        String(a.hash === '#' + (target === 'ops' ? 'ops-summary' : target)),
      ),
    );
  }
  $('#all').href = '#' + section;
  if (!focused && !isAdmin) $('#solo').href = '#' + tiles.find((t) => !t.hidden).id;

  document.body.classList.toggle('focus', focused);
  tiles.forEach((tile, i) => tile.classList.toggle('active', i === current));
  if (focused) {
    $('#solo').href = location.hash;
    $('#position').textContent = tiles[current].getAttribute('aria-label') + '  /  36';
    $('[data-step="-1"]').disabled = current === 0;
    $('[data-step="1"]').disabled = current === tiles.length - 1;
  }
  $('#all').setAttribute('aria-current', focused ? 'false' : 'page');
  $('#solo').setAttribute('aria-current', focused ? 'page' : 'false');
  requestAnimationFrame(() => window.scrollTo(0, 0));
}
function go(id) {
  if (location.hash === '#' + id) navigate();
  else location.hash = id;
}
function step(by) {
  if (current < 0) return;
  const next = current + by;
  if (!revisit && tiles[next]?.id === 'return') go(tiles[next + by].id);
  else if (tiles[next]) go(tiles[next].id);
}
window.addEventListener('hashchange', navigate);
window.addEventListener('keydown', (event) => {
  if ($('dialog').open || event.target.closest('input,textarea,select') || event.altKey || event.metaKey)
    return;
  if (event.key === 'ArrowLeft') step(-1);
  if (event.key === 'ArrowRight') step(1);
  if (event.key === 'Escape') go($('#all').hash.slice(1));
});
navigate();

const dialog = $('dialog');
const body = $('#dialog-content');
const accept = $('#accept');
let feedback;
function notice(text) {
  clearTimeout(feedback);
  const el = $('#feedback');
  el.textContent = text;
  el.hidden = false;
  feedback = setTimeout(() => {
    el.hidden = true;
  }, 2700);
}
// Only fixed labels use markup. User text is assigned via value / textContent.
function sheet(title, paragraphs, button = '知道了', done = () => {}) {
  $('#dialog-title').textContent = title;
  body.replaceChildren();
  for (const line of paragraphs) {
    const p = document.createElement('p');
    p.textContent = line;
    body.append(p);
  }
  accept.textContent = button;
  accept.disabled = false;
  dialog.returnValue = '';
  dialog.onclose = () => {
    if (dialog.returnValue === 'ok') done();
  };
  dialog.showModal();
}
function options(labels, selected, change) {
  const row = document.createElement('div');
  row.className = 'row';
  for (const label of labels) {
    const b = document.createElement('button');
    b.textContent = label;
    b.type = 'button';
    b.className = 'option';
    b.setAttribute('aria-pressed', String(label === selected));
    b.onclick = () => {
      $$('button', row).forEach((el) => el.setAttribute('aria-pressed', String(el === b)));
      change(label);
    };
    row.append(b);
  }
  body.append(row);
}
function write(title, initial, done) {
  const input = document.createElement('textarea');
  input.rows = 4;
  input.maxLength = 500;
  input.value = initial;
  input.setAttribute('aria-label', title);
  sheet(title, [], '用这句话', () => done(input.value.trim()));
  body.append(input);
  input.oninput = () => {
    accept.disabled = !input.value.trim();
  };
  input.oninput();
  input.focus();
}

// Prices and dates for one illustrative order, not the checkout contract.
let count = 4;
let unlock = '2027-12-31';
const allocation = (n) => (n === 1 ? '另含 1 份可赠名额' : '含你和 ' + (n - 1) + ' 位朋友');
function choose(n) {
  count = n;
  for (const b of $$('[data-party]')) {
    b.setAttribute('aria-pressed', String(b.dataset.party === (n > 2 ? 'group' : String(n))));
  }
  put('#count', n > 2 ? n + ' 人' : '多人');
  put('[data-price]', Math.max(n, 2) * 5);
  put('[data-people]', n === 1 ? '自己用' : n + ' 人共');
  put('[data-allocation]', allocation(n));
  put('#edition', ['', '自己许愿', '两人同行', '三人同行', '四人同行', '五人同行', '六人同行'][n]);
  put('#benefit', n === 1 ? '自己许愿，也能再请一位朋友。' : '各自许愿，彼此保密，还能互留祝福。');
  put(
    '#rule',
    (n === 1 ? '自己写下愿望，到期免费开封。' : '各自写下愿望，同一天免费开封。') +
      '封存后连自己也不能提前查看或修改。',
  );
  $('#ack').checked = false;
  $('.ready [data-modal="audience"]').hidden = n === 1;
  if (n === 1) {
    put('#audience', '未分享');
    $('.ready .locked').lastChild.textContent = '仅自己可见';
  }
}
function calendar() {
  const input = document.createElement('input');
  input.type = 'date';
  input.setAttribute('aria-label', '共同开封日');
  // Demo clock: 31 December 2026, before midnight.
  input.min = '2027-06-30';
  input.max = '2029-12-31';
  input.value = unlock;
  input.required = true;
  sheet(
    '一起开封的日子',
    ['默认是明年的今天。可选半年至三年后，同一份订单在北京时间当天零点各自开封。'],
    '确认日期',
    () => {
      unlock = input.value;
      const year = unlock.slice(0, 4);
      const fixed = unlock === '2027-12-31';
      const next = year === '2027';
      put('[data-date]', unlock.replaceAll('-', '.'));
      put('[data-year]', year);
      put('[data-ago]', fixed ? '一年前' : '那天');
      put('[data-next]', next ? '明年' : '未来');
      put('#headline', next ? '这份礼物，明年再拆。' : '这份礼物，到时再拆。');
      put('#when', next ? '明年' : '到时');
      put('[data-days]', (Date.parse(unlock) - Date.parse('2026-12-31')) / 86400000);
      $('#ack').checked = false;
    },
  );
  body.append(input);
  input.oninput = () => {
    accept.disabled = !input.validity.valid;
  };
}

// The three prepared replies intentionally belong to the same story.
// No text, photos, contact details or secrets leave this tab.
const idea = $('#idea');
const story = idea.defaultValue;
const originalWish = '毕业前，我想在台上\n唱完自己写的那首歌。';
const originalAnswer = '紧张也能唱完整首歌';
const drafts = [
  [originalWish, '哪怕会紧张，你也想把这首歌唱到最后。'],
  ['毕业前，我想在台上唱自己的歌，听见台下有人跟着唱。', '你说，最想听到的是台下有人跟着你一起唱。'],
  ['毕业前，我想唱一次自己的歌，唱完还想再上一次台。', '你在意的是，唱完这一次，还想有下一次。'],
];
let variant = 0;
let wish = originalWish;
let oldAnswer = originalAnswer;
let revisit = true;
let result = '';
function revise(text) {
  wish = text;
  put('[data-wish]', text);
  put('#audience', '未分享');
  $('.ready .locked').lastChild.textContent = '仅自己可见';
  $('#later').textContent = '后来，这个愿望实现了吗？';
  result = '';
}
function confirmText(text, answer = '', index = -1) {
  variant = index;
  oldAnswer = answer;
  revisit = Boolean(answer);
  revise(text);
  put('#draft-label', index < 0 ? '我写下的愿望' : 'AI 帮你整理的愿望');
  $('.thought').hidden = index < 0;
  $('.insight').hidden = index < 0;
  $('.ready [data-action="tone"]').hidden = index < 0;
  $('.ready [data-action="tone"]').disabled = false;
  if (index >= 0) {
    put(
      '.thought',
      index === 0
        ? '你说，即使紧张，也想把这首歌唱到最后。原来，你想给自己的是一次站上去的机会。'
        : drafts[index][1],
    );
    put('.insight span', drafts[index][1]);
  }
  $('#back-to-text').href = revisit ? '#ask' : '#begin';
  $('.contrast').hidden = !revisit;
  $('.ready [data-modal="history"]').hidden = !revisit;
  $('.memory [data-icon="music"]').hidden = !revisit;
  $('.memory .seam').hidden = !revisit;
  $('.revealed .note').hidden = !revisit;
  $('.memory').classList.toggle('personal', !revisit);
  if (revisit) {
    put('#old-answer', answer === originalAnswer ? '紧张也能唱完\n整首歌。' : answer);
  }
  go('confirm');
}
function ownWords() {
  write('亲手写下愿望', idea.value, (txt) => confirmText(txt));
}
function respond() {
  const index = $$('.answers input').findIndex((el) => el.checked);
  if (index < 0) {
    notice('先选一个答案，也可以写下自己的话。');
    return;
  }
  const answer = $$('.answers label span')[index].textContent;
  if (index < 3) confirmText(drafts[index][0], answer, index);
  else write('这一次，你想怎么写？', story, (txt) => confirmText(txt, answer));
}
function showAnswer(skip) {
  const today = $('#today');
  if (!revisit) {
    go('reveal');
    return;
  }
  if (!skip && !today.value.trim()) {
    today.focus();
    notice('也可以跳过这道题，直接开封。');
    return;
  }
  put(
    '#new-answer',
    skip
      ? '这次跳过了'
      : today.value === today.defaultValue
        ? '有人跟着我唱，\n哪怕只有一句。'
        : today.value.trim(),
  );
  go('reveal');
}
const actions = {
  all: () => go($('#all').hash.slice(1)),
  hand: ownWords,
  keep() {
    if (!idea.value.trim()) {
      ownWords();
      return;
    }
    confirmText(idea.value.trim());
  },
  ask() {
    if (idea.value.trim() === story) {
      go('ask');
      return;
    }
    sheet(
      '看看 AI 会怎么问',
      ['这是离线设计稿，只有“第一次上台”的示例问答。也可以关闭这里，直接使用自己的原话。'],
      '用示例继续',
      () => {
        idea.value = story;
        go('ask');
      },
    );
  },
  draft: respond,
  tone() {
    const original = drafts[variant]?.[0];
    if (!original || original !== wish) {
      notice('预览仅为示例原句准备了两种语气。');
      return;
    }
    let tone = '温柔';
    sheet('换一次语气', ['保留你的本意。正式版会将这句愿望交给 Kimi 润色。'], '采用这一版', () => {
      revise(tone === '温柔' ? original.replace('我想', '我想试着') : original.replace('我想', '我要'));
      $('.ready [data-action="tone"]').disabled = true;
    });
    options(['温柔', '坚定'], tone, (value) => {
      tone = value;
    });
  },
  seal() {
    go('sealed');
    notice('封存预览完成。点下方「下一页」跳到开封日。');
  },
  skip: () => showAnswer(true),
  open: () => showAnswer(false),
  restart() {
    sheet('再许一个愿', ['开封和回看都免费。再次许愿需要另购。此处只会重置示例。'], '回到首页', () => {
      location.hash = 'start';
      location.reload();
    });
  },
};

const modals = {
  calendar,
  party() {
    let n = count > 2 ? count : 3;
    sheet('一共几个人？', ['含你自己。两人以内 10 元，之后每多一人加 5 元。'], '选好了', () =>
      choose(n),
    );
    options(['3 人', '4 人', '5 人', '6 人'], n + ' 人', (txt) => {
      n = Number(txt[0]);
    });
  },
  terms() {
    sheet('保存与售后', [
      '从实际付款起算 24 小时，每个人只需写好自己的那份。未写完的名额到期失效，已封存的愿望不受影响。',
      '开封后仍可回看，也可申请删除自己的私密内容。如需停服，会提前告知取回方式和未到期订单的履约或售后安排。',
      '不提供自助无理由退款。超时未写、未送出不自动退款。误扣、重复扣款或未按约定交付，可在订单里申诉。',
    ]);
  },
  paid() {
    if (!$('#ack').checked) {
      notice('请先核对金额、日期和规则。');
      $('#ack').focus();
      return;
    }
    sheet(
      '已为你留好 ' + Math.max(count, 2) + ' 份',
      [
        '请在 2027.01.01 21:30 前写完。你可以先写自己的愿望，也可以先请朋友。',
        '模拟付款成功，没有扣款。',
      ],
      '开始写',
      () => go('begin'),
    );
    const send = document.createElement('button');
    send.type = 'button';
    send.className = 'option';
    send.textContent = '先送给朋友';
    send.onclick = () => {
      dialog.close('cancel');
      modals.invite();
    };
    body.append(send);
  },
  prompts() {
    sheet(
      '从今年的一件事想起',
      ['今年，有哪一刻你差一点就鼓起勇气了？', '假如明年还有一次机会，你想怎么做？'],
      '回去写写看',
      () => idea.focus(),
    );
  },
  alternative() {
    const existing = $('.custom-answer');
    write('写下其他答案', existing ? $('span', existing).textContent : '', (text) => {
      let label = existing;
      if (!label) {
        label = $('.answers label').cloneNode(true);
        label.className = 'custom-answer';
        $('.answers button').before(label);
      }
      $('span', label).textContent = text;
      $('input', label).checked = true;
    });
  },
  edit() {
    write('把这句话改成自己的', wish, (text) => {
      revise(text);
      put('#draft-label', '我写下的愿望');
      $('.ready [data-action="tone"]').hidden = true;
    });
  },
  audience() {
    sheet(
      '只给同伴看这一句',
      [
        wish,
        '示例中阿宁已领取邀请。对方只看这一句。问答和分析仍然保密。改稿会取消分享，已读内容无法收回。',
      ],
      '确认对象',
      () => {
        put('#audience', check.checked ? '阿宁' : '未分享');
        $('.ready .locked').lastChild.textContent = check.checked ? '问答保密' : '仅自己可见';
      },
    );
    const label = document.createElement('label');
    const check = document.createElement('input');
    check.type = 'checkbox';
    check.checked = $('#audience').textContent === '阿宁';
    label.append(check, '阿宁');
    body.append(label);
  },
  save() {
    sheet(
      '保存纪念票',
      ['预览票不含愿望正文。示例码仅用于展示，不能找回真实订单。'],
      '打印或存为 PDF',
      () => {
        document.body.classList.add('printing-ticket');
        window.print();
        document.body.classList.remove('printing-ticket');
      },
    );
  },
  reminder() {
    sheet('开封短信提醒', [
      '开封日可自愿接收一次短信提醒。不留手机号也可以用原微信找回。',
      '设计预览不会采集手机号或发送短信。',
    ]);
  },
  invite() {
    sheet('还有 ' + (Math.max(count, 2) - 1) + ' 份可以送出', [
      '朋友可以自己许愿，也可以由你替对方写一份礼物。请在 2027.01.01 21:30 前完成。',
      '本轮仅预览入口，不会发送邀请。',
    ]);
  },
  bless() {
    sheet('请朋友留句祝福', [
      '朋友可以免费写一句祝福，到开封日你才能读到。祝福不会占用已购买的名额。',
      '设计预览不会转发链接。',
    ]);
  },
  mine() {
    sheet(
      '我的愿望',
      ['开封日 ' + unlock.replaceAll('-', '.') + '。这里用模拟时间演示两次回访。'],
      '预览开封日',
      () => go(revisit ? 'return' : 'reveal'),
    );
    const b = document.createElement('button');
    b.type = 'button';
    b.className = 'option';
    b.textContent = '查看封存纪念票';
    b.onclick = () => {
      dialog.close('cancel');
      go('sealed');
    };
    body.append(b);
  },
  history() {
    const parts = [story, $('#old-question').textContent, oldAnswer];
    if (variant >= 0) parts.push($('.thought').textContent);
    sheet('那天，我这样想', parts);
  },
  result() {
    let choice = result;
    sheet('后来，这个愿望实现了吗？', ['仅自己可见。本次记录只在预览期间保留。'], '记下来', () => {
      result = choice;
      put('#later', '我的记录 · ' + choice);
    });
    accept.disabled = !choice;
    options(['已实现', '部分实现', '仍在努力', '不再想实现'], result, (label) => {
      choice = label;
      accept.disabled = false;
    });
  },
};

document.addEventListener('click', (event) => {
  const button = event.target.closest('button');
  if (!button) return;
  const { step: by, party, action, modal } = button.dataset;
  if (by) step(Number(by));
  if (party === 'group') modals.party();
  else if (party) choose(Number(party));
  if (action) actions[action]();
  if (modal) {
    const link = { reminder: 'j22', invite: 'j09', bless: 'j19' };
    if (modal === 'mine' && button.closest('.front')) go('j21');
    else if (link[modal] && button.closest('.j-screen')) go(link[modal]);
    else modals[modal]();
  }
  if (button.dataset.preview === 'verify') {
    sheet(
      '向工作人员出示核对码',
      [
        '示例核对码　A 6 3 9',
        '15 分钟内有效。请当面或私聊核对，不要贴在顾客海报上。接收关系核验通过后才能推广。',
      ],
      '查看通过后的工作台',
      () => go('j34'),
    );
  }
  if (button.dataset.preview === 'code') {
    sheet('小林花摊 · 公开码 A', ['仅演示顾客码的展示方式，不能用于付款或激活。']);
    const img = document.querySelector('#j34 .sample').cloneNode();
    img.className = 'sample-large';
    body.append(img);
  }
  if (button.dataset.preview === 'report') {
    sheet('反馈已受理', [
      '查询编号 B1 · 未到账',
      '正在核对收款明细。处理结果会留在本单，核实前仍显示待核实。',
      '这是工作台预览，没有发送反馈。',
    ]);
  }
});

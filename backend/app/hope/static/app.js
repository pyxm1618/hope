'use strict';
(() => {
  const $ = id => document.getElementById(id);
  let session = null;
  let vendorLive = null;
  let vendorPage = null;
  let quote = null;
  let selectedSeats = 2;
  let activeSeatId = null;
  let activeExpId = null;
  let studioEpoch = 0;
  let studioSealed = false;
  let studioReady = false;
  let checkoutBusy = false;
  let inMemoryCheckoutDraft = null;

  function toast(msg) {
    const t = $('toast');
    t.textContent = msg;
    t.hidden = false;
    clearTimeout(toast._t);
    toast._t = setTimeout(() => { t.hidden = true; }, 4500);
  }

  function fenToYuan(f) { return '¥' + (Number(f) / 100).toFixed(2); }
  function esc(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }
  function randId(prefix) {
    const b = new Uint8Array(12);
    crypto.getRandomValues(b);
    return prefix + Array.from(b, x => x.toString(16).padStart(2, '0')).join('');
  }

  function checkoutDraftKey() {
    return 'hope_v1_checkout_' + (session ? session.appid + ':' + session.user_id : 'default');
  }
  function loadCheckoutDraft() {
    // Fix R08: In-memory draft is authoritative for same-page dedupe even if sessionStorage throws!
    if (inMemoryCheckoutDraft) return { ...inMemoryCheckoutDraft };
    try {
      const parsed = JSON.parse(sessionStorage.getItem(checkoutDraftKey()) || 'null');
      if (parsed && typeof parsed === 'object') {
        inMemoryCheckoutDraft = { ...parsed };
        return { ...parsed };
      }
    } catch (_) {}
    return null;
  }
  function saveCheckoutDraft(d) {
    inMemoryCheckoutDraft = d ? { ...d } : null;
    try {
      if (d) sessionStorage.setItem(checkoutDraftKey(), JSON.stringify(d));
      else sessionStorage.removeItem(checkoutDraftKey());
    } catch (_) {}
  }

  function clearPrivateStudioDom() {
    studioEpoch += 1;
    studioReady = false;
    $('draft-text').value = '';
    $('ai-input').value = '';
    $('draft-text').disabled = true;
    $('ai-input').disabled = true;
    $('ai-log').replaceChildren();
    $('ai-options').replaceChildren();
    $('ai-analysis-box').textContent = '';
    $('ai-analysis-box').hidden = true;
    $('share-companions').replaceChildren();
    $('incoming-shared-list').replaceChildren();
    $('incoming-shared-box').hidden = true;
    ['btn-save-draft', 'btn-ai-send', 'btn-ai-finish', 'btn-tone-gentle', 'btn-tone-firm', 'btn-confirm-seal']
      .forEach(id => { $(id).disabled = true; });
  }

  async function api(path, method = 'GET', body = undefined, signal = undefined) {
    const headers = {};
    if (body !== undefined) {
      headers['Content-Type'] = 'application/json';
      if (session && session.csrf) headers['X-Hope-CSRF'] = session.csrf;
    } else if (method !== 'GET' && session && session.csrf) {
      headers['X-Hope-CSRF'] = session.csrf;
    }
    const resp = await fetch(path, {
      method,
      credentials: 'same-origin',
      cache: 'no-store',
      signal,
      headers,
      body: body !== undefined ? JSON.stringify(body) : undefined,
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      const err = new Error(typeof data.detail === 'string' ? data.detail : '操作未完成，请重试');
      err.status = resp.status;
      throw err;
    }
    return data;
  }

  function clearVendor() {
    vendorLive?.stop();
    vendorLive = null;
    if (vendorPage) window.HopeReports?.clear();
    vendorPage = null;
    $('vendor-body')?.replaceChildren();
  }

  function showView(name) {
    if (name !== 'vendor' && vendorPage) clearVendor();
    if (name !== 'studio') clearPrivateStudioDom();
    if (name !== 'sent') clearShareCard();
    document.querySelectorAll('.view').forEach(v => { v.hidden = true; });
    const target = $('view-' + name);
    if (target) target.hidden = false;
  }

  let wxShareReady=false, privateInviteShare=null;
  function publishAppShare() {
    if(!wxShareReady) return;
    const common={title:'HOPE 跨年愿望',desc:'今晚写下一句愿望，明年今天免费开封。',
                  link:new URL('/h5/share',location.origin).href};
    window.wx?.updateAppMessageShareData?.(privateInviteShare||common);
    // Never put private invitation capability on public timeline.
    window.wx?.updateTimelineShareData?.(common);
  }
  function resetInviteShare() {
    if(privateInviteShare){privateInviteShare=null;publishAppShare();}
  }
  function prepareInviteShare(url) {
    const link=new URL(url,location.origin);
    if(link.origin===location.origin && /^\/h5\/c\/[A-Za-z0-9_-]+$/.test(link.pathname) && !link.search && !link.hash) {
      privateInviteShare={title:'你收到了一份 HOPE 私人邀请',desc:'和朋友一起留下一段给明年的心意。请只发给受邀好友。',link:link.href};
      publishAppShare();
    }
  }

  async function initWechatShareSdk() {
    // Fix I02: initialize WeChat JS-SDK top-right share menu when running inside WeChat with wx SDK loaded
    if (!window.wx || typeof window.wx.config !== 'function') return;
    try {
      const cfg = await api('/api/hope/jssdk-config', 'POST', { page_url: location.href.split('#')[0] });
      window.wx.config({
        debug: false,
        appId: cfg.appId,
        timestamp: cfg.timestamp,
        nonceStr: cfg.nonceStr,
        signature: cfg.signature,
        jsApiList: cfg.jsApiList || ['updateAppMessageShareData', 'updateTimelineShareData'],
      });
      window.wx.ready(() => { wxShareReady=true; publishAppShare(); });
    } catch (_) {}
  }

  function invokeWechatPay(params) {
    return new Promise((resolve, reject) => {
      const run = () => {
        clearTimeout(timer);
        document.removeEventListener('WeixinJSBridgeReady', run);
        window.WeixinJSBridge.invoke('getBrandWCPayRequest', params, res => {
          if (res.err_msg === 'get_brand_wcpay_request:ok') resolve({ ok: true });
          else resolve({ ok: false, err_msg: res.err_msg || 'cancel' });
        });
      };
      const timer = setTimeout(() => {
        document.removeEventListener('WeixinJSBridgeReady', run);
        reject(new Error('请在微信客户端内完成支付'));
      }, 5000);
      if (window.WeixinJSBridge) run();
      else document.addEventListener('WeixinJSBridgeReady', run);
    });
  }

  function playGentleChime() {
    try {
      const ctx = new (window.AudioContext || window.webkitAudioContext)();
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type = 'sine';
      osc.frequency.value = 528;
      gain.gain.setValueAtTime(0.08, ctx.currentTime);
      gain.gain.exponentialRampToValueAtTime(0.001, ctx.currentTime + 0.6);
      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.start();
      osc.stop(ctx.currentTime + 0.6);
    } catch (_) {}
  }

  // ---- 1. Checkout (Fixes C09: never drop checkout_intent on UNPAID or bridge non-ok!) ----
  async function loadCheckout() {
    showView('checkout');
    quote = await api('/api/hope/checkout/quote');
    const banner = $('promo-banner');
    if (quote.promo_message) {
      banner.textContent = quote.promo_message;
      banner.hidden = false;
    } else if (session.promo_error) {
      banner.textContent = session.promo_error;
      banner.hidden = false;
    } else {
      banner.hidden = true;
    }

    const tl = $('tier-list');
    tl.replaceChildren(...quote.tiers.map(t => {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'tier-item' + (t.seat_count === selectedSeats ? ' selected' : '');
      btn.innerHTML = `<strong>${esc(t.label)}</strong><br><span class="small muted">含本人 + ${esc(t.giftable_count)} 份可赠 · ${esc(fenToYuan(t.amount_fen))}</span>`;
      btn.onclick = () => {
        selectedSeats = t.seat_count;
        tl.querySelectorAll('.tier-item').forEach(x => x.classList.remove('selected'));
        btn.classList.add('selected');
      };
      return btn;
    }));

    const dInput = $('unlock-date');
    dInput.min = quote.unlock_date_min;
    dInput.max = quote.unlock_date_max;
    if (!dInput.value || dInput.value < quote.unlock_date_min || dInput.value > quote.unlock_date_max) {
      dInput.value = quote.unlock_date_default;
    }
    $('unlock-hint').textContent = `可选范围：${quote.unlock_date_min} 至 ${quote.unlock_date_max}（默认次年同月同日）`;
    $('midnight-notice').hidden = !quote.spans_midnight;
    $('midnight-notice').textContent = quote.midnight_notice || '';
    $('after-sales-notice').textContent = quote.after_sales_notice;
    $('dup-warn-wrap').hidden = !quote.duplicate_purchase_warning;
    $('btn-pay').disabled = (quote.entry_source === 'DIRECT_SCAN' && ['INVALID', 'EXPIRED', 'CONSUMED'].includes(quote.promo_status));
  }

  $('btn-pay').onclick = async () => {
    if (checkoutBusy) return;
    if (!$('agree-terms').checked) return toast('请先勾选确认售后与封存规则');
    if (quote && quote.duplicate_purchase_warning && !$('confirm-dup').checked) {
      return toast('请先确认并非重复购买');
    }
    checkoutBusy = true;
    $('btn-pay').disabled = true;
    const box = $('pay-result');
    try {
      const chosenDate = $('unlock-date').value;
      const curEntry = quote ? quote.entry_source : 'ORGANIC';
      let draft = loadCheckoutDraft();
      if (draft && !draft.orderNo) {
        // Recover by EXACT key, never by a fuzzy match in the latest 50 orders.
        const recovered = await api('/api/hope/checkout/intents/' + encodeURIComponent(draft.intent));
        if (recovered.order) {
          draft.orderNo = recovered.order.out_trade_no;
          draft.seatCount = recovered.order.seat_count;
          draft.unlockDate = recovered.order.unlock_date;
          draft.entry = recovered.order.entry_source;
          saveCheckoutDraft(draft);
        }
      }

      // Fix C09 & R08: If a previous unconfirmed order exists, ALWAYS query it first before creating anything new!
      if (draft && draft.orderNo) {
        const prior = await api('/api/hope/orders/' + encodeURIComponent(draft.orderNo));
        if (['PAID', 'CLOSED', 'REFUNDED', 'ANOMALY_REVIEW'].includes(prior.pay_status)) {
          saveCheckoutDraft(null);
          draft = null;
          if (prior.pay_status !== 'CLOSED') {
            box.hidden = false;
            box.textContent = `上一笔订单 ${prior.out_trade_no} 已确认（${prior.pay_status}），无须重复付款。新购请重新确认选择后再点击。`;
            return;
          }
        } else {
          // Prior order is STILL UNPAID: never create a second order!
          const sameChoice = (
            draft.seatCount === selectedSeats &&
            draft.unlockDate === chosenDate &&
            draft.entry === curEntry
          );
          if (!sameChoice) {
            box.hidden = false;
            box.textContent = `原订单 ${prior.out_trade_no} 尚未确认完成，请先处理原单或等待关单后再修改人数/日期，切勿重复付款。`;
            return;
          }
        }
      } else if (draft && !draft.orderNo) {
        // Even when GET saw no order, an older POST could still commit later.
        // Correct the selection but KEEP THE SAME KEY so unique(buyer, intent)
        // selects one winner and cannot produce a second charge.
        draft.seatCount = selectedSeats;
        draft.unlockDate = chosenDate;
        draft.entry = curEntry;
      }

      if (!draft) {
        draft = {
          intent: randId('ci_'),
          orderNo: '',
          seatCount: selectedSeats,
          unlockDate: chosenDate,
          entry: curEntry,
          uncertain: false,
        };
      }
      // Mark uncertain BEFORE sending POST so network/5xx failure preserves same intent in-memory & storage!
      draft.uncertain = true;
      saveCheckoutDraft(draft);

      let ord;
      try {
        ord = await api('/api/hope/orders', 'POST', {
          quote_day: quote.quote_day,
          terms_version: quote.after_sales_terms_version,
          seat_count: draft.seatCount,
          unlock_date: draft.unlockDate,
          checkout_intent: draft.intent,
          agreed_after_sales: true,
          confirm_duplicate_purchase: $('confirm-dup').checked,
        });
      } catch (postErr) {
        // Some 4xx errors can happen AFTER an order was created (for example
        // upstream prepay). No error code alone may discard the key.
        saveCheckoutDraft(draft);
        if (postErr.message.includes("报价日期已变更") || postErr.message.includes("保存及退出说明已更新")) {
          $('agree-terms').checked = false;
          await loadCheckout();
          $('unlock-date').value = quote.unlock_date_default;
        }
        throw postErr;
      }
      draft.orderNo = ord.out_trade_no;
      draft.uncertain = false;
      saveCheckoutDraft(draft);

      if (ord.mock) {
        await api('/api/hope/mock/pay-success/' + encodeURIComponent(ord.out_trade_no), 'POST', {});
      } else if (ord.pay_params) {
        // Always proceed to server order query regardless of bridge result (never skip query!)
        await invokeWechatPay({ appId: session.appid, ...ord.pay_params }).catch(() => ({ ok: false }));
      }

      const checked = await api('/api/hope/orders/' + encodeURIComponent(ord.out_trade_no));
      box.hidden = false;
      if (['PAID', 'CLOSED', 'REFUNDED', 'ANOMALY_REVIEW'].includes(checked.pay_status)) {
        saveCheckoutDraft(null);
      }
      if (checked.pay_status === 'PAID') {
        box.innerHTML = `<div class="banner">支付成功！填写截止：${esc(checked.write_deadline_at)} · 开封日：${esc(checked.unlock_date)}</div>`;
        const row = document.createElement('div');
        row.className = 'row';
        const b1 = document.createElement('button');
        b1.className = 'btn primary'; b1.textContent = '开始写我的愿望';
        b1.onclick = () => loadHome();
        const b2 = document.createElement('button');
        b2.className = 'btn'; b2.textContent = '送给朋友';
        b2.onclick = () => loadHome();
        row.append(b1, b2);
        box.append(row);
      } else if (checked.pay_status === 'CLOSED') {
        box.textContent = '原订单已关闭，再次点击可重新下单。';
      } else {
        // Keep draft intact in sessionStorage while UNPAID!
        box.textContent = `订单 ${checked.out_trade_no} 支付结果正在确认，请勿重复付款；可稍后在“订单售后”中查看。`;
      }
    } catch (e) {
      toast(e.message);
    } finally {
      checkoutBusy = false;
      $('btn-pay').disabled = false;
    }
  };

  // ---- 2. My Wishes ("我的愿望" — Fix I05: independent notes, live responses & SMS cancel!) ----
  async function loadHome() {
    showView('home');
    const data = await api('/api/hope/wishes/mine');
    const list = $('my-wishes-list');
    if (!data.items.length) {
      list.innerHTML = '<p class="muted">还没有愿望记录，点击上方「许愿选购」开启你的跨年愿望。</p>';
      return;
    }
    list.replaceChildren(...data.items.map(item => {
      const card = document.createElement('div');
      card.className = 'subcard';
      card.innerHTML = `
        <div class="row between">
          <strong>开封日 ${esc(item.unlock_date)}</strong>
          <span class="small muted">${item.is_unlocked ? '已到期 · 免费开封' : `还剩 ${esc(item.remaining_days)} 天`}</span>
        </div>
        <div class="small muted">我的愿望：${esc(item.my_wish_status)} · 收到便笺 ${esc(item.received_notes_count)} · 礼物 ${esc(item.received_gifts_count)} · 朋友祝福 ${esc(item.blessing_count)} · 短信提醒 ${esc(item.sms_reminder_status)}</div>
      `;
      const actions = document.createElement('div');
      actions.className = 'row';
      const addCard = (label, type, url) => {
        const b=document.createElement('button'); b.className='btn small'; b.textContent=label;
        b.onclick=()=>showShareCard(type,url,new URL('/h5',location.origin).href);
        actions.append(b);
      };
      if (item.can_save_return_card) {
        addCard('保存我的回访凭证','回访凭证 · '+item.unlock_date,
                '/api/hope/experiences/'+item.experience_id+'/return-card.png');
        addCard('分享开封提醒卡','开封提醒 · '+item.unlock_date,'/api/hope/experiences/'+item.experience_id+'/return-card.png?reminder=true');
      }
      if (item.my_seat_id && item.my_wish_status === 'EDITING') {
        const b = document.createElement('button');
        b.className = 'btn primary small'; b.textContent = '继续写愿望';
        b.onclick = () => openStudio(item.my_seat_id, item.experience_id);
        actions.append(b);
      }
      if (item.sealed_wish_id && !item.is_unlocked) {
        const b = document.createElement('button');
        b.className = 'btn small'; b.textContent = '查看纪念票 / 祝福卡';
        b.onclick = () => openStudio(item.my_seat_id, item.experience_id);
        actions.append(b);
      }
      if (item.is_buyer) {
        const b = document.createElement('button');
        b.className = 'btn small'; b.textContent = '我送出的愿望';
        b.onclick = () => loadSentSeats(item.experience_id);
        actions.append(b);
      }
      // Fix I03 & I05: Independent sealed notes (pick ANY companion in 2-6 group) & ALL live shared items!
      let liveBox = null;
      if (item.write_window_active && item.companions_for_notes && item.companions_for_notes.length) {
        let compSelect = null;
        if (item.companions_for_notes.length > 1) {
          compSelect = document.createElement('select');
          compSelect.className = 'btn small';
          compSelect.setAttribute('aria-label', '选择同伴');
          item.companions_for_notes.forEach(c => {
            const opt = document.createElement('option');
            opt.value = String(c.user_id);
            opt.textContent = c.display_name;
            compSelect.append(opt);
          });
          actions.append(compSelect);
        }

        const bNote = document.createElement('button');
        bNote.className = 'btn small'; bNote.textContent = '给同伴寄密封便笺';
        bNote.onclick = async () => {
          const chosenId = compSelect ? Number(compSelect.value) : item.companions_for_notes[0].user_id;
          const comp = item.companions_for_notes.find(c => c.user_id === chosenId) || item.companions_for_notes[0];
          const sender = prompt('你的署名：', '我') || '同伴';
          const body = prompt(`写给 ${comp.display_name} 的密封便笺（开封日才看得见）：`);
          if (!body) return;
          try {
            await api(`/api/hope/experiences/${item.experience_id}/notes`, 'POST', {
              recipient_user_id: comp.user_id, sender_display_name: sender, body,
            });
            toast(`写给 ${comp.display_name} 的密封便笺已确认寄出！`);
          } catch (e) { toast(e.message); }
        };
        actions.append(bNote);

        liveBox = document.createElement('div');
        liveBox.hidden = true;
        liveBox.className = 'small';
        const bLive = document.createElement('button');
        bLive.className = 'btn small'; bLive.textContent = '查看同伴分享';
        bLive.onclick = async () => {
          try {
            const live = await api(`/api/hope/experiences/${item.experience_id}/shared-live`);
            if (!live.items.length) {
              liveBox.hidden = true;
              return toast('暂无同伴正在分享的愿望句子');
            }
            liveBox.hidden = false;
            liveBox.replaceChildren(...live.items.map(s => {
              const row = document.createElement('div');
              row.className = 'notice-box';
              row.innerHTML = `<strong>${esc(s.author_display_name)}</strong>：「${esc(s.sentence)}」`;
              const btn = document.createElement('button');
              btn.className = 'btn small'; btn.textContent = `回应 ${s.author_display_name}`;
              btn.onclick = async () => {
                const reply = prompt(`回应 ${s.author_display_name}（仅双方可见）：`);
                if (!reply) return;
                try {
                  await api(`/api/hope/shared/${s.shared_sentence_id}/respond`, 'POST', { body: reply });
                  toast('回应已记录！');
                } catch (e) { toast(e.message); }
              };
              row.append(btn);
              return row;
            }));
          } catch (e) { toast(e.message); }
        };
        actions.append(bLive);
      }
      if (item.is_unlocked) {
        const b = document.createElement('button');
        b.className = 'btn primary small'; b.textContent = '免费开封';
        b.onclick = () => loadUnlock(item.experience_id, item.sealed_wish_id);
        actions.append(b);
      }
      // Fix I03 & I05: Keep "取消短信提醒" available for ALL 3 active statuses (ACTIVE / SENDING / UNKNOWN_PENDING_QUERY) regardless of unlock date!
      const cancellableSmsStatuses = ['ACTIVE', 'SENDING', 'UNKNOWN_PENDING_QUERY'];
      if (cancellableSmsStatuses.includes(item.sms_reminder_status)) {
        const b = document.createElement('button');
        b.className = 'btn small'; b.textContent = '取消短信提醒';
        b.onclick = () => toggleSmsReminder(item.experience_id, item.sms_reminder_status);
        actions.append(b);
      } else if (!item.is_unlocked && item.has_unlockable_content) {
        const b = document.createElement('button');
        b.className = 'btn small'; b.textContent = '订阅开封短信';
        b.onclick = () => toggleSmsReminder(item.experience_id, item.sms_reminder_status);
        actions.append(b);
      }
      card.append(actions);
      if (liveBox) card.append(liveBox);
      return card;
    }));
  }

  async function toggleSmsReminder(expId, currentStatus) {
    try {
      if (['ACTIVE', 'SENDING', 'UNKNOWN_PENDING_QUERY'].includes(currentStatus)) {
        await api(`/api/hope/experiences/${expId}/sms-reminder`, 'DELETE');
        toast('已取消开封短信并清理手机号');
        return loadHome();
      }
      const phone = prompt('请输入本人 11 位手机号（不订阅也不影响按时开封）：');
      if (!phone) return;
      await api('/api/hope/sms/verify-code', 'POST', { phone });
      const code = prompt('验证码已发送，请输入 6 位短信验证码：');
      if (!code) return;
      await api(`/api/hope/experiences/${expId}/sms-reminder`, 'POST', { phone, code });
      toast('已订阅开封日短信提醒');
      loadHome();
    } catch (e) { toast(e.message); }
  }

  $('btn-share-acquire').onclick = () => {
    const url = new URL('/h5/share', location.origin).href;
    $('share-acquire-out').textContent = '复制无佣金分享链接：' + url;
  };
  $('btn-renew-wish').onclick = () => { location.href = '/h5/renew'; };
  $('btn-delete-mine').onclick = async () => {
    if (!confirm('确认删除你的私密愿望正文、草稿与问答记录？不影响他人已收到的独立内容与依法留存的交易记录。')) return;
    try {
      clearPrivateStudioDom();
      const res = await api('/api/hope/privacy/delete-mine', 'POST', { impact_acknowledged: true });
      toast('已完成删除，受理编号：' + res.request_no);
      loadHome();
    } catch (e) { toast(e.message); }
  };

  // ---- 3. Wish Studio (Fixes C10: complete private DOM clear, disable tabs on seal, epoch guard!) ----
  function lockStudioAsSealed(res) {
    studioSealed = true;
    clearPrivateStudioDom();
    $('tab-ai').disabled = true;
    $('tab-hand').disabled = true;
    $('studio-ai-panel').hidden = true;
    $('studio-draft-panel').hidden = true;
    $('studio-sealed-panel').hidden = false;
    $('sealed-ticket-meta').textContent = `编号：${res.ticket_no} · 开封日：${res.unlock_date} · 封存时剩余 ${res.remaining_days_at_seal} 天`;
    $('sealed-ticket-img').src = res.ticket_png_url || `/api/hope/tickets/${res.sealed_wish_id}/png`;
    $('blessing-qr-img').src = res.blessing_qr_url || `/api/hope/cards/qr.png?kind=blessing&token=${encodeURIComponent(res.blessing_card_token)}`;
    $('blessing-link').textContent = res.blessing_share_url || new URL(`/h5/b/${res.blessing_card_token}`, location.origin).href;
  }

  let seenVersion, seenText, seenTargets, seenDate;
  async function openStudio(seatId, expId) {
    clearPrivateStudioDom();
    activeSeatId = seatId;
    activeExpId = expId;
    studioSealed = false;
    const myEpoch = studioEpoch;
    showView('studio');
    const d = await api(`/api/hope/seats/${seatId}/draft`);
    if (myEpoch !== studioEpoch) return;
    if (d.status === 'SEALED') {
      lockStudioAsSealed(d);
      return;
    }
    if (d.status === 'EXPIRED' || d.status === 'DELETED') {
      toast('该愿望已过期或已删除，无法继续编辑');
      return loadHome();
    }
    $('tab-ai').disabled = false;
    $('tab-hand').disabled = false;
    studioReady = true;
    ['btn-save-draft', 'btn-ai-send', 'btn-ai-finish', 'btn-tone-gentle', 'btn-tone-firm', 'btn-confirm-seal']
      .forEach(id => { $(id).disabled = false; });
    $('studio-sealed-panel').hidden = true;
    $('studio-draft-panel').hidden = false;
    $('studio-ai-panel').hidden = false;
    $('studio-meta').textContent = `开封日：${d.unlock_date} · 填写截止：${d.write_deadline_at} · 已追问 ${d.followup_count}/4 次`;
    seenVersion = d.draft_version; seenText = d.current_wish || ''; seenDate = d.unlock_date; seenTargets = d.shared_targets || [];
    $('draft-text').value = seenText;
    $('draft-text').disabled = false;
    $('ai-input').disabled = false;
    if (d.pending_question) {
      $('ai-log').textContent = d.pending_question.question;
      $('ai-options').replaceChildren(...d.pending_question.options.map(opt => { const b = document.createElement('button'); b.textContent = opt; b.onclick = () => { $('ai-input').value = opt; }; return b; }));
    }
    if (d.ai_analysis) {
      $('ai-analysis-box').hidden = false;
      $('ai-analysis-box').textContent = 'AI 简析（仅供参考）：' + d.ai_analysis;
    } else {
      $('ai-analysis-box').hidden = true;
    }

    const sc = $('share-companions');
    if (d.eligible_companions && d.eligible_companions.length) {
      sc.replaceChildren(...d.eligible_companions.map(c => {
        const b = document.createElement('button');
        b.className = 'btn small';
        b.textContent = '给 ' + c.display_name + ' 看这一句';
        b.onclick = async () => {
          if (!studioReady || studioSealed || seatId !== activeSeatId || myEpoch !== studioEpoch) return;
          const mySeat = seatId;
          const clickEpoch = studioEpoch;
          const wishText = $('draft-text').value;
          try {
            const saved = await api(`/api/hope/seats/${mySeat}/draft`, 'PUT', { wish_text: wishText, expected_draft_version: seenVersion });
            if (clickEpoch !== studioEpoch || mySeat !== activeSeatId || studioSealed) return;
            seenVersion = saved.draft_version; seenText = wishText.trim(); if (saved.shares_invalidated) seenTargets = [];
            await api(`/api/hope/seats/${mySeat}/share`, 'POST', {
              target_user_id: c.user_id,
              expected_draft_version: saved.draft_version,
            });
            if (clickEpoch !== studioEpoch) return;
            if (!seenTargets.some(t => t.target_user_id === c.user_id)) seenTargets.push({target_user_id:c.user_id,target_name:c.display_name});
            toast('已分享给 ' + c.display_name);
          } catch (e) { toast(e.message); }
        };
        return b;
      }));
    } else {
      sc.textContent = '暂无已领取的自填同伴可分享。';
    }

    const live = await api(`/api/hope/experiences/${expId}/shared-live`);
    if (myEpoch !== studioEpoch || studioSealed) return;
    $('incoming-shared-box').hidden = !live.items.length;
    $('incoming-shared-list').replaceChildren(...live.items.map(s => {
      const box = document.createElement('div');
      box.className = 'notice-box';
      box.innerHTML = `<strong>${esc(s.author_display_name)}</strong>：「${esc(s.sentence)}」`;
      const btn = document.createElement('button');
      btn.className = 'btn small'; btn.textContent = '当场回应一句';
      btn.onclick = async () => {
        const body = prompt('写下你的回应（仅你们双方可见）：');
        if (!body) return;
        try {
          await api(`/api/hope/shared/${s.shared_sentence_id}/respond`, 'POST', { body });
          toast('回应已记录');
        } catch (e) { toast(e.message); }
      };
      box.append(btn);
      return box;
    }));
  }

  $('tab-ai').onclick = () => {
    if (studioSealed) return;
    $('tab-ai').classList.add('active');
    $('tab-hand').classList.remove('active');
    $('studio-ai-panel').hidden = false;
  };
  $('tab-hand').onclick = () => {
    if (studioSealed) return;
    $('tab-hand').classList.add('active');
    $('tab-ai').classList.remove('active');
    $('studio-ai-panel').hidden = true;
  };

  async function sendAi(finishNow) {
    if (!studioReady || studioSealed) return;
    const text = $('ai-input').value.trim();
    if (!text && !finishNow) return toast('请先写一句想法');
    const myEpoch = studioEpoch;
    const mySeat = activeSeatId;
    const wishAtRequest = $('draft-text').value;
    try {
      if (text) {
        const u = document.createElement('div'); u.className = 'msg user'; u.textContent = text;
        $('ai-log').append(u);
      }
      const res = await api(`/api/hope/seats/${mySeat}/ai/turn`, 'POST', {
        request_id: randId('ai_'), expected_draft_version: seenVersion, user_input: text, finish_now: finishNow,
      });
      // Fix C10: drop stale late response if user navigated, sealed, or switched seat!
      if (myEpoch !== studioEpoch || mySeat !== activeSeatId || studioSealed) return;
      $('ai-input').value = '';
      if (res.type !== 'draft' && Number.isInteger(res.draft_version) && res.draft_version > seenVersion) {
        const localEdit = $('draft-text').value.trim() !== seenText;
        if (localEdit) return toast('AI 已保留原话；当前未保存编辑请先复制，再重新打开草稿核对。');
        seenVersion = res.draft_version;
        seenText = res.current_wish;
        seenTargets = [];
        $('draft-text').value = seenText;
      }
      if (res.type === 'ask') {
        const m = document.createElement('div'); m.className = 'msg ai'; m.textContent = res.question;
        $('ai-log').append(m);
        $('ai-options').replaceChildren(...(res.options || []).map(opt => {
          const c = document.createElement('button'); c.className = 'btn small'; c.textContent = opt;
          c.onclick = () => { if (!studioSealed) $('ai-input').value = opt; };
          return c;
        }));
      } else if (res.type === 'draft') {
        if ($('draft-text').value !== wishAtRequest) {
          return toast('AI 已保存候选愿望；你的本地修改仍保留。请先复制修改，再重新打开草稿核对。');
        }
        $('ai-analysis-box').hidden = false;
        $('ai-analysis-box').textContent = 'AI 简析：' + res.analysis;
        if (res.draft_version !== seenVersion) seenTargets = [];
        seenVersion = res.draft_version; seenText = res.candidate_wish;
        $('draft-text').value = res.candidate_wish;
        toast('已整理出候选愿望，可自由修改或确认封存');
      } else {
        toast(res.message || 'AI 暂不可用，已保留原话，可直接手写');
      }
    } catch (e) { if (myEpoch === studioEpoch && mySeat === activeSeatId && !studioSealed) toast(e.message); }
  }
  $('btn-ai-send').onclick = () => sendAi(false);
  $('btn-ai-finish').onclick = () => sendAi(true);

  $('btn-save-draft').onclick = async () => {
    if (!studioReady || studioSealed) return;
    const mySeat = activeSeatId;
    const myEpoch = studioEpoch;
    try {
      const text = $('draft-text').value.trim();
      const r = await api(`/api/hope/seats/${mySeat}/draft`, 'PUT', { wish_text: text, expected_draft_version: seenVersion });
      if (mySeat !== activeSeatId || myEpoch !== studioEpoch || studioSealed) return;
      seenVersion = r.draft_version; seenText = text; if (r.shares_invalidated) seenTargets = [];
      toast(r.shares_invalidated ? '草稿已更新（原分享与回应已失效，新稿默认私密）' : '草稿已保存');
    } catch (e) { if (myEpoch === studioEpoch && mySeat === activeSeatId && !studioSealed) toast(e.message); }
  };

  async function switchTone(tone) {
    if (!studioReady || studioSealed) return;
    const myEpoch = studioEpoch;
    const mySeat = activeSeatId;
    const wishAtRequest = $('draft-text').value;
    try {
      const r = await api(`/api/hope/seats/${mySeat}/ai/tone`, 'POST', { request_id: randId('tn_'), expected_draft_version: seenVersion, target_tone: tone });
      if (myEpoch !== studioEpoch || mySeat !== activeSeatId || studioSealed) return;
      if ($('draft-text').value !== wishAtRequest) {
        return toast('换语气结果已保存；你的本地修改仍保留。请先复制修改，再重新打开草稿核对。');
      }
      if (r.draft_version !== seenVersion) seenTargets = [];
      seenVersion = r.draft_version; seenText = r.candidate_wish;
      $('draft-text').value = r.candidate_wish;
      toast('已完成换语气（每席限一次）');
    } catch (e) { if (myEpoch === studioEpoch && mySeat === activeSeatId && !studioSealed) toast(e.message); }
  }
  $('btn-tone-gentle').onclick = () => switchTone('gentle');
  $('btn-tone-firm').onclick = () => switchTone('firm');

  $('btn-confirm-seal').onclick = async () => {
    if (!studioReady || studioSealed) return;
    const mySeat = activeSeatId;
    const myEpoch = studioEpoch;
    const wishText = $('draft-text').value;
    if (!mySeat) return;
    const targets = wishText.trim() === seenText ? seenTargets : [];
    if (!confirm(`确认封存：${wishText}\n开封日：${seenDate}\n可看这一句：${targets.map(t=>t.target_name).join('、') || '仅本人'}\n封存后不可修改。`)) return;
    try {
      const res = await api(`/api/hope/seats/${mySeat}/seal`, 'POST', {
        confirmed_explicitly: true, final_wish_override: wishText,
        expected_draft_version: seenVersion, expected_target_ids: targets.map(t=>t.target_user_id),
      });
      if (myEpoch !== studioEpoch || mySeat !== activeSeatId || studioSealed) return;
      lockStudioAsSealed(res);
      toast('愿望已封存！');
    } catch (e) { if (myEpoch === studioEpoch && mySeat === activeSeatId && !studioSealed) toast(e.message); }
  };

  // ---- 4. Sent Seats (Fix I05: show saveable inline QR card!) ----
  function clearShareCard() {
    const card=$('share-card-modal');
    if (card) card.hidden=true;
    $('share-card-qr')?.removeAttribute?.('src');
    const link=$('share-card-url'), meta=$('share-card-meta');
    if(link) link.textContent='';
    if(meta) meta.textContent='';
    resetInviteShare();
  }
  function showShareCard(title, qrUrl, shareUrl, info = "", invitation = false) {
    $('share-card-title').textContent = title;
    const meta=$('share-card-meta'); if (meta) meta.textContent=info;
    $('share-card-qr').src = qrUrl;
    $('share-card-url').textContent = shareUrl;
    $('share-card-modal').hidden = false;
    if(invitation) prepareInviteShare(shareUrl); else resetInviteShare();
  }
  $('btn-close-card').onclick = clearShareCard;

  async function loadSentSeats(expId, opts = {}) {
    activeExpId = expId;
    showView('sent');
    if (!opts.keepCardModal) clearShareCard();
    const data = await api(`/api/hope/experiences/${expId}/sent`);
    $('sent-meta').textContent = `共同开封日：${data.unlock_date} · 填写截止：${data.write_deadline_at}`;
    const list = $('sent-seats-list');
    list.replaceChildren(...data.seats.map(s => {
      const card = document.createElement('div');
      card.className = 'subcard';
      card.innerHTML = `<strong>${esc(s.display_label)}</strong> · ${esc(s.usage_status)} ${s.write_window_ended ? '（填写期已结束）' : ''}`
        + (s.buyer_private_memo ? `<div class="small muted">我的备注：${esc(s.buyer_private_memo)}</div>` : '');
      const row = document.createElement('div'); row.className = 'row';
      if (!s.is_used && !s.write_window_ended) {
        const bInv = document.createElement('button');
        bInv.className = 'btn primary small'; bInv.textContent = s.active_invite_token ? '重新生成邀请卡' : '请你写（发邀请+夹便笺）';
        bInv.onclick = async () => {
          const sender = prompt('你的署名：', '我') || '朋友';
          const label = prompt('对方称呼（可选）：', s.display_label) || '';
          const note = prompt('给对方夹一张密封便笺（可选，开封日才看得见）：', '') || '';
          try {
            const r = await api(`/api/hope/seats/${s.seat_id}/invite`, 'POST', {
              sender_display_name: sender, recipient_label: label, attached_note_body: note,
            });
            if ($('view-sent').hidden || activeExpId!==expId) return;
            await loadSentSeats(expId, { keepCardModal: true });
            if ($('view-sent').hidden || activeExpId!==expId) return;
            showShareCard('自填邀请卡（请私发给朋友）', r.qr_png_url, r.share_url,
              '发件人：'+sender+' · 填写截止：'+new Date(r.write_deadline_at).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai'})+'（北京时间） · 开封日：'+r.unlock_date,true);
          } catch (e) { toast(e.message); }
        };
        row.append(bInv);

        if (s.active_invite_token) {
          const bShow = document.createElement('button');
          bShow.className = 'btn small'; bShow.textContent = '查看邀请二维码';
          bShow.onclick = async () => {
            try {
              const info=await api('/api/hope/invites/'+encodeURIComponent(s.active_invite_token));
              if ($('view-sent').hidden || activeExpId!==expId || info.status!=='SELF_SENDER') return;
              showShareCard('自填邀请卡（请私发给朋友）',
                `/api/hope/cards/qr.png?kind=invite&token=${encodeURIComponent(s.active_invite_token)}`,
                new URL(`/h5/c/${s.active_invite_token}`,location.origin).href,
                '发件人：'+info.sender_display_name+' · 填写截止：'+new Date(info.write_deadline_at).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai'})+'（北京时间） · 开封日：'+info.unlock_date,true);
            } catch(e) { toast(e.message); }
          };
          row.append(bShow);

          const bRev = document.createElement('button');
          bRev.className = 'btn small'; bRev.textContent = '撤回邀请';
          bRev.onclick = async () => {
            await api(`/api/hope/seats/${s.seat_id}/invite/revoke`, 'POST', {});
            toast('已撤回邀请并作废旧卡及旧便笺');
            loadSentSeats(expId);
          };
          row.append(bRev);
        }

        const bGift = document.createElement('button');
        bGift.className = 'btn small'; bGift.textContent = '我替你许愿（代写封存）';
        bGift.onclick = async () => {
          const sender = prompt('你的署名：', '我') || '朋友';
          const label = prompt('收礼人称呼：', '') || '';
          const body = prompt('写下「我希望你……」：', '');
          if (!body) return;
          try {
            const r = await api(`/api/hope/seats/${s.seat_id}/gift`, 'POST', {
              author_display_name: sender, recipient_label: label, body,
            });
            await loadSentSeats(expId, { keepCardModal: true });
            showShareCard('代写礼物卡（可立即送或到期再送）', r.qr_png_url, r.share_url);
          } catch (e) { toast(e.message); }
        };
        row.append(bGift);
      }

      if (s.gift && !s.gift.is_bound) {
        if (s.gift.active_card_token) {
          const bGShow = document.createElement('button');
          bGShow.className = 'btn small'; bGShow.textContent = '查看礼物二维码';
          bGShow.onclick = () => showShareCard(
            '代写礼物卡（核对短码后绑定收件人）',
            `/api/hope/cards/qr.png?kind=gift&token=${encodeURIComponent(s.gift.active_card_token)}`,
            new URL(`/h5/g/${s.gift.active_card_token}`, location.origin).href
          );
          row.append(bGShow);
        }
        const bRe = document.createElement('button');
        bRe.className = 'btn small'; bRe.textContent = '重发礼物卡';
        bRe.onclick = async () => {
          const r = await api(`/api/hope/gifts/${s.gift.gift_id}/reissue`, 'POST', {});
          await loadSentSeats(expId, { keepCardModal: true });
          showShareCard('新代写礼物卡', r.qr_png_url, r.share_url);
        };
        row.append(bRe);
        (s.gift.pending_claims || []).forEach(c => {
          const bC = document.createElement('button');
          bC.className = 'btn primary small'; bC.textContent = `确认 ${c.applicant_display_name} 的收礼申请`;
          bC.onclick = async () => {
            const code = prompt('请输入收件人页面显示的 6 位核对短码：');
            if (!code) return;
            try {
              await api(`/api/hope/gifts/claims/${c.claim_request_id}/confirm`, 'POST', { verify_code: code });
              toast('已完成礼物收件人绑定！');
              loadSentSeats(expId);
            } catch (e) { toast(e.message); }
          };
          row.append(bC);
        });
      }
      card.append(row);
      return card;
    }));
  }

  // ---- 5. Invite / Gift / Blessing / Unlock / Orders / Vendor ----
  async function loadInviteView(token) {
    showView('invite');
    $('btn-unbox-sound').onclick = playGentleChime;
    $('btn-unbox-skip').onclick = async () => {
      $('invite-unbox').hidden = true;
      const box = $('invite-detail');
      box.hidden = false;
      const info = await api('/api/hope/invites/' + encodeURIComponent(token));
      box.innerHTML = `<p><strong>${esc(info.sender_display_name || '朋友')}</strong>：${esc(info.already_paid_notice || '')}</p>
        <p class="small muted">开封日：${esc(info.unlock_date || '-')} · 填写截止：${esc(info.write_deadline_at || '-')}</p>`;
      if (info.status === 'CLAIMABLE') {
        const btn = document.createElement('button');
        btn.className = 'btn primary full'; btn.textContent = '确认领取这份愿望名额（免费）';
        btn.onclick = async () => {
          const name = prompt('填写你的署名（可选）：', info.recipient_label || '') || '';
          const res = await api('/api/hope/invites/' + encodeURIComponent(token) + '/claim', 'POST', { claimer_display_name: name });
          toast('领取成功！现在去写愿望吧');
          openStudio(res.seat_id, res.experience_id);
        };
        box.append(btn);
      } else if (info.status === 'ALREADY_MINE') {
        const btn = document.createElement('button');
        btn.className = 'btn primary full'; btn.textContent = '进入我的愿望';
        btn.onclick = () => openStudio(info.seat_id, info.experience_id);
        box.append(btn);
      } else {
        const p = document.createElement('p'); p.className = 'warn-text'; p.textContent = info.reason || '邀请已失效';
        box.append(p);
      }
    };
  }

  async function loadGiftView(token) {
    showView('gift');
    const info = await api('/api/hope/gifts/card/' + encodeURIComponent(token));
    const box = $('gift-detail');
    box.innerHTML = `<p>来自：${esc(info.author_display_name || '朋友')} · 开封日：${esc(info.unlock_date || '-')}</p>`;
    if (info.status === 'APPLICABLE') {
      const btn = document.createElement('button');
      btn.className = 'btn primary full'; btn.textContent = '申请收下这份礼物（生成核对短码）';
      btn.onclick = async () => {
        const name = prompt('你的称呼（方便赠送人识别）：', '') || '';
        const res = await api(`/api/hope/gifts/card/${encodeURIComponent(token)}/apply`, 'POST', { applicant_display_name: name });
        const b = document.createElement('div'); b.className = 'banner';
        b.innerHTML = `你的 6 位核对短码：<strong>${esc(res.verify_code)}</strong><br>${esc(res.notice)}`;
        box.append(b);
      };
      box.append(btn);
    } else {
      const p = document.createElement('p'); p.className = 'muted';
      p.textContent = info.reason || '已绑定，请前往「我的愿望」查看';
      box.append(p);
    }
  }

  async function loadBlessingView(token) {
    showView('blessing');
    const info = await api('/api/hope/blessings/' + encodeURIComponent(token));
    const box = $('blessing-detail');
    if (info.status !== 'OPEN') {
      box.innerHTML = `<p class="muted">${esc(info.reason || '祝福收集已截止')}</p>`;
      return;
    }
    box.innerHTML = `<p>收件人：<strong>${esc(info.recipient_display_name)}</strong> · 开封日：${esc(info.unlock_date)}</p>
      <input id="bls-name" placeholder="你的署名" />
      <textarea id="bls-body" rows="3" placeholder="写一句祝福，开封日零点对方会拆开"></textarea>
      <label class="check"><input type="checkbox" id="bls-ok" /><span>我确认收件人无误</span></label>
      <button id="bls-submit" class="btn primary full">封存这份祝福（免费）</button>`;
    $('bls-submit').onclick = async () => {
      try {
        await api('/api/hope/blessings/' + encodeURIComponent(token), 'POST', {
          author_display_name: $('bls-name').value,
          body: $('bls-body').value,
          confirmed_recipient: $('bls-ok').checked,
        });
        box.innerHTML = '<div class="banner">你的祝福已封存！</div>';
      } catch (e) { toast(e.message); }
    };
  }

  async function loadUnlock(expId, sealedWishId) {
    showView('unlock');
    const out = $('unlock-content');
    out.replaceChildren();
    if (sealedWishId) {
      const w = await api(`/api/hope/wishes/${sealedWishId}/open`, 'POST', {});
      if (w.stage === 'REVISIT_QUESTION') {
        const card = document.createElement('div');
        card.className = 'subcard';
        card.innerHTML = `<h3>先用现在的想法，回答当年这道题</h3><p><strong>${esc(w.revisit_question)}</strong></p>
          <textarea id="revisit-ans" rows="3" placeholder="写下你现在的回答……"></textarea>`;
        const row = document.createElement('div'); row.className = 'row';
        const b1 = document.createElement('button'); b1.className = 'btn primary'; b1.textContent = '提交并打开愿望';
        b1.onclick = async () => {
          await api(`/api/hope/wishes/${sealedWishId}/open`, 'POST', {
            revisit_action: 'ANSWER', revisit_new_answer: $('revisit-ans').value,
          });
          loadUnlock(expId, sealedWishId);
        };
        const b2 = document.createElement('button'); b2.className = 'btn'; b2.textContent = '跳过，直接打开';
        b2.onclick = async () => {
          await api(`/api/hope/wishes/${sealedWishId}/open`, 'POST', { revisit_action: 'SKIP' });
          loadUnlock(expId, sealedWishId);
        };
        row.append(b1, b2); card.append(row); out.append(card);
        return;
      }
      const wCard = document.createElement('div');
      wCard.className = 'subcard';
      wCard.innerHTML = `<h3>当年封存的愿望</h3><p><strong>${esc(w.final_wish)}</strong></p>`
        + (w.revisit_question ? `<div class="notice-box">原题：${esc(w.revisit_question)}<br>当年回答：${esc(w.revisit_old_answer)}<br>现在回答：${esc(w.revisit_new_answer || '（已跳过）')}</div>` : '')
        + (w.ai_analysis ? `<p class="small muted">当年简析（AI 辅助）：${esc(w.ai_analysis)}</p>` : '');
      for (const line of [w.original_input && ('当年的原话：' + w.original_input), ...(w.qa_history || []).map(t => (t.role === 'AI_ASK' ? '当年提问：' : '当年记录：') + t.content), w.outcome && ('上次记录：' + ({ACHIEVED:'已实现',PARTIAL:'部分实现',IN_PROGRESS:'仍在努力',LET_GO:'不再想实现'}[w.outcome.outcome_status] || '') + ' ' + (w.outcome.reflection || ''))].filter(Boolean)) {
        const p = document.createElement('p'); p.textContent = line; wCard.append(p);
      }
      const oRow = document.createElement('div'); oRow.className = 'row';
      [['ACHIEVED', '已实现'], ['PARTIAL', '部分实现'], ['IN_PROGRESS', '仍在努力'], ['LET_GO', '不再想实现']].forEach(([st, lb]) => {
        const b = document.createElement('button'); b.className = 'btn small'; b.textContent = lb;
        b.onclick = async () => {
          const refl = prompt('写一句只有自己可见的感想（可选）：', '') || '';
          await api(`/api/hope/wishes/${sealedWishId}/outcome`, 'POST', { outcome_status: st, reflection: refl });
          toast('已记录结局（仅本人可见）');
        };
        oRow.append(b);
      });
      wCard.append(oRow); out.append(wCard);
    }

    const items = await api(`/api/hope/experiences/${expId}/open-items`);
    const renderBlock = (title, arr, fmt) => {
      if (!arr || !arr.length) return;
      const b = document.createElement('div'); b.className = 'subcard';
      b.innerHTML = `<h3>${esc(title)}</h3>` + arr.map(fmt).join('');
      out.append(b);
    };
    renderBlock('收到的密封便笺', items.received_notes, n => `<p><strong>${esc(n.sender_display_name)}</strong>：${esc(n.body)}</p>`);
    renderBlock('代写愿望礼物', items.gifts, g => `<p><strong>${esc(g.author_display_name)}</strong>：${esc(g.body)}</p>`);
    renderBlock('共同约定（分享句与回应）', items.shared_sentences, s =>
      `<p><strong>${esc(s.author_display_name)}</strong>：「${esc(s.sentence)}」</p>` +
      (s.responses || []).map(r => `<p class="small muted">回应：${esc(r.body)}</p>`).join(''));
    if (items.free_blessings?.length) {
      const box=document.createElement('div'); box.className='subcard';
      const h=document.createElement('h3'); h.textContent='朋友留下的免费祝福'; box.append(h);
      for (const f of items.free_blessings) {
        const line=document.createElement('p'); line.textContent=f.author_display_name+'：'+f.body;
        const report=document.createElement('button'); report.className='btn small'; report.textContent='举报这条祝福';
        report.onclick=async()=>{
          const reason=prompt('请填写举报原因，不必复制私密正文。');
          if (!reason?.trim()) return;
          try {
            await api('/api/hope/reports','POST',{target_type:'FREE_BLESSING',target_id:f.blessing_id,reason});
            report.disabled=true; report.textContent='已提交举报';
          } catch(e) { toast(e.message); }
        };
        box.append(line,report);
      }
      out.append(box);
    }
  }

  async function loadOrders() {
    showView('orders');
    const data = await api('/api/hope/orders/mine');
    const list = $('orders-list');
    if (!data.items.length) { list.textContent = '暂无订单记录。'; return; }
    list.replaceChildren(...data.items.map(o => {
      const card = document.createElement('div'); card.className = 'subcard';
      card.innerHTML = `<strong>${esc(o.out_trade_no)}</strong> · ${esc(o.seat_count)}人 · ${esc(fenToYuan(o.amount_fen))} · ${esc(o.pay_status)}
        <div class="small muted">开封日：${esc(o.unlock_date)}</div>`;
      if (['PAID', 'ANOMALY_REVIEW', 'REFUNDED'].includes(o.pay_status)) {
        const b = document.createElement('a'); b.className = 'btn small'; b.textContent = '售后工单与进度';
        b.href = '/h5/cases?role=buyer&ref=' + encodeURIComponent(o.out_trade_no);
        card.append(b);
      }
      (o.appeals || []).forEach(a => {
        const p = document.createElement('div'); p.className = 'small muted';
        p.textContent = `申诉 ${a.appeal_no}：${a.status} ${a.resolution_note || ''}`;
        card.append(p);
      });
      return card;
    }));
  }

  async function loadVendor(activateToken = '', offset = 0, period = 'today') {
    showView('vendor');
    const box = $('vendor-body');
    if (activateToken) {
      clearVendor();
      box.innerHTML = `<input id="v-name" placeholder="摊主称呼" />
        <input id="v-real" placeholder="实名姓名（用于分账核验）" />
        <input id="v-phone" placeholder="联系手机号" />
        <button id="v-act" class="btn primary full">绑定摊主码，提交运营核验</button>`;
      const activationButton=$('v-act');
      activationButton.onclick = async () => {
        try {
          await api('/api/hope/vendor/activate', 'POST', {
            activation_token: activateToken,
            display_name: $('v-name').value,
            real_name: $('v-real').value,
            phone: $('v-phone').value,
          });
          if ($('view-vendor').hidden || $('v-act')!==activationButton) return;
          toast('摊主码已绑定；运营完成身份核验后可推广收款。');
          loadVendor();
        } catch (e) { toast(e.message); }
      };
      return;
    }
    const owner=session?.user_id;
    if (!vendorPage || vendorPage.owner!==owner) {
      clearVendor();
      const status=document.createElement('p'), live=document.createElement('div'), period=document.createElement('div');
      status.setAttribute('role','status');
      status.textContent='正在获取佣金状态';
      box.replaceChildren(status,live,period);
      vendorPage={owner,status,live,period,lastOk:null};
    }
    vendorLive?.stop();
    const page=vendorPage;
    vendorLive=window.HopeVendorLive.create({
      read: signal=>api('/api/hope/vendor/dashboard?offset='+offset+'&period='+period,'GET',undefined,signal),
      result: d=>{
        if (vendorPage!==page) return;
        if (d.viewer_user_id!==owner || session?.user_id!==owner) {
          clearVendor();
          box.textContent='账号已更换，已清除旧数据；请从微信重新进入。';
          return;
        }
        const when=new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Shanghai',dateStyle:'medium',timeStyle:'medium'});
        page.lastOk=when.format(new Date(d.observed_at));
        page.status.textContent='状态更新：'+page.lastOk+'（北京时间）';
        page.live.innerHTML = `<p>摊主：<strong>${esc(d.vendor_name)}</strong> · 已到账：${esc(fenToYuan(d.summary.settled_commission_fen))} · 处理中：${esc(fenToYuan(d.summary.processing_commission_fen))} · 待核实：${esc(fenToYuan(d.summary.pending_verify_fen))} · 本期实际到账：${esc(fenToYuan(d.summary.arrived_in_period_fen))}</p>`
          + d.orders.map(o => `<div class="subcard small">${esc(o.order_ref)} · ${esc(o.seat_count)}人单 · 订单原价 ${esc(fenToYuan(o.order_amount_fen))} · 佣金 ${esc(fenToYuan(o.commission_fen))} · <strong>${esc(o.payout_status)}</strong>
          <div>支付：${esc(when.format(new Date(o.paid_at)))} · 到账：${o.receiver_success_at?esc(when.format(new Date(o.receiver_success_at))):'待确认'}（北京时间）
          · 退款：${esc(fenToYuan(o.refund_fen))}${o.refund_fen>0?'（已退款）':''}</div><a href="/h5/cases?role=vendor&amp;ref=${encodeURIComponent(o.case_ref)}">反馈或查看工单</a></div>`).join('');
        const nav = (title, next) => {const b=document.createElement('button');b.textContent=title;b.onclick=()=>loadVendor('',next,period).catch(e=>toast(e.message));page.live.append(b);};
        for(const [k,label] of [['today','今天'],['yesterday','昨天'],['week','近 7 天'],['all','累计']]) {
          const b=document.createElement('button'); b.textContent=label; b.disabled=k===period;
          b.onclick=()=>loadVendor('',0,k).catch(e=>toast(e.message)); page.live.append(b);
        }
        for(const qr of d.promo_codes||[]) {
          if(!qr.code) continue;
          const p=document.createElement('p'), a=document.createElement('a');
          a.textContent='放大或下载公开推广码 · '+qr.label;
          a.href='/api/hope/vendor/promotion/'+encodeURIComponent(qr.code)+'/qr.png'; a.target='_blank'; a.rel='noopener';
          const img=document.createElement('img'); img.src=a.href; img.alt='公开推广码'; img.width=144;
          a.append(img); p.append(a);page.live.append(p);
        }
        if(offset>0) nav('上一页', Math.max(0,offset-50));
        if(d.next_offset!==null) nav('下一页',d.next_offset);
        if (!page.period.childElementCount) window.HopeReports?.mount(page.period,true,
          path => fetch(path,{cache:'no-store',credentials:'same-origin'}));
      },
      error: err=>{
        if (vendorPage!==page) return;
        if ([401,403,404].includes(err.status)) {
          clearVendor();
          box.textContent='摊主身份已失效，已清除旧数据；请从微信重新进入。';
          return;
        }
        page.status.textContent=page.lastOk
          ? '刷新失败；保留上次成功数据 '+page.lastOk+'（北京时间，可能已过期）。'
          : '暂时无法获取佣金状态，稍后重试。';
      },
    });
    vendorLive.start(!document.hidden);
  }

  document.addEventListener('visibilitychange', () => {
    vendorLive?.setVisible(!document.hidden && !$('view-vendor').hidden);
  });
  window.addEventListener('pagehide', () => {
    if(vendorPage) clearVendor();
  });

  window.addEventListener('pageshow', e => { if (e.persisted) location.reload(); });

  document.querySelectorAll('[data-nav]').forEach(btn => {
    btn.onclick = () => {
      const target = btn.getAttribute('data-nav');
      if (target === 'checkout') loadCheckout();
      else if (target === 'home') loadHome();
      else if (target === 'orders') loadOrders();
      else if (target === 'vendor') loadVendor();
    };
  });

  async function boot() {
    try {
      session = await api('/api/hope/session');
      if (session.is_vendor) $('nav-vendor').hidden = false;
      initWechatShareSdk();
      const params = new URLSearchParams(location.search);
      const view = params.get('view') || (session.entry === 'ORGANIC' ? 'home' : 'checkout');
      const token = params.get('token') || '';
      if (view === 'invite' && token) await loadInviteView(token);
      else if (view === 'gift' && token) await loadGiftView(token);
      else if (view === 'blessing' && token) await loadBlessingView(token);
      else if (view === 'vendor_activate' && token) await loadVendor(token);
      else if (view === 'vendor') await loadVendor();
      else if (view === 'home') await loadHome();
      else if (view === 'orders') await loadOrders();
      else await loadCheckout();
    } catch (e) {
      toast(e.message);
    }
  }
  boot();
})();

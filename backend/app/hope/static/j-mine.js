'use strict';
// Presentation components: only callers supply authenticated facts and mutations.
window.HopeJMine = (() => {
  const node=(tag,cls,...children)=>{const e=document.createElement(tag);if(cls)e.className=cls;e.append(...children.flat().filter(x=>x!=null&&x!==false));return e;};
  const div=(c,...x)=>node('div',c,...x);
  const icon=n=>{const i=node('i');i.dataset.icon=n;i.setAttribute('aria-hidden','true');return i;};
  const button=(t,f,c='',i)=>{const e=node('button',c,t,i&&icon(i));e.type='button';e.onclick=f;return e;};
  const link=(t,u,c='',i)=>{const e=node('a',c,t,i&&icon(i));e.href=u;return e;};
  const primary=(t,f)=>button(t,f,'primary','arrow'),secondary=(t,f)=>button(t,f,'secondary','right'),aside=(t,f)=>button(t,f,'','right');
  const tag=t=>node('span','tag',t),label=t=>div('ornament',t),sub=t=>node('p','explain',t);
  const line=(a,b)=>div('fieldline',node('span','',a),node('b','',b));
  const block=(a,b)=>div('info',node('b','',a),node('p','',b));
  const hint=(s,i='key')=>div('hint',icon(i),s),seam=()=>div('seam',icon('floret'));
  const total=(a,b)=>div('bigvalue',node('small','',a),b),slip=(...x)=>node('section','slip',...x);
  const gift=()=>{const x=div('package');x.setAttribute('aria-hidden','true');return x;};
  const lock=()=>node('span','locked',icon('key'),'仅自己可见');
  const date=s=>s?String(s).replaceAll('-','.'):'—';
  const dateTime=(s,sec=false)=>{
    const d=new Date(s);if(!s||!Number.isFinite(d.getTime()))return '—';
    return new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Shanghai',year:'numeric',month:'2-digit',day:'2-digit',
      hour:'2-digit',minute:'2-digit',...(sec?{second:'2-digit'}:{})}).format(d).replaceAll('-','.');
  };
  const money=x=>x==null?'—':'¥'+(Number(x)/100).toFixed(2);
  const status=s=>({PAID:'已支付',UNPAID:'正在确认',CLOSED:'已关闭',REFUNDED:'已退款',ANOMALY_REVIEW:'支付待核实'})[s]||s;
  function screen(n,title,top,content,actions,style,back) {
    const b=back?button('',back,'back'):node('span');if(back)b.append(icon('back'),'返回');
    const j=node('article','j-screen additional '+style,node('header','bar',b,node('h2','',title),top||node('span')),
      style==='free purchases'?div('order-scroll',content):style.split(' ').includes('free')?content:div('paper',content),node('footer','actions',actions));
    j.dataset.jPage=String(n);return j;
  }
  function archiveCard(item,main,rest) {
    const expiredEmpty=!item.write_window_active&&!item.has_unlockable_content&&item.my_wish_status==='EXPIRED';
    const letters=window.HopeFolio?.letterProgress(item);
    const [state,mark]=expiredEmpty?['填写已截止','clock2']:item.wish_opened||letters==='read'?['已开封','bookmark']:
      letters==='remaining'?['还有 '+item.unread_letters+' 封未拆','openletter']:item.is_unlocked&&item.has_unlockable_content?['可以拆了','openletter']
      :item.product_version===2&&item.my_wish_status==='EXPIRED'&&item.has_unlockable_content?['来信待开封','mail']
      :({SEALED:['已封存','key'],DELETED:['已删除','mail'],EDITING:['待填写','pen'],EXPIRED:['未完成，已到截止','clock2'],NONE:['收到的礼物与便笺','mail']})[item.my_wish_status]||['愿望记录','mail'];
    const when=expiredEmpty?dateTime(item.write_deadline_at).slice(0,10):item.my_wish_status==='EDITING'?dateTime(item.write_deadline_at).slice(5)+' 截止':date(item.unlock_date)+(item.is_unlocked?'':' 开封');
    const info=expiredEmpty?['未封存，暂无可读内容']:[];
    if(item.blessing_count)info.push('收到 '+item.blessing_count+' 份祝福');
    if(item.received_notes_count)info.push(item.product_version===2?item.received_notes_count+' 封来信'+(item.unread_letters?' · '+item.unread_letters+' 封未读':''):item.received_notes_count+' 张便笺');
    if(item.received_gifts_count)info.push(item.received_gifts_count+' 份礼物');
    if(!info.length)info.push(item.is_buyer?'自己购买':item.my_seat_id?'来自好友的邀请':'收礼或便笺');
    if(main){main.className='j-inline-link';main.append(icon('right'));}
    const meta=item.has_unlockable_content&&({ACTIVE:'已开启短信提醒',SENDING:'开封短信发送中',UNKNOWN_PENDING_QUERY:'短信状态待确认',SENT:'已发送开封短信',
      FAILED:'短信发送失败',CANCELLED:'短信已取消',
      FAILED_FINAL:item.sms_reminder_terminal==='FAILED'
        ?'开封短信发送失败。仍可用原微信在「我的存折」免费开封。'
        :'未能确认开封短信送达，不会自动重发。仍可用原微信在「我的存折」免费开封。'})[item.sms_reminder_status];
    if(item.product_version===2&&window.HopeAlbum)return window.HopeAlbum.archiveCard(item,state,when,info,main,rest,meta);
    const toggle=rest.length?node('summary','','⋯'):null;
    if(toggle)toggle.setAttribute('aria-label','更多操作');
    const legacyCard=slip(div('archive-row',icon(mark),node('span','',state),node('time','',when)),
      div('slipbottom',node('span','',info.join(' · ')),main),meta&&sub(meta),
      toggle?node('details','j-more',toggle,div('row',rest)):null);
    legacyCard.dataset.purchase=item.is_buyer?'own':'gift';return legacyCard;
  }
  function archive(cards,{modern,pending,orders,sent,history,vendor,offer,extra,back,canSubscribe,initialFilter,onFilter,backLabel,scoped}) {
    if(modern&&window.HopeAlbum)return window.HopeAlbum.archive(cards,{pending,orders,sent,history,vendor,offer,extra,back,initialFilter,onFilter,backLabel,scoped});
    return screen(21,'我的存折',aside('订单',orders),[div('salute',node('h3','','我的记录'),node('p','','用原微信就能找回'),gift()),
      ...(cards.length?cards:[slip(sub('还没有愿望记录。'))]),canSubscribe&&hint('请保存回访凭证，也可自愿开启备用短信。','bell')],
      [sent?primary(modern?'我的邀请':'我送出的愿望',sent):offer,div('j-archive-tools',history&&secondary('我送出的愿望',history),vendor&&secondary('我的摊位',vendor),extra)],'free archive',back);
  }
  function arrival(item,{open,share,back}) {
    if(item.product_version===2&&window.HopeAlbum)return window.HopeAlbum.arrival(item,{open,share,back});
    const things=[item.sealed_wish_id?'一份愿望':null,item.product_version===2?(item.received_notes_count?item.received_notes_count+' 封来信':null):item.received_notes_count===1?'一张便笺':item.received_notes_count?item.received_notes_count+' 张便笺':null,
      item.received_gifts_count?item.received_gifts_count+' 份代写礼物':null].filter(Boolean);
    return screen(23,'我的存折',window.HopeJSound?.button(true),[label(date(item.unlock_date)),node('h3','','你等的这一天，到了。'),
      div('gift-stage',div('orbit'),gift(),icon('star'),icon('star')),node('h4','',things.join('，')||'到期内容'),
      sub((item.blessing_count?'还有 '+item.blessing_count+' 份朋友留给你的祝福。\n':'')+'不用等同伴，今天就可以自己拆开。'),
      seam(),hint('开封和以后回看都免费。')],[primary('打开这份礼物',open),share&&secondary('提醒同伴回来',share)],'arrival',back);
  }
  // No phone number is kept. A new navigation reads the server's authoritative
  // cooldown if necessary; old timers retire when their view leaves the DOM.
  function reminder(item,{request,save,ticket,back,mock}) {
    const phone=node('input','j-sms-phone'),code=node('input','j-sms-code'),note=sub('');
    Object.assign(phone,{type:'tel',inputMode:'tel',autocomplete:'tel-national',pattern:'1[3-9][0-9]{9}',required:true,maxLength:11,placeholder:'请输入本人手机号'});
    Object.assign(code,{inputMode:'numeric',autocomplete:'one-time-code',pattern:'[0-9]{6}',required:true,maxLength:6,placeholder:'输入验证码',hidden:true});
    phone.setAttribute('aria-label','本人手机号');code.setAttribute('aria-label','验证码');
    note.classList.add('j-sms-status');note.setAttribute('role','status');
    const status=(text,sent=false)=>{
      note.toggleAttribute('data-sms-fit',sent);note.textContent=text;
    };
    let currentPhone='',requesting=false,saving=false,verifyFromArchive=false,phoneEdit=0;
    let until=0, ticker=0;
    const ready=()=>!!currentPhone&&phone.value===currentPhone&&code.validity.valid;
    const sync=()=>{
      submit.disabled=requesting||saving||verifyFromArchive||!ready();const left=Math.max(0,Math.ceil((until-Date.now())/1000));
      get.disabled=requesting||saving||verifyFromArchive||left>0;
      get.textContent=left?left+' 秒后重发':currentPhone?'重新获取验证码':'获取验证码';
      phone.disabled=code.disabled=saving||verifyFromArchive;
    };
    const submit=primary('开启短信提醒',async()=>{
      if(saving||requesting||verifyFromArchive||!ready())return;
      note.removeAttribute('data-sms-fit');
      saving=true;sync();
      try{await save(currentPhone,code.value);phone.value='';code.value='';currentPhone='';}
      catch(err){
        if(!note.isConnected||err?.name==='StalePage')return;
        if(err?.reason==='SMS_OPEN_NOW'){
          verifyFromArchive=true;status('已到开封日。请返回「我的存折」直接打开，不用开启短信提醒。');
        }else if(err?.reason==='SMS_CODE_LOCKED'){
          currentPhone='';code.value='';code.hidden=true;status('验证码未通过，原码已不能使用。请手动获取新码。');
        }else if(err?.reason==='SMS_FINAL_OR_INFLIGHT'){
          verifyFromArchive=true;status('原提醒已经发送或仍待确认，不会重复开启，也未使用验证码。请返回「我的存折」查看。');
        }else if(err?.status===400){
          status('验证码未通过。请核对最新短信；如果已经过期，请重新获取验证码。');
        }else{
          // A lost reply can follow an already-committed subscription. Let
          // the authenticated archive provide the outcome; never retry it for the user.
          verifyFromArchive=true;
          status('短信提醒设置结果未确认。请返回「我的存折」刷新查看，不要重复提交。');
        }
      }finally{saving=false;if(submit.isConnected)sync();}
    });
    phone.oninput=()=>{++phoneEdit;currentPhone='';code.value='';code.hidden=true;status('');sync();};
    code.oninput=sync;
    const cooldown=(seconds)=>{
      until=Date.now()+1000*Math.max(0,Math.min(60,seconds));clearInterval(ticker);
      sync();ticker=setInterval(()=>{if(!get.isConnected||Date.now()>=until)clearInterval(ticker);if(get.isConnected)sync();},250);
    };
    const get=button('获取验证码',async()=>{
      if(requesting||saving||verifyFromArchive||Date.now()<until||!phone.reportValidity())return;
      const number=phone.value,edit=phoneEdit;
      // A replacement may become the newest server challenge before its reply
      // arrives. Never reuse the six digits typed for the previous challenge.
      code.value='';requesting=true;sync();
      note.removeAttribute('data-sms-fit');
      try{
        const receipt=await request(number);
        if(phone.isConnected&&edit===phoneEdit&&phone.value===number){
          currentPhone=number;code.value='';code.hidden=false;cooldown(60);
          status(receipt?.delivery_status==='UNKNOWN'?'渠道尚未确认发送。如已收到，请输入最新验证码；不会自动重发。':mock?'模拟环境，不发送真实短信。':'请使用 5 分钟内收到的验证码。',true);
          code.focus();
        }
      }catch(err){
        if(!note.isConnected||edit!==phoneEdit||phone.value!==number||err?.name==='StalePage')return;
        if(err?.reason==='SMS_DAILY_LIMIT')status('今日验证码请求已达限额。不开启也能按时开封。');
        else if(err?.reason==='SMS_COOLDOWN'&&err.retryAfter>0){
          cooldown(err.retryAfter);
          status('请等待倒计时结束后重发；没有确认本次发送成功。');
        }
        else if(err?.status===429)status('验证码请求已受限，请稍后再试。不开启也能开封。');
        else if(err?.reason==='SMS_OPEN_NOW'){
          verifyFromArchive=true;status('已到开封日。请返回「我的存折」直接打开，不用开启短信提醒。');
        }
        else if(err?.status===400){
          currentPhone='';code.hidden=true;status('未发送验证码。请核对本人 11 位中国大陆手机号。');
        }else if(err?.status===403||err?.status===404){
          verifyFromArchive=true;status('当前不能为这份愿望开启提醒，请返回「我的存折」核对。');
        }else if(err?.reason==='SMS_UNAVAILABLE'){
          status('暂时无法获取验证码。不开启也能按时开封。');
        }else{
          currentPhone=number;code.value='';code.hidden=false;cooldown(60);
          status('未确认验证码是否发出。如已收到，请手动输入最新一条短信的验证码；不会自动重发。');
        }
      }finally{requesting=false;if(get.isConnected)sync();}
    },'tag');
    sync();
    return screen(22,'开封提醒',lock(),[label('只在开封日提醒一次'),node('h3','',date(item.unlock_date),node('br'),'记得回来拆礼物。'),
      sub('只提醒你自己。号码不会给同伴或摊主。'),seam(),node('label','fieldline',node('span','','手机号'),phone),
      div('j-sms-code-block',div('fieldline',node('span','','验证码'),div('j-code-input',code,get)),note),
      block('不留手机号也能打开',ticket?'请保存回访凭证。到那天，用原微信扫码进「我的存折」就能找到。':'到那天，用原微信进「我的存折」就能找到。'),
      sub('可随时取消，不开启提醒不影响开封。')],
      [submit,ticket&&secondary('先保存凭证',ticket)],'reminder j-sms-reminder',back);
  }
  function outcome({w,unlockDate,save,back}) {
    let current=w.outcome?.outcome_status||'';
    const reflection=node('textarea','hand');reflection.rows=2;reflection.value=w.outcome?.reflection||'';window.HopeText.bind(reflection,300);
    reflection.setAttribute('aria-label','再给自己留一句话');
    const submit=primary('保存这段后来',()=>{if(window.HopeText.check(reflection))return save(current,window.HopeText.trim(reflection.value));});submit.disabled=!current;
    const bs=Object.entries({ACHIEVED:'已实现',PARTIAL:'部分实现',IN_PROGRESS:'仍在努力',LET_GO:'不再想实现'}).map(([key,t])=>{
      const b=button(t,()=>{current=key;bs.forEach(x=>x.setAttribute('aria-pressed',String(x.dataset.outcome===current)));submit.disabled=false;});
      b.dataset.outcome=key;b.setAttribute('aria-pressed',String(key===current));return b;
    });
    const when=/^\d{4}-12-31$/.test(unlockDate)?'跨年夜 · '+unlockDate.slice(0,4):unlockDate?date(unlockDate):'只留给自己';
    return screen(24,'后来的故事',lock(),[label(when),node('h3','','这个愿望，后来呢？'),
      div('outcomes',bs),div('message',node('h4','','再给自己留一句话',icon('quill')),reflection),
      sub('这次记录只留给自己。即使曾经分享过愿望，也不会自动发给朋友。')],
      [submit,secondary('再读一次',back)],'stationery j-outcome-form',back);
  }
  function orders(items,detail,back,evaluatedAt,buyerCasePath,pager={}) {
    const year=dateTime(evaluatedAt).slice(0,4);
    const eligible=items.map(o=>[o,buyerCasePath(o)]).filter(([,path])=>path);
    // This is only a chooser: no default order, submission or mutation on open.
    // Generate its contents on demand so the normal list stays lightweight.
    const chooser=node('section','slip j-support-picker');chooser.hidden=true;chooser.id='j-support-picker';
    chooser.setAttribute('aria-label','选择售后订单');
    const toggle=eligible.length?aside('申诉',()=>{
      if(!chooser.hidden){closePicker();return;}
      const rows=eligible.map(([o,path])=>{
        const a=link('',path+'&mode=progress','j-support-receipt');
        a.append(node('strong','',status(o.pay_status)+' · 订单金额 '+money(o.amount_fen)+' · '+o.seat_count+' 人'),
          node('span','','订单 '+o.out_trade_no),icon('right'));
        return a;
      });
      chooser.replaceChildren(node('h4','','选择一笔订单'),sub('先查看该笔订单的售后记录，不会提交申诉。'),...rows);
      chooser.hidden=false;toggle.setAttribute('aria-expanded','true');
    }):null;
    function closePicker(){chooser.hidden=true;chooser.replaceChildren();toggle.setAttribute('aria-expanded','false');toggle.focus();}
    if(toggle){toggle.setAttribute('aria-expanded','false');toggle.setAttribute('aria-controls',chooser.id);}
    chooser.onkeydown=e=>{if(e.key==='Escape'){e.preventDefault();closePicker();}};
    const pages=pager.previous||pager.next?node('nav','j-pages',
      pager.previous&&button('上一页',pager.previous,'btn small'),pager.next&&button('更早订单',pager.next,'btn small')):null;
    if(pages)pages.setAttribute('aria-label','订单记录分页');
    return screen(25,'我的订单',toggle,[chooser,div('list-title',node('h3','',pager.previous?'更早的订单':'最近的订单'),node('p','','只显示你付款的记录')),
      ...(items.length?items.map(o=>{
        const ref=String(o.out_trade_no);
        const toggle=node('summary','',node('b','',ref.length>14?ref.slice(0,2)+'…'+ref.slice(-8):ref),icon('right'));
        toggle.setAttribute('aria-label','查看完整订单编号 '+ref);
        const value=node('input','j-order-full-ref');value.defaultValue=ref;value.readOnly=true;
        value.addEventListener('focus',()=>value.select());
        const paidDate=o.paid_at?dateTime(o.paid_at):'—';
        const paid=paidDate!=='—';
        const shortPaid=paid&&paidDate.startsWith(year+'.')?paidDate.slice(5).replace(' ','　'):paidDate;
        const time=paid?node('time','',shortPaid):null;
        const fullTime=paid?node('time','','支付时间：'+paidDate+'（北京时间）'):null;
        if(paid){time.dateTime=fullTime.dateTime=o.paid_at;time.title=fullTime.textContent;}
        const amount=money(o.amount_fen).replace(/\.00$/,'');
        return slip(div('archive-row j-order-status',
          node('details','j-order-disclosure',toggle,div('j-order-tools',node('label','','完整订单编号',value),fullTime)),
          node('time','',status(o.pay_status))),
          div('slipbottom',node('strong','',amount),button('查看详情',()=>detail(o),'j-purchase-detail','right')),
          node('p','explain',time,paid?'　·　':null,o.seat_count+' 人'));
      }):[slip(sub('暂无订单记录。'))]),
      pages,sub('如遇扣款后未开通，请先查看原单状态。')],[primary('回到我的存折',back)],'free purchases',back);
  }
  function order(o,{back,manage,check,appeal,progress,requestFulfillment}) {
    const ref=String(o.out_trade_no);
    const reference=idDisclosure(ref,'订单编号','j-record-id');
    const actions=[manage&&primary('管理送出的 '+(o.seat_count-1)+' 份礼物',manage),check&&primary('只查询支付结果',check),
      requestFulfillment&&primary('申请补发原单',requestFulfillment),
      (appeal||progress)&&div('j-customer-tools j-order-secondary',
        appeal&&link('有疑问，提交申诉',appeal,'secondary j-open-complaint','right'),
        progress&&link('申诉进度',progress,'secondary j-open-progress','right'))];
    return screen(26,'订单详情',node('span','',status(o.pay_status)),[
      label(o.pay_status==='PAID'?'支付成功':status(o.pay_status)),total(o.paid_at&&o.payer_total_fen!=null?'实付':'订单金额',money(o.paid_at?o.payer_total_fen??o.amount_fen:o.amount_fen)),seam(),
      ref.length>16?div('fieldline j-record-line',node('span','','订单编号'),reference):line('订单编号',ref),
      line('套餐',o.seat_count+' 人 · 含本人'),line('支付时间',dateTime(o.paid_at)),
      line('填写截止',dateTime(o.write_deadline_at)),line('统一开封',date(o.unlock_date)+' 00:00'),
      sub('未写完的名额到期失效，不影响已封存的愿望。付款记录不会显示任何人的愿望正文。'),
      ...(o.appeals||[]).map(x=>block('申诉 '+x.appeal_no,(({SUBMITTED:'待受理',UNDER_REVIEW:'正在核实',APPROVED_REFUND:'已核准退款',REJECTED:'已驳回',COMPLETED:'已处理',RESOLVED_NO_REFUND:'已结案（未退款）',MANUAL_CHANNEL_REQUIRED:'需要人工处理'})[x.status]||'待核对')+(x.resolution_note?' · '+x.resolution_note:'')))
    ],actions,'records j-customer-order',back);
  }
  function idDisclosure(ref,caption,cls,visible=''){
    const value=node('input','j-order-full-ref');value.value=ref;value.readOnly=true;
    value.addEventListener('focus',()=>value.select());
    const summary=node('summary','',visible||ref.slice(0,2)+'…'+ref.slice(-8),icon('right'));
    summary.setAttribute('aria-label','查看完整'+caption);
    return node('details',cls,summary,div('j-order-tools',node('label','','完整'+caption,value)));
  }
  const vendorRange=d=>d.period_start?(d.period_start===d.period_end?date(d.period_start).slice(5):date(d.period_start).slice(5)+'–'+date(d.period_end).slice(5)):'累计';
  const vendorUpdated=d=>node('p','explain j-vendor-update','北京时间 '+dateTime(d.observed_at,true)+' 更新');
  function vendorDashboard(d,{period,selectPeriod,showOrders,dates,refresh,back}) {
    const s=d.summary, available=d.promo_codes.some(q=>q.code);
    const filters=div('period',...Object.entries({today:'今天',yesterday:'昨天',week:'近 7 天',all:'累计'}).map(([k,t])=>{
      const b=button(t,()=>selectPeriod(k));b.setAttribute('aria-pressed',String(period===k));return b;
    }));
    if(dates)filters.append(button('自选时段',dates));
    if(d.period_start)filters.append(node('b','',vendorRange(d)));
    const metric=(t,x)=>node('p','',t,node('b','',x));
    const tiles=d.promo_codes.map(q=>{
      if(!q.code)return slip(sub(q.label+' · 当前不可推广；历史订单与工单仍可查。'));
      const path='/api/hope/vendor/promotion/'+encodeURIComponent(q.code)+'/qr.png';
      const qr=node('img','sample');qr.src=path;qr.alt='公开推广码';qr.loading='lazy';qr.width=84;qr.height=84;
      const a=link('',path,'sharecode');a.target='_blank';a.rel='noopener';
      // Keep the actual published rule and case-specific code visible to assistive
      // technology, with a shorter equivalent for the already fixed-commission rule.
      const fixed=/^每笔合资格直接新购固定佣金 (¥\d+)(?:\.00)?$/.exec(d.commission_rule);
      const shortRule=fixed?'合资格直接新购 '+fixed[1]:d.commission_rule;
      a.setAttribute('aria-label','我的推广码 · '+q.label+'。'+d.commission_rule+'。点按放大');
      a.title='我的推广码 · '+q.label+'。'+d.commission_rule;
      a.append(node('span','j-qr-square',qr),
        node('span','j-qr-caption',node('b','', '我的推广码 · '+q.label),node('span','',shortRule),node('span','','点按放大')));
      return slip(a);
    });
    return screen(34,d.vendor_name,button('刷新',refresh),[filters,
      sub('摊主编号 '+d.vendor_id+' · 有效扫码 '+(d.valid_scans??'—')+' 次'),
      slip(div('vstatus','佣金已到账',node('span','tag '+(available?'':'j-tag-neutral'),available?'可推广':'不可推广')),node('strong','money',money(s.settled_commission_fen)),
        div('twins',metric('处理中',money(s.processing_commission_fen)),metric('待核实',money(s.pending_verify_fen)),metric('本期实际到账',money(s.arrived_in_period_fen)))),
      slip(div('twins',metric('成交',s.eligible_orders+' 笔'),s.order_total_fen==null?null:metric('订单金额',money(s.order_total_fen))),
        aside('看明细',showOrders)),
      ...tiles,vendorUpdated(d)],[primary('查看推广订单',showOrders)],'free vendor workspace',back);
  }
  function vendorOrders(d,{back,problem,selectPeriod,selectPayout,dates,next,prev}) {
    const filters=node('select','j-period-filter',node('option','','筛选'));
    filters.setAttribute('aria-label','筛选付款时间');filters.dataset.vendorFocus='paid-date';
    filters.firstElementChild.value='';filters.firstElementChild.disabled=true;
    for(const [value,name] of Object.entries({today:'今天',yesterday:'昨天',week:'近 7 天',all:'累计'})){
      const opt=node('option','',name);opt.value=value;filters.append(opt);
    }
    filters.value=d.period==='custom'?'':(d.period||'');filters.onchange=()=>{if(filters.value)selectPeriod(filters.value);};
    const states=node('select','j-payout-filter');states.setAttribute('aria-label','筛选佣金状态');states.dataset.vendorFocus='payout';
    for(const [value,name] of Object.entries({'':'全部佣金状态',SETTLED:'已到账',PROCESSING:'处理中',VERIFY:'待核实',CANCELLED:'佣金已取消',NONE:'不计佣'})){
      const option=node('option','',name);option.value=value;option.selected=value===(d.payout||'');states.append(option);
    }
    states.onchange=()=>selectPayout?.(states.value);
    const picker=div('j-vendor-filters',filters,states,dates&&button('自选时段',dates));
    const items=d.orders.map(o=>{
      const pending=o.payout_status==='待核实';
      const ref=String(o.order_ref||o.case_ref||'');
      const tail=ref.length>9?'…'+ref.slice(-7):ref;
      const summary=node('summary','',node('span','','查询编号 '+tail),!pending&&node('span','j-order-feedback','反馈'),icon('right'));
      summary.setAttribute('aria-label',(pending?'查看完整查询编号 ':'查看查询编号和反馈 ')+ref);
      const full=node('input','j-order-full-ref');
      full.readOnly=true;full.value=ref;full.addEventListener('focus',()=>full.select());
      const actions=node('details','j-order-disclosure',summary,
        div('j-order-tools',node('label','','完整查询编号',full),
          o.refund_fen>0&&node('p','j-refund-context','历史佣金记录按实际到账情况保留。'),
          !pending&&link('反馈或查看工单','/h5/cases?role=vendor&ref='+encodeURIComponent(o.case_ref),'','right')));
      const state=button(o.payout_status,()=>problem(o),'tag '+(pending?'j-tag-warn':o.payout_status==='已到账'?'':'j-tag-neutral'),'right');
      if(pending)state.setAttribute('aria-label','查看待核实佣金');
      return slip(div('vstatus j-order-status',actions,state),
        line(dateTime(o.paid_at,true),o.customer_amount_fen!=null?'实付 '+money(o.customer_amount_fen):'订单原价 '+money(o.order_amount_fen)),
        line(o.receiver_success_at?dateTime(o.receiver_success_at,true):['佣金已取消','不计佣'].includes(o.payout_status)?'无到账':o.payout_status==='处理中'?'分账处理中':'到账待确认','佣金 '+money(o.commission_fen)),
        o.refund_fen>0&&sub('已退款 '+money(o.refund_fen)));
    });
    return screen(35,'推广订单',picker,[div('list-title',node('h3','',d.vendor_name),node('p','',vendorRange(d)+'　按顾客支付时间倒序')),
      ...(items.length?items:[slip(sub(d.has_sales===false?'当前已绑定，尚无推广成交。':d.payout?'此筛选暂无记录；本期到账可能来自更早的订单。':'此时段暂无推广成交；本期到账可能来自更早的订单。'))]),
      sub('合计到账 '+money(d.summary.settled_commission_fen)+'。按顾客支付日期统计。'),vendorUpdated(d),
      div('j-pages',prev&&aside('上一页',prev),next&&aside('下一页',next))],[primary('回到我的摊位',back)],'free vendor vlist',back);
  }
  function vendorProblem(d,o,back) {
    const pending=o.payout_status==='待核实';
    const ref=String(o.order_ref||o.case_ref||'');
    const tail=ref.length>9?'…'+ref.slice(-7):ref;
    const shown=node('summary','ornament','查询编号 '+tail,icon('right'));
    shown.setAttribute('aria-label','查看完整查询编号 '+ref);
    const full=node('input','j-order-full-ref');full.readOnly=true;full.value=ref;
    full.addEventListener('focus',()=>full.select());
    const reference=node('details','j-order-disclosure j-issue-ref',shown,
      div('j-order-tools',node('label','','完整查询编号',full)));
    return screen(36,d.vendor_name,node('span','',o.payout_status),[reference,
      total(pending?'待核实佣金':'佣金',money(o.commission_fen)),
      line('付款时间',dateTime(o.paid_at,true)),line(o.customer_amount_fen!=null?'顾客实付':'订单原价',money(o.customer_amount_fen??o.order_amount_fen)),
      line('退款情况',o.refund_fen>0?'已退 '+money(o.refund_fen):'暂无已确认退款'),
      line('到账时间',dateTime(o.receiver_success_at,true)),block(pending?'还没有确认到账':o.payout_status,
        pending?'收款明细正在核对。请保留查询编号，无需重复操作。':'请以上方核验结果为准。'),
      line('反馈原因',tag(pending?'到账待确认':'工单')),vendorUpdated(d)],
      [link('反馈或查看工单','/h5/cases?role=vendor&ref='+encodeURIComponent(o.case_ref),'primary','arrow'),secondary('返回摊主工作台',back)],'vendor records',back);
  }
  return {node,icon,button,link,primary,secondary,screen,label,sub,line,block,hint,seam,total,dateTime,
    archiveCard,archive,arrival,reminder,outcome,orders,order,idDisclosure,vendorDashboard,vendorOrders,vendorProblem};
})();

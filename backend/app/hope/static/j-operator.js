'use strict';
// Presentation for the authenticated HOPE J workbench. No fixture data or new
// privileged operations; all figures use the existing reconciliation scopes.
(() => {
  const panels = [...document.querySelectorAll('#operations [data-panel]')];
  if (!panels.length) return;
  const $ = id => document.getElementById(id);
  const endpoint = '/api/hope/admin/reports/';
  const snapshotTime = new Intl.DateTimeFormat('zh-CN', {
    timeZone:'Asia/Shanghai', dateStyle:'short', timeStyle:'short',
  });
  const workbenchTime = new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Shanghai',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hourCycle:'h23'});
  const nav = [...document.querySelectorAll('#operations aside nav a')];
  const reportTypes = {codes:'codes',shops:'vendors',payments:'orders',ledger:'funds'};
  const loaded = new Set(), scalars = new Map();
  // In-memory, signed-session-only cache of the last successful data per
  // exact scope, kept separately for the two independent summary sources.
  const summarySnapshots={orders:new Map(),vendors:new Map()};
  const summaryStatus=document.createElement('p');
  summaryStatus.className='op-hint';summaryStatus.setAttribute('role','status');summaryStatus.hidden=true;
  $('ops-summary-figures').before(summaryStatus);
  const retrySummary=()=>$('ops-summary-query').requestSubmit();
  let session = 0, summaryGeneration=0, drill = null, codeMetrics = null, codeScope = {}, lastUsage=null, reportQueue=Promise.resolve();
  // Each snapshot creation competes for an insertion slot on the server.
  // Serialize creation/exports from this workbench, including rapid tab changes.
  function reportRequest(path) {
    const version=session;
    const job=reportQueue.catch(()=>{}).then(()=>{
      if(version!==session || !window.HopeAdmin.isSignedIn()) throw new Error('查询已取消');
      return window.HopeAdmin.request(path);
    });
    reportQueue=job;
    return job;
  }
  function node(tag, label, classes) {
    const el = document.createElement(tag);
    if (label !== undefined) el.textContent = label;
    if (classes) el.className = classes;
    return el;
  }
  function money(fen) {
    return fen === null || fen === undefined ? '待核实' : '¥' + (Number(fen)/100).toFixed(2);
  }
  const count = n => n == null ? '—' : String(n);
  const percent = n => n == null ? '—' : new Intl.NumberFormat('zh-CN',{style:'percent',maximumFractionDigits:1}).format(n);
  function line(name, value) {
    const row = node('div',undefined,'op-line');
    row.append(node('span',name),node('b',value));
    return row;
  }
  function card(title, children, ...extras) {
    const card=node('div',undefined,'op-card'), heading=node('h3',title);
    heading.append(...extras.filter(Boolean));
    card.append(heading,...children);
    return card;
  }
  function link(target,label,params,metric=null) {
    const a=node('a',label+' ›');a.href='#ops-'+target;
    if(params)a.onclick=e=>{e.preventDefault();openReport(target,params,metric);};
    return a;
  }
  // The seller aggregate uses a narrower server-side attribution
  // predicate than the original-order report exposes. Limit the latter
  // to the same source and scope, and mark it as a comparison, not the
  // exact vendor-attributed set.
  const promoScope=scope=>({...scope,source:scope.source||'DIRECT_SCAN'});
  const vendorMetric=(kind,value,data)=>({kind,value,asOf:data.as_of,from:data.from,to:data.to,filters:promoScope(window.HopeReports.scopeFilters(data))});
  function openReport(target,filters,orderMetric=null) {
    drill={key:target,filters,orderMetric};
    if(target==='codes')document.dispatchEvent(new CustomEvent('hope:code-scope',{detail:filters}));
    const hash='#ops-'+target;
    if(location.hash===hash)navigate();
    else location.hash=hash;
  }
  function table(cols, rows) {
    if (!rows.length) return node('p','所选期间无匹配记录。','op-hint');
    const wrap=node('div',undefined,'op-table'), table=node('table'), head=node('thead'), headRow=node('tr'), body=node('tbody');
    for(const label of cols){const th=node('th',label);th.scope='col';headRow.append(th);}
    head.append(headRow);
    for(const result of rows) {
      const row=node('tr');
      for(const value of result) row.append(node('td',value==null?'—':String(value)));
      body.append(row);
    }
    table.append(head,body);wrap.append(table);return wrap;
  }
  function stats(key, rows) {
    const el=$('ops-'+key+'-figures');
    el.replaceChildren(...rows.map(([label,value,desc,target])=>{
      const a=node('a');a.href='#ops-'+target;
      a.append(node('small',label),node('strong',value),node('span',desc));
      return a;
    }));
  }
  function meter(name,n,max,unit='',cl='') {
    const row=node('div',undefined,'meter '+cl), bar=node('i'),fill=node('b');
    bar.setAttribute('aria-hidden','true');
    fill.style.width=(n==null || !max ? 0 : Math.max(0,Math.min(100,100*n/max)))+'%';
    bar.append(fill);
    row.append(node('span',name),bar,node('strong',n==null?'不披露':n+unit));
    return row;
  }
  const day=s=>typeof s==='string'?s.slice(0,10):'';
  const dotted=s=>day(s).replaceAll('-','.');
  function filterText(key,text,supplement='') {
    const label=$('ops-'+key+'-time').parentElement.querySelector('.op-filter-description');
    if(label){label.textContent=text+(supplement?' · '+supplement:'');}
  }
  function when(key,data) {
    const el=$('ops-'+key+'-time');
    if (data.as_of) {
      el.textContent=(key==='usage'?'截至 ':'')+'北京时间 '+workbenchTime.format(new Date(data.as_of))+(key==='usage'?'':' 更新');
      el.title=snapshotTime.format(new Date(data.as_of))+'（北京时间）';
    }
    if(key==='usage')return;
    const f=data.filters||{};
    const whenText=f.undated?'待核日期 · 不限日期':data.range_mode==='ORDER_LIFETIME'?'原单全周期 · 跨日':
      f.start && f.end ? dotted(f.start)+' — '+dotted(f.end).slice(5) :
      f.from_time||f.to_time ? '按所选时刻' :
      day(data.from) && day(data.to) ? dotted(data.from)+' — '+dotted(data.to).slice(5)+'（止日不含）':'全站';
    const conditions=Object.entries(f).filter(([name,value])=>Boolean(value)&&!['start','end','from_time','to_time','crossday','sort'].includes(name));
    filterText(key,whenText,conditions.length?'已筛选 '+conditions.length+' 项（含范围条件以外）':'');
  }
  function renderCodes() {
    const c=codeMetrics;
    if(!c) return;
    const values=[['累计生成',c.generated,'已生成，不等于发出',null],
      ['已发出',c.delivered,'曾登记实际交付（含已暂停、作废）','EVER_DELIVERED'],
      ['已绑定',c.ever_bound,'曾核实绑定（含已暂停、作废）','EVER_BOUND'],
      ['可推广',c.available,'当前可推广','AVAILABLE'],['已暂停',c.paused,'当前待复核','PAUSED'],
      ['已作废',c.disabled,'永久作废，不可恢复','DISABLED']];
    const figures=$('ops-codes-figures');
    const currentFocus=[...figures.querySelectorAll('a')].indexOf(document.activeElement);
    stats('codes',values.map(([label,v,desc])=>[label,v==null?'—':v+' 张',desc,'codes']));
    figures.querySelectorAll('a').forEach((anchor,i)=>{
      anchor.onclick=e=>{
        e.preventDefault();
        document.dispatchEvent(new CustomEvent('hope:code-scope',{detail:{...codeScope,state:values[i][3]}}));
      };
      if(i===currentFocus)anchor.focus({preventScroll:true});
    });
  }
  function renderGlobalCodes(c) {
    const values=[['累计生成',c.generated],['已发出',c.delivered],['已绑定',c.ever_bound],
      ['可推广',c.available],['已暂停',c.paused],['已作废',c.disabled]];
    $('ops-code-meter').replaceChildren(...values.map(([label,n],i)=>meter(label,n,c.generated,'',i===3?'safe':'')),
      node('p','创建和重复印刷不增加实际交付数。','op-hint'));
  }
  function renderSummary(data) {
    const s=data.summary;
    stats('summary',[
      ['顾客实付',!s.paid_count?'无确认付款':s.unknown_customer_count===s.paid_count?'待核实':s.unknown_customer_count?'部分待核':money(s.known_customer_fen),
        count(s.paid_count)+' 笔 · 订单总额 '+money(s.gross_fen)+(s.unknown_customer_count?' · '+window.HopeReports.customerPaidReceipt(s.paid_count,s.known_customer_fen,s.unknown_customer_count):''),'payments'],
      ['成功退款',money(s.refund_fen),'按原支付日归集 · 仅成功退款','payments'],
      ['应分佣金',money(s.expected_fen),'按服务端核验规则汇总','payments'],
      ['参考余额',money(s.reference_balance_fen),'订单额扣退款和应分（原支付日）','payments'],
      ['非推广确认支付',count(s.non_promo_count)+' 笔','自然、分享等非推广来源','payments'],
      ['付款待核',count(s.anomaly_count)+' 笔','未作正常履约或到账确认','payments'],
    ]);
    const split=node('div',undefined,'op-split'),track=node('div',undefined,'track'), fill=node('b');
    split.append(node('strong',money(s.settled_fen)),document.createTextNode('已到账'),node('span',money(s.verify_fen)+' 待核实'));
    const max=s.settled_fen+s.verify_fen+s.processing_fen;
    fill.style.width=(max?100*s.settled_fen/max:0)+'%';
    track.append(fill);
    const checks=node('div',undefined,'op-line');
    checks.append(node('span','未核实事项'),link('cases','查看待处理'));
    $('ops-commission').replaceChildren(split,track,line('处理中',money(s.processing_fen)),line('退款后平台承担的佣金成本',money(s.absorbed_fen)),checks,
      node('p','到账以指定收款人接收成功为准。参考余额未扣其他成本。','op-hint'));
    // These sums belong to the original-payment cohort, not to the days
    // when a subsequent refund or split happened. The funds endpoint has
    // no batch-of-original-orders predicate; inspect each original order
    // and its existing exact-reference cross-day flow instead.
    const scope=window.HopeReports.scopeFilters(data);
    const ledgerLink=$('ops-commission').closest('.op-card').querySelector('h3 a');
    if(ledgerLink){ledgerLink.onclick=ev=>{ev.preventDefault();openReport('ledger',scope);};ledgerLink.title='按所选范围的事件成功日查看，与原支付日汇总口径不同';}
    const metrics=['known_customer_fen','refund_fen','expected_fen','reference_balance_fen','non_promo_count',null];
    $('ops-summary-figures').querySelectorAll('a').forEach((a,i)=>a.onclick=e=>{
      e.preventDefault();openReport('payments',i===5?{...scope,payment:'ANOMALY_REVIEW'}:scope,metrics[i]);
    });
    when('summary',data);
  }
  function renderShops(data) {
    const s=data.summary;
    // Codes and visitors can overlap across stalls. Only add additive
    // counts when this response includes the entire snapshot, not one page.
    const total=key=>s.rows===data.items.length?data.items.reduce((n,row)=>n+Number(row[key]||0),0):null;
    const scans=total('visits'), converts=total('converted_visits');
    stats('shops',[
      ['有效扫码',scans==null?'—':scans+' 次','按有效访问归集','shops'],
      ['扫码成交率',percent(scans?converts/scans:null),'按扫码发生日归集','shops'],
      ['推广成交额',money(s.gross_fen),'按报表周期归集','payments'],
      ['已到账',total('settled_fen')==null?'—':money(total('settled_fen')),'原支付日 · 待核实 '+money(s.verify_fen),'payments'],
    ]);
    const scope=window.HopeReports.scopeFilters(data);
    const headingLink=$('ops-report-shops').closest('.op-card').querySelector('h3 a');
    if(headingLink)headingLink.onclick=ev=>{ev.preventDefault();openReport('payments',promoScope(scope),'vendor_orders');};
    $('ops-shops-figures').querySelectorAll('a').forEach((a,i)=>{
      if(i<2){
        a.onclick=ev=>{
          ev.preventDefault();
          const report=$('ops-report-shops');
          report.tabIndex=-1;
          report.focus({preventScroll:true});
          report.scrollIntoView({block:'nearest'});
        };
        return;
      }
      a.onclick=ev=>{
        ev.preventDefault();
        openReport('payments',promoScope(scope),vendorMetric(i===3?'vendor_settled':'vendor_gross',i===3?total('settled_fen'):s.gross_fen,data));
      };
    });
    const detail=$('ops-shop-detail');
    const savedVendor=detail.querySelector('select')?.value;
    if(!data.items.length){
      detail.replaceChildren();detail.hidden=true;when('shops',data);return;
    }
    const select=node('select');select.setAttribute('aria-label','选择摊位详情');
    for(const r of data.items){const opt=node('option',r.vendor_name+' · '+r.vendor_id);opt.value=r.vendor_id;select.append(opt);}
    const current=node('div');
    detail.replaceChildren(select,current);
    const selected=()=>{
      const r=data.items.find(item=>String(item.vendor_id)===String(select.value));
      if(!r)return current.replaceChildren();
      current.replaceChildren(card(r.vendor_name+' · '+r.vendor_id,[
      line('位置',(r.locations||[]).join('、')||'—'),line('批次',(r.batches||[]).join('、')||'—'),
      line('成交笔数',r.paid_count+' 笔'),
      line('成交额',money(r.gross_fen)),
      line('已到账',money(r.settled_fen)),
      line('待核实',money(r.verify_fen)),
    ],link('payments','按摊位查单',{...promoScope(scope),vendor_id:r.vendor_id},'vendor_orders'),link('codes','历次用码',{...scope,vendor_id:r.vendor_id})));
    };
    if(data.items.some(r=>String(r.vendor_id)===savedVendor))select.value=savedVendor;
    select.onchange=selected;selected();
    detail.hidden=!detail.childElementCount;
    when('shops',data);
  }
  function snapshotStamp(data){return '北京时间 '+snapshotTime.format(new Date(data.as_of));}
  function retryNotice(message,retry){
    const p=node('p',message+' ','op-hint');p.setAttribute('role','status');
    if(retry){const b=node('button','重试');b.type='button';b.onclick=retry;p.append(b);}
    return p;
  }
  function populateBooths(data,notice='',failed=false) {
    const el=$('ops-summary-shops');el.replaceChildren();
    const more=el.closest('.op-card').querySelector('h3 a');
    if(more)more.onclick=data?ev=>{ev.preventDefault();openReport('shops',window.HopeReports.scopeFilters(data));}:null;
    if(data){
      el.append(table(['摊位与编号','扫码','去重','成交率','支付','成交额','已到账','待核实'],
        data.items.slice(0,10).map(r=>[r.vendor_name+' · '+r.vendor_id,r.visits,r.visitors,percent(r.conversion_rate),
          r.paid_count,money(r.gross_fen),money(r.settled_fen),money(r.verify_fen)])),
        node('p',(notice?'上次成功：':'更新：')+snapshotStamp(data),'op-hint'));
    }
    if(notice)el.append(retryNotice(notice,failed?retrySummary:null));
  }
  function remembered(view,range){
    return summarySnapshots[view].get(window.HopeReports.scopeKey(view,range))||null;
  }
  function remember(view,range,data){
    const cache=summarySnapshots[view],key=window.HopeReports.scopeKey(view,range,data);
    cache.delete(key);cache.set(key,data);
    while(cache.size>4)cache.delete(cache.keys().next().value);
  }
  function clearReport(key){
    const ids={summary:['summary-figures','commission'],shops:['shops-figures','shop-detail'],
      payments:['payment-detail'],ledger:['ledger-figures']}[key]||[];
    for(const id of ids)$('ops-'+id).replaceChildren();
    if(key==='shops')$('ops-shop-detail').hidden=true;
    if(key==='payments')$('ops-payment-detail').hidden=true;
    const linkRoot={summary:'ops-commission',shops:'ops-report-shops',payments:'ops-report-payments'}[key];
    if(linkRoot){const a=$(linkRoot).closest('.op-card').querySelector('h3 a[href],.op-heading-actions a[href]');if(a)a.onclick=null;}
    const time=$('ops-'+key+'-time');time.textContent='等待本次查询';time.title='';
    filterText(key,'本次查询尚无结果');
  }
  function previousSummary(range,notice=''){
    const data=remembered('orders',range),time=$('ops-summary-time');
    summaryStatus.hidden=!notice;summaryStatus.textContent=notice;
    if(data){
      renderSummary(data);
      if(notice)time.textContent='上次成功：'+snapshotStamp(data);
    }else clearReport('summary');
    return data;
  }
  function renderPaymentDetail(item){
    const box=$('ops-payment-detail');
    if(!item){box.replaceChildren();box.hidden=true;return;}
    const labels={DIRECT_SCAN:'推广扫码',ORGANIC:'自然访问',SHARE:'分享',RENEWAL:'续购',
      VERIFY:'待核实',PROCESSING:'处理中',SETTLED:'已到账',CANCELLED:'已取消',NONE:'不计佣'};
    const time=stamp=>stamp?snapshotTime.format(new Date(stamp)):'—';
    box.replaceChildren(card('原单归属',[
      line('原单号',item.order_no),
      line('来源与推广码',(labels[item.source]||item.source||'—')+' · '+(item.code||'—')),
      line(item.payment==='ANOMALY_REVIEW'&&item.paid_verified===false?'佣金报价快照（未核实，不计应付）':'应分佣金',money(item.expected_fen)),
    ]),card('支付与到账',[
      line('付款成功时间',time(item.paid_at)),
      line('分账状态与接收时间',(labels[item.payout]||item.payout||'—')+' · '+time(item.split_at)),
      line('成功退款',money(item.refund_fen)),
    ],link('ledger','同一原单全周期',{search:item.order_no,crossday:true})));
    box.hidden=false;
  }
  function renderPayments(data){
    renderPaymentDetail(data.items[0]);
    const ledgerLink=$('ops-report-payments').closest('.op-card').querySelector('a[href="#ops-ledger"]');
    if(ledgerLink){
      const scope=window.HopeReports.scopeFilters(data);
      ledgerLink.onclick=ev=>{ev.preventDefault();openReport('ledger',scope);};
      ledgerLink.title='按所选原单范围的事件成功日查看；不是当前指标子集资金流水';
    }
    when('payments',data);
  }
  function renderCaseDetail(item){
    const box=$('ops-case-detail');
    if(!item){box.replaceChildren();box.hidden=true;return;}
    const refs=item.out_trade_no?{search:item.out_trade_no}:undefined;
    const lookup=node('p',undefined,'op-hint');lookup.setAttribute('role','status');lookup.hidden=true;
    let originalLink;
    if(refs){
      originalLink=node('a','查原单 ›');originalLink.href='#ops-payments';
      originalLink.onclick=async event=>{
        event.preventDefault();
        if(originalLink.getAttribute('aria-disabled')==='true'||!originalLink.isConnected)return;
        originalLink.setAttribute('aria-disabled','true');lookup.hidden=false;lookup.textContent='正在按原单号核对归集日期…';
        const version=session,ref=refs.search,active=()=>version===session&&originalLink.isConnected&&window.HopeAdmin.isSignedIn();
        try{
          const q=new URLSearchParams({search:ref,crossday:'true',event:'PAYMENT'});
          const response=await reportRequest(endpoint+'funds?'+q);
          const data=await response.json();
          if(!active())return;
          if(!response.ok)throw Error(typeof data.detail==='string'?data.detail:'暂时无法核对原单付款日');
          const payments=data.items.filter(x=>x.order_no===ref&&x.event_type==='PAYMENT'&&x.moment);
          const dates=[...new Set(payments.map(x=>window.HopeReports.beijingDay(x.moment)).filter(Boolean))];
          let day=dates.length===1?dates[0]:null,basis=day?'已核实的原付款日':'';
          if(!day&&!dates.length){
            // The current backend generates HP + Beijing creation timestamp
            // + 12 hexadecimal characters. This is NOT proof of payment
            // and must never replace a verified channel date.
            const m=/^HP(\d{4})(\d{2})(\d{2})\d{6}[0-9A-F]{12}$/.exec(ref);
            if(m){const candidate=m.slice(1,4).join('-'),date=new Date(candidate+'T00:00:00+08:00');
              if(window.HopeReports.beijingDay(date)===candidate){day=candidate;basis='原单号记录的创建日（付款日尚未核实）';}}
          }
          openReport('payments',{search:ref,...(day?{start:day,end:day}:{})},
            {kind:'exact_order',ref,basis,needsDate:!day});
        }catch(err){if(active())lookup.textContent='原单归集日期查询失败：'+err.message+'。请再次点查原单重试。';}
        finally{if(active())originalLink.removeAttribute('aria-disabled');}
      };
    }
    let operation;
    if(item.target?.startsWith('/h5/')){
      const isCase=item.key?.startsWith('CASE:')&&item.target.startsWith('/h5/cases');
      operation=node('a',isCase?'查看本笔工单及处理进展 ›':'打开账单差异与预警（按账期核对） ›');
      operation.href=isCase?item.target+'&case_no='+encodeURIComponent(item.key.slice(5)):item.target;
    }
    box.replaceChildren(card('事项摘要',[
      line('原因',item.reason_label||item.reason),
      line('关联摊位',item.distributor_id?'摊主 '+item.distributor_id:'—'),
      line('首次发现',item.seen?snapshotTime.format(new Date(item.seen)):'—'),
    ],operation),card('内部核对',[
      line('原单号',item.out_trade_no||'—'),
      line('当前状态',window.HopeAdmin.label(item.status)),
      node('p','本地待处理信号不是资金到账凭证；以核对原单结果为准。','op-hint'),lookup,
    ],originalLink));
    box.hidden=false;
  }
  function renderLedger(data) {
    const s=data.summary;
    stats('ledger',[
      ['支付成功','+ '+money(s.payment_fen),'渠道事件金额','payments'],
      ['个人接收成功','− '+money(s.split_fen),'指定接收人成功','ledger'],
      ['退款成功','− '+money(s.refund_fen),'仅收录退款成功事件','ledger'],
      ['事件净额',money(s.payment_fen-s.split_fen-s.refund_fen),'与订单日参考余额口径不同','cases'],
    ]);
    // An event-day money card must remain on the same event-day scope.
    // Reference balance is a separate original-payment view, not this net.
    const scope=window.HopeReports.scopeFilters(data);
    $('ops-ledger-figures').querySelectorAll('a').forEach((a,i)=>{
      a.href='#ops-ledger';
      const excluded=i<3&&scope.event&&scope.event!==['PAYMENT','SPLIT','REFUND'][i];
      if(excluded){a.setAttribute('aria-disabled','true');a.title='当前事件筛选不包含此类流水';}
      a.onclick=ev=>{
        ev.preventDefault();const query={...scope};
        if(i<3){
          const event=['PAYMENT','SPLIT','REFUND'][i];
          if(query.event&&query.event!==event)return;
          query.event=event;
        }
        openReport('ledger',query);
      };
    });
    when('ledger',data);
  }
  function renderUsage(data) {
    when('usage',data);
    const usage=data.usage;
    if(!usage) {
      $('ops-usage-detail').replaceChildren(node('p','当前样本未达到披露门槛。','op-hint'));
      $('ops-open-rate').replaceChildren(node('p','当前不披露。','op-hint'));
      return;
    }
    const names=[['购买人自填','buyer_sealed'],['受邀人自填','invited_sealed'],['历史代写','gifted_sealed'],
      ['可邀请','available'],['制卡待领','pending_claim'],['已领取','claimed'],['空置到期','expired_unused'],
      ['逾期未领','expired_unclaimed'],['领取后仍可写','claimed_editing'],['已领未封到期','claimed_expired'],
      ['买家未封到期','buyer_expired'],['生效祝愿对数','active_pairs'],['超时未完成','expired_incomplete']];
    // Bars do not reconstruct a suppressed cell via the width of a
    // complementary category. Widths use only disclosed quantities.
    const max=Math.max(0,...names.map(([,k])=>usage[k]||0));
    $('ops-usage-detail').replaceChildren(
      node('p','只统计全站的份数，不展示个人进度或正文。','op-hint'),
      ...names.map(([label,k])=>meter(label,usage[k],max,' 份')));
    const opened=node('div',undefined,'op-split'), due=node('div');
    due.append('已到期 ',node('span',usage.due==null?'不披露':usage.due+' 份'));
    opened.append(node('strong',usage.open_rate==null?'不披露':percent(usage.open_rate)),due);
    $('ops-open-rate').replaceChildren(opened,
      usage.opened==null?line('已打开','不披露'):meter('已打开',usage.opened,usage.due,' 份','safe'),
      node('p','新版按每人每单首次读到愿望或来信计一次，历史单保留原口径。','op-hint'));
  }
  function scopedReport(view, params='') {
    const suffix=String(params);
    const key=view+(suffix?'?'+suffix:'');
    if(scalars.has(key))return scalars.get(key);
    const request=view==='usage'?window.HopeAdmin.request:reportRequest;
    const promise=request(endpoint+key).then(async response=>{
      const data=await response.json();
      if(!response.ok)throw new Error(typeof data.detail==='string'?data.detail:'报表暂未生成');
      return data;
    });
    scalars.set(key,promise);
    promise.catch(()=>{if(scalars.get(key)===promise)scalars.delete(key);});
    return promise;
  }
  function load(key, collapseSummary=false) {
    if(!window.HopeAdmin.isSignedIn())return;
    const version=session;
    if(reportTypes[key]) {
      const selectedDrill=drill?.key===key?drill:null;
      const filters=selectedDrill?.filters;
      if(filters)drill=null;
      if(loaded.has(key)&&!filters)return;
      loaded.add(key);
      window.HopeReports.mount($('ops-report-'+key),false,reportRequest,{
        view:reportTypes[key],filters,drill:openReport,orderMetric:selectedDrill?.orderMetric,
        onClear:()=>clearReport(key),
        toolbar:$('ops-toolbar-'+key),
        exportMount:key==='codes'?$('codes-report-export'):$('ops-'+key+'-export'),
        inspect:key==='payments'?renderPaymentDetail:undefined,
        onResult: data => ({shops:renderShops,ledger:renderLedger,payments:renderPayments}[key]||((d)=>when(key,d)))(data),
      });
      return;
    }
    if(loaded.has(key) || !['summary','usage'].includes(key))return;
    loaded.add(key);
    const range=key==='summary'?new URLSearchParams([...new FormData($('ops-summary-query'))].filter(([,value])=>value)):new URLSearchParams();
    const begin=range.get('begin_clock'),end=range.get('finish_clock');
    if(begin||end){
      if(!range.has('start')||!range.has('end')){
        ++summaryGeneration;clearReport('summary');populateBooths(null);
        summaryStatus.textContent='按时刻筛选时，请先选择开始与结束日。';summaryStatus.hidden=false;
        loaded.delete(key);return;
      }
      const next=new Date(Date.parse(range.get('end')+'T00:00:00Z')+86400000).toISOString().slice(0,10);
      range.set('from_time',range.get('start')+'T'+(begin||'00:00')+':00+08:00');
      range.set('to_time',(end?range.get('end')+'T'+end:next+'T00:00')+':00+08:00');
      range.delete('start');range.delete('end');
    }
    range.delete('begin_clock');range.delete('finish_clock');
    const selection=key==='summary'?++summaryGeneration:0;
    const active=()=>version===session && (key!=='summary'||selection===summaryGeneration) && window.HopeAdmin.isSignedIn();
    if(key==='summary'){
      previousSummary(range,'经营汇总更新中…');
      populateBooths(remembered('vendors',range),'摊位数据更新中…');
    }
    const reply=key==='summary'?scopedReport('orders',range):scopedReport('usage');
    reply.then(data=>{
      if(!active())return;
      if(key==='summary'){
        remember('orders',range,data);summaryStatus.replaceChildren();summaryStatus.hidden=true;renderSummary(data);
      }else {lastUsage=data;renderUsage(data);}
      if(collapseSummary) window.HopeReports.closeFilter($('ops-summary-query'));
    }).catch(err=>{
      if(!active())return;
      loaded.delete(key);
      if(key==='summary'){
        previousSummary(range,'经营汇总查询失败：'+err.message);
        const retry=node('button','重试');retry.type='button';retry.onclick=retrySummary;summaryStatus.append(' ',retry);
      }else $('ops-'+key+'-time').textContent='使用情况更新失败。'+(lastUsage?'保留上次成功：'+snapshotStamp(lastUsage)+'。':'')+
        err.message+'。请点顶部「刷新」重试。';
    });
    if(key==='summary') scopedReport('vendors',range).then(data=>{
      if(active()){remember('vendors',range,data);populateBooths(data);}
    }).catch(err=>{
      if(active())populateBooths(remembered('vendors',range),'摊位数据查询失败：'+err.message,true);
    });
  }
  function navigate() {
    const hash=location.hash.slice(1), selected=panels.some(p=>p.dataset.panel===hash) ? hash : 'ops-summary';
    panels.forEach(panel=>{panel.hidden=panel.dataset.panel!==selected;});
    nav.forEach(a=>{if(a.hash==='#'+selected)a.setAttribute('aria-current','page');else a.removeAttribute('aria-current');});
    load(selected.slice(4));
  }
  function reset() {
    ++session;
    for(const key of Object.keys(reportTypes)){window.HopeReports.dispose($('ops-report-'+key));$('ops-toolbar-'+key).replaceChildren();}
    for(const id of ['codes-report-export','ops-payments-export','ops-ledger-export']) $(id).replaceChildren();
    loaded.clear();scalars.clear();summarySnapshots.orders.clear();summarySnapshots.vendors.clear();
    summaryStatus.replaceChildren();summaryStatus.hidden=true;drill=null;codeMetrics=null;codeScope={};lastUsage=null;
    for(const id of ['ops-summary-query','work-filter','codes-create']) $(id).reset();
    document.querySelectorAll('#operations .op-filter-fold[open]').forEach(fold=>{fold.open=false;});
    for(const id of ['summary-figures','code-meter','commission','summary-shops','codes-figures','shops-figures',
      'ledger-figures','payment-detail','shop-detail','case-detail','usage-detail','open-rate']) $('ops-'+id).replaceChildren();
    $('ops-payment-detail').hidden=$('ops-shop-detail').hidden=$('ops-case-detail').hidden=true;
    $('ops-case-heading').textContent='全站未结项';
    for(const panel of panels){
      const time=$(panel.dataset.panel+'-time');
      time.textContent='北京时间';time.title='';filterText(panel.dataset.panel.slice(4),'全站');
    }
  }
  const findOrders=$('ops-find-orders'), paymentFilters=$('ops-filter-payments');
  findOrders.onclick=()=>{
    paymentFilters.open=true;
    findOrders.setAttribute('aria-expanded','true');
    paymentFilters.querySelector('input[name=search]')?.focus();
  };
  paymentFilters.addEventListener('toggle',()=>findOrders.setAttribute('aria-expanded',String(paymentFilters.open)));
  document.addEventListener('hope:admin-session',e=>{
    if(e.detail.signedIn)navigate();
    else reset();
  });
  document.addEventListener('hope:work-selection',e=>renderCaseDetail(e.detail));
  document.addEventListener('hope:work-scope',e=>{
    const f=e.detail.filters;
    const dates=f.start && f.end ? dotted(f.start)+' — '+dotted(f.end).slice(5) :
      f.start ? dotted(f.start)+' 起' : f.end ? dotted(f.end)+' 止（含）' : '全站';
    const scope=[f.vendor_id?'摊主 '+f.vendor_id:'',e.detail.reasonLabel].filter(Boolean).join(' · ');
    filterText('cases',dates,scope);
  });
  document.addEventListener('hope:metrics',e=>renderGlobalCodes(e.detail.funnel.promo_codes));
  document.addEventListener('hope:code-inventory-cleared',()=>{
    codeMetrics=null;codeScope={};$('ops-codes-figures').replaceChildren();
  });
  document.addEventListener('hope:code-inventory-metrics',e=>{
    codeMetrics=e.detail.totals;codeScope=e.detail.scope;renderCodes();
  });
  $('admin-refresh').addEventListener('click',()=>{
    if(!window.HopeAdmin.isSignedIn())return;
    ++session;scalars.clear();
    // Period report forms keep their entered filters and query them again.
    for(const key of loaded) {
      if(reportTypes[key])$('ops-toolbar-'+key).querySelector('form')?.requestSubmit();
      else loaded.delete(key);
    }
    navigate();
  });
  document.querySelectorAll('[data-summary-range]').forEach(button=>button.onclick=()=>{
    const today=new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Shanghai',year:'numeric',month:'2-digit',day:'2-digit'}).format(new Date());
    const dayAgo=n=>new Date(Date.parse(today+'T00:00:00Z')-Number(n)*86400000).toISOString().slice(0,10);
    const form=$('ops-summary-query'),days=Number(button.dataset.summaryRange);
    form.elements.start.value=dayAgo(days);form.elements.end.value=days===1?dayAgo(1):today;
    form.elements.begin_clock.value=form.elements.finish_clock.value='';form.requestSubmit();
  });
  window.HopeText.bind($('ops-summary-query').elements.batch,60,{trimmed:false});
  $('ops-summary-query').onsubmit=e=>{
    e.preventDefault();
    if(!window.HopeText.check(e.currentTarget.elements.batch))return;
    // Refresh both data sources and all parameterized summary snapshots,
    // without invalidating the unrelated usage panel or its controls.
    for(const key of scalars.keys())if(/^(orders|vendors)(?:\?|$)/.test(key))scalars.delete(key);
    loaded.delete('summary');
    load('summary',true);
  };
  const positions=new Map();
  let previousPanel=location.hash||'#ops-summary';
  window.addEventListener('hashchange',()=>{
    positions.set(previousPanel,window.scrollY);
    previousPanel=location.hash||'#ops-summary';
    navigate();requestAnimationFrame(()=>window.scrollTo(0,positions.get(previousPanel)||0));
  });
  navigate();
})();

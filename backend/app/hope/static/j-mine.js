'use strict';
// Presentation components: only callers supply authenticated facts and mutations.
window.HopeJMine = (() => {
  const node=(tag,cls,...children)=>{const e=document.createElement(tag);if(cls)e.className=cls;e.append(...children.flat().filter(x=>x!=null&&x!==false));return e;};
  const div=(c,...x)=>node('div',c,...x);
  const icon=n=>{const i=node('i');i.dataset.icon=n;i.setAttribute('aria-hidden','true');return i;};
  const button=(t,f,c='',i)=>{const b=window.HopeControls.button(t,f,c);if(i)b.append(icon(i));return b;};
  const link=(t,u,c='',i)=>{const e=node('a',c,t,i&&icon(i));e.href=u;return e;};
  // These pages and their native links must work even when the reader fails to load.
  function legalLinks(edition){
    const labels={'purchase-v7':'用户协议','purchase-v6':'原单规则','purchase-v5':'原单规则','purchase-v4':'原单规则','purchase-v3':'原单规则','vendor-v3':'摊主推广协议'};
    const row=div('legal-row');
    function add(title,url){
      const item=link(title,url);item.dataset.legal='';row.append(item);
    }
    if(Object.prototype.hasOwnProperty.call(labels,edition))add(labels[edition],'/h5/legal/'+edition);
    add('隐私政策','/h5/privacy');add('主体信息','/h5/legal/operator');
    return row;
  }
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
    window.HopeControls.masthead(j);
    j.dataset.jPage=String(n);return j;
  }
  function orders(items,detail,back,pager={},shop) {
    if(!items.length&&!pager.previous)return screen(25,'订单',null,[
      gift(),slip(node('h3','','还没有订单'),sub('这里只显示你付款的订单。'))
    ],[button('去许愿',shop,'primary')],'free purchases',back);
    const pages=pager.previous||pager.next?node('nav','j-pages',
      pager.previous&&button('上一页',pager.previous,'btn small'),pager.next&&button('更早订单',pager.next,'btn small')):null;
    if(pages)pages.setAttribute('aria-label','订单记录分页');
    return screen(25,pager.previous?'更早订单':'订单',null,[
      ...items.map(o=>{
        const ref=String(o.out_trade_no);
        const timestamp=o.paid_at||o.created_at;
        const time=node('time','j-order-date',dateTime(timestamp).slice(0,10));
        if(timestamp)time.dateTime=timestamp;
        const amount=money(o.amount_fen).replace(/\.00$/,'');
        return slip(
          div('receipt-heading',node('strong','',amount),node('span','j-payment-status',status(o.pay_status))),
          div('receipt-number',node('span','','订单号'),node('b','j-order-number',ref)),
          div('receipt-bottom',time,button('查看详情',()=>detail(o),'j-purchase-detail','right')));
      }),pages],pager.canShop?[button('去许愿',shop,'primary')]:[],'free purchases',back);
  }
  function merchantRefund(r) {
    return block('商家退款 · '+r.status,money(r.amount_fen)+' · '+dateTime(r.time)+(r.message?' · '+r.message:''));
  }
  function order(o,{back,manage,check,appeal,progress,requestFulfillment}) {
    const ref=String(o.out_trade_no);
    const refundPending=(o.merchant_refunds||[]).some(r=>r.status!=='已退款');
    const actions=[manage&&primary('赠送给好友',manage),check&&primary('查原单',check),
      requestFulfillment&&primary('申请补发原单',requestFulfillment),
      appeal&&link(refundPending?'咨询退款':'申请售后',refundPending?appeal+'&consult=1':appeal,'secondary j-open-complaint','right'),
      progress&&link('售后进度',progress,'secondary j-open-progress','right')];
    return screen(26,'订单详情',node('span','',status(o.pay_status)),[
      label(o.pay_status==='PAID'?'支付成功':status(o.pay_status)),total(o.paid_at&&o.payer_total_fen!=null?'实付':'订单金额',money(o.paid_at?o.payer_total_fen??o.amount_fen:o.amount_fen)),seam(),
      div('fieldline receipt-number',node('span','','订单号'),node('b','j-order-number',ref)),
      o.gift_only?line('送给朋友',o.seat_count+' 份'):line('人数',o.seat_count+' 人 · 含本人'),line('支付时间',dateTime(o.paid_at)),
      o.write_deadline_at&&line(o.gift_only?'领取截止':o.claim_write_days?'填写与领取截止':'填写截止',dateTime(o.write_deadline_at)),
      o.paid_at&&o.unlock_date&&line('开封日',date(o.unlock_date)),
      ...(o.merchant_refunds||[]).map(merchantRefund),
      o.consultation_reply&&block('退款咨询 · 项目方回复',o.consultation_reply),
      ...(o.appeals||[]).map(x=>block('申诉 '+x.appeal_no,(({SUBMITTED:'待受理',UNDER_REVIEW:'正在核实',APPROVED_REFUND:'已核准退款',REJECTED:'已驳回',COMPLETED:'已处理',RESOLVED_NO_REFUND:'已结案（未退款）',MANUAL_CHANNEL_REQUIRED:'需要人工处理'})[x.status]||'待核对')+(x.customer_refund_fen!=null?' · 实退 '+money(x.customer_refund_fen):'')+(x.resolution_note?' · '+x.resolution_note:'')+(x.latest_reply?' · 项目方回复 '+x.latest_reply:'')))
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
      ...tiles,vendorUpdated(d),legalLinks('vendor-v3')],[primary('查看推广订单',showOrders)],'free vendor workspace',back);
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
      div('j-pages',prev&&aside('上一页',prev),next&&aside('下一页',next))],[],'free vendor vlist',back);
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
      [link('反馈或查看工单','/h5/cases?role=vendor&ref='+encodeURIComponent(o.case_ref),'primary','arrow')],'vendor records',back);
  }
  return {node,icon,button,link,legalLinks,primary,secondary,screen,label,sub,line,block,hint,seam,total,dateTime,
    orders,order,merchantRefund,idDisclosure,vendorDashboard,vendorOrders,vendorProblem};
})();

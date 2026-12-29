'use strict';
const assert=require('node:assert/strict'),{chromium}=require('playwright');
const base=process.env.HOPE_BROWSER_ORIGIN,mode=process.env.HOPE_DRILL_MODE;
assert.match(base,/^http:\/\/127\.0\.0\.1:\d+$/);
(async()=>{const b=await chromium.launch({headless:true,executablePath:process.env.HOPE_CHROMIUM_EXECUTABLE,args:['--mute-audio']});
try{
 const p=await b.newPage({locale:'zh-CN',timezoneId:'Asia/Shanghai',viewport:{width:1440,height:920}});
 p.setDefaultTimeout(9000);await p.clock.install({time:new Date(process.env.HOPE_BROWSER_NOW)});
 const errors=[],posts=[];let outage={};
 p.on('pageerror',e=>errors.push(e.message));p.on('request',r=>{if(r.method()==='POST'&&!r.url().endsWith('/login'))posts.push(r.url());});
 await p.route('**/*',r=>{const u=new URL(r.request().url());if(u.origin!==base)return r.abort();
  const key=u.pathname.split('/').at(-1);if(outage[key])return r.fulfill({status:outage[key],contentType:'application/json',body:'{"detail":"合成临时失败"}'});return r.continue();
 });
 await p.goto(base+'/previous-admin');await p.locator('#admin-password').fill(process.env.OPS_LOGIN);await p.locator('#admin-login button').click();await p.locator('#admin-workspace').waitFor();
 const panel=k=>p.locator('[data-panel=ops-'+k+']'),btn=(host,name)=>host.getByRole('button',{name,exact:true});
 const go=async key=>{await p.locator('#operations aside nav a[href="#ops-'+key+'"]').click();await panel(key).waitFor();};
 const resp=(name,pred=()=>true)=>p.waitForResponse(r=>new URL(r.url()).pathname.endsWith('/'+name)&&pred(new URL(r.url()).searchParams));
 const tile=(key,label)=>p.locator('#ops-'+key+'-figures').locator('a').filter({has:p.getByText(label,{exact:true})});
 const status=()=>panel('payments').locator('.op-report-footer [role=status]');
 const rows=()=>panel('payments').locator('#ops-report-payments tbody tr');
 async function period(key,view){
  const fold=panel(key).locator('.op-filter-fold'),form=fold.locator('form');
  if(!await form.isVisible())await fold.locator('summary').first().click();
  await form.locator('[name=start]').fill('2026-12-24');await form.locator('[name=end]').fill('2026-12-25');
  const read=resp(view,q=>q.get('start')==='2026-12-24'&&q.get('end')==='2026-12-25');
  await btn(form,'查询').click();const data=await (await read).json();await form.waitFor({state:'hidden'});return data;
 }
 async function enterMetric(key,label){
  const response=resp('orders');await tile(key,label).click();const d=await (await response).json();await status().filter({hasText:'快照时间'}).waitFor();return d;
 }
 if(mode==='metrics'||mode==='multisource-page'){
  const original=await period('summary','orders');
  const d=await enterMetric('summary','非推广确认支付');
  assert.equal(d.summary.non_promo_count,mode==='metrics'?1:3);
  await status().filter({hasText:/非推广确认支付/}).waitFor();
  if(mode==='multisource-page'){
   assert.equal(await rows().count(),0);assert.match(await status().innerText(),/本页符合条件 0 笔（不是整个指标笔数）/);
   assert.equal(await btn(panel('payments'),'下一页').isEnabled(),true);
   const next=resp('orders',q=>q.has('cursor'));await btn(panel('payments'),'下一页').click();const page2=await(await next).json();
   await rows().first().waitFor();assert.equal(await rows().count(),3);assert.equal(page2.summary.non_promo_count,3);
   for(const source of ['自然访问','自然','分享','续购'])assert.match((await rows().allInnerTexts()).join(' '),new RegExp(source==='自然访问'?'自然':source));
  }else{
   assert.equal(await rows().count(),1);assert.match(await rows().first().innerText(),/自然/);
  }
  assert.equal(await btn(p.locator('#ops-payments-export'),'下载本筛选的 CSV').isDisabled(),true);
  assert.match(await status().innerText(),/不导出母集 CSV/);
  if(mode==='metrics'){
   for(const [label,n] of [['顾客实付',4],['成功退款',1],['应分佣金',3],['参考余额',4],['付款待核',0]]){
    await go('summary');const data=await enterMetric('summary',label);await status().waitFor();assert.equal(await rows().count(),n,label);
    assert.equal(data.from,original.from);assert.equal(data.to,original.to);
   }
   await go('shops');const shops=await period('shops','vendors');assert.equal(shops.summary.gross_fen,5500);
   const promo=await enterMetric('shops','推广成交额');assert.equal(promo.filters.source,'DIRECT_SCAN');assert.equal(promo.summary.gross_fen,5500);
   assert.equal(await rows().count(),3);assert.doesNotMatch((await rows().allInnerTexts()).join(' '),/自然/);
   assert.match(await status().innerText(),/原摊位核验汇总.*55\.00/);assert.match(await status().innerText(),/仅供对照/);
   await go('shops');const settled=await enterMetric('shops','已到账');assert.equal(settled.filters.source,'DIRECT_SCAN');
   assert.equal(await rows().count(),2);assert.match(await status().innerText(),/原摊位核验汇总.*6\.00/);
  }
 }else if(mode==='exact-order'){
  await go('cases');
  for(const reason of ['分账异常','原单关单待核']){
   const r=p.locator('#admin-work-items tbody tr').filter({hasText:reason}).first();await r.waitFor();
   const ref=await r.locator('td').first().innerText();await btn(r,'查看摘要').click();
   const events=resp('funds',q=>q.get('search')===ref&&q.get('event')==='PAYMENT'&&q.get('crossday')==='true');
   const original=resp('orders',q=>q.get('search')===ref);
   await p.locator('#ops-case-detail').getByRole('link',{name:/查原单/}).click();
   const f=await(await events).json(),data=await(await original).json();
   assert.equal(data.filters.start,'2026-12-25');assert.equal(data.filters.end,'2026-12-25');
   assert.equal(data.items.length,1);assert.equal(data.items[0].order_no,ref);
   await status().filter({hasText:/已匹配原单/}).waitFor();
   assert.equal(await rows().count(),1);
   if(reason==='分账异常'){assert.equal(f.items.length,1);assert.match(await status().innerText(),/已核实的原付款日/);}
   else{assert.equal(f.items.length,0);assert.match(await status().innerText(),/创建日（付款日尚未核实）/);}
   await go('cases');
  }
 }else if(mode==='auxiliary-scopes'){
  // Code inventory tiles are a separate all-time fact scope; failure of a
  // newly selected list must not leave printable/actionable previous rows.
  await go('codes');const codes=p.locator('#codes-list');await codes.locator('tbody tr').first().waitFor();
  const codePrior=await codes.innerText();
  outage={codes:503};let read=resp('codes');await p.locator('#codes-refresh').click();await read;
  await p.locator('#codes-status').filter({hasText:'暂保留上次结果'}).waitFor();assert.equal(await codes.innerText(),codePrior);assert.equal(await codes.evaluate(e=>e.inert),true);
  read=resp('codes',q=>q.get('state')==='EVER_DELIVERED');await tile('codes','已发出').click();await read;
  await p.locator('#codes-status').filter({hasText:'本次范围无结果'}).waitFor();assert.equal(await codes.locator('tbody tr').count(),0);
  assert.equal(await p.locator('#codes-print-actions a').count(),0);
  outage={};read=resp('codes',q=>q.get('state')==='EVER_DELIVERED');await p.locator('#codes-refresh').click();assert((await read).ok());await codes.locator('tbody tr').first().waitFor();
  // The order-day and event-day maintenance reads have independent
  // range keys and their own failures; retain only exact previous scope.
  await go('ledger');await p.locator('summary').filter({hasText:'订单日对账与累计指标'}).click();
  await p.locator('#ledger-day').fill('2026-12-24');read=resp('reconciliation',q=>q.get('day')==='2026-12-24');
  await p.locator('#ledger-day').dispatchEvent('change');await read;await p.locator('#admin-ledger').filter({hasText:'gross_paid_fen'}).waitFor();
  outage={reconciliation:503};const prior=await p.locator('#admin-ledger').innerText();read=resp('reconciliation');await p.locator('#admin-refresh').click();await read;
  await p.locator('#daily-ledger-status').filter({hasText:'保留上次成功'}).waitFor();assert.equal(await p.locator('#admin-ledger').innerText(),prior);
  await p.locator('#ledger-day').fill('2026-12-25');read=resp('reconciliation',q=>q.get('day')==='2026-12-25');await p.locator('#ledger-day').dispatchEvent('change');await read;
  await p.locator('#daily-ledger-status').filter({hasText:'本次范围无结果'}).waitFor();assert.equal(await p.locator('#admin-ledger').innerText(),'');
  outage={};await p.locator('summary').filter({hasText:'单日流水核查'}).click();
  await p.locator('#cash-flow-day').fill('2026-12-24');read=resp('cash-flow');await btn(p.locator('#cash-flow-form'),'查询').click();await read;
  await p.locator('#cash-flow-items').filter({hasText:'净流量'}).waitFor();
  const priorFlow=await p.locator('#cash-flow-items').innerText();outage={'cash-flow':503};read=resp('cash-flow');await btn(p.locator('#cash-flow-form'),'查询').click();await read;
  await p.locator('#cash-query-status').filter({hasText:'保留上次成功'}).waitFor();assert.equal(await p.locator('#cash-flow-items').innerText(),priorFlow);
  await p.locator('#cash-flow-undated').check();read=resp('cash-flow',q=>q.get('undated')==='true');await btn(p.locator('#cash-flow-form'),'查询').click();await read;
  await p.locator('#cash-query-status').filter({hasText:'本次范围无结果'}).waitFor();assert.equal(await p.locator('#cash-flow-items').innerText(),'');
  outage={};
  await go('cases');const c=p.locator('#admin-work-items tbody tr').filter({hasText:'买家工单'});await c.first().waitFor();
  const detail=c.first().getByRole('link',{name:/查看详情/}),url=new URL(await detail.getAttribute('href'),base),caseNo=url.searchParams.get('case_no');assert(caseNo);
  const detailRead=resp(caseNo);await detail.click();const record=await(await detailRead).json();assert.equal(record.case_no,caseNo);
  await p.locator('#cases article').first().waitFor();assert.equal(await p.locator('#cases article').count(),1);assert.match(await p.locator('#cases article h2').innerText(),new RegExp(caseNo));
  await p.getByRole('link',{name:'查看全部工单'}).click();await p.locator('#cases article').first().waitFor();assert.equal(await p.locator('#cases article').count(),2);
  outage={cases:503};read=resp('cases');await p.locator('#refresh').click();await read;await p.locator('#notice').filter({hasText:'保留上次成功'}).waitFor();
  assert.equal(await p.locator('#cases article').count(),2);assert.equal(await p.locator('#cases').evaluate(e=>e.inert),true);
  read=resp('cases',q=>q.get('status')==='CLOSED');await p.locator('#filter').selectOption('CLOSED');await read;
  await p.locator('#notice').filter({hasText:'本次范围无结果'}).waitFor();assert.equal(await p.locator('#cases article').count(),0);
  outage={};await p.goto(base+'/h5/admin/bills');const alerts=p.locator('#local-alert-list');await alerts.locator('li').first().waitFor();
  const priorAlerts=await alerts.innerText();outage={alerts:503};read=resp('alerts');await p.locator('#load').click();await read;
  await p.locator('#watch-time').filter({hasText:'保留上次成功'}).waitFor();assert.equal(await alerts.innerText(),priorAlerts);assert.equal(await alerts.evaluate(e=>e.inert),true);
  read=resp('alerts',q=>q.get('include_cleared')==='true');await p.locator('#show-cleared').check();await read;
  await p.locator('#watch-time').filter({hasText:'本次预警范围查询失败'}).waitFor();assert.equal(await alerts.locator('li').count(),0);
 }else{
  await go('cases');const q=p.locator('#admin-work-items'),fold=panel('cases').locator('.op-filter-fold'),form=fold.locator('form');
  const priorRow=q.locator('tbody tr').first();await priorRow.waitFor();const prior=await q.innerText();
  const stamp=p.locator('#ops-cases-time');assert.match(await stamp.innerText(),/更新：.*北京时间/);
  if(!await form.isVisible())await fold.locator('summary').click();
  outage={'financial-review-queue':503};let done=resp('financial-review-queue');await btn(form,'筛选待处理').click();assert.equal((await done).status(),503);
  await p.locator('#work-query-status').filter({hasText:'保留上次成功'}).waitFor();assert.equal(await q.innerText(),prior);
  assert.equal(await q.evaluate(e=>e.inert),true);assert.match(await stamp.innerText(),/上次成功：.*北京时间/);
  await p.locator('#work-vendor').fill('999999');done=resp('financial-review-queue',x=>x.get('vendor_id')==='999999');await btn(form,'筛选待处理').click();assert.equal((await done).status(),503);
  await p.locator('#work-query-status').filter({hasText:'本次范围无结果'}).waitFor();
  assert.equal(await q.locator('tbody tr').count(),0);assert.equal(await p.locator('#ops-case-detail').isVisible(),false);
  assert.equal(await p.locator('#admin-refunds').locator('button').count(),0);
  assert.equal(await p.locator('#admin-appeals').locator('button').count(),0);
  outage={};done=resp('financial-review-queue',x=>x.get('vendor_id')==='999999');await btn(p.locator('#work-query-status'),'重试').click();assert((await done).ok());
  await q.getByText('当前范围无未结事项。').waitFor();assert.match(await stamp.innerText(),/更新：.*北京时间/);
  outage={'financial-review-queue':401};if(!await form.isVisible())await fold.locator('summary').click();
  done=resp('financial-review-queue');await btn(form,'筛选待处理').click();await done;await p.locator('#admin-login').waitFor();
  assert.equal(await q.locator('tbody tr').count(),0);assert.equal(await p.locator('#ops-case-detail').isVisible(),false);
 }
 assert.deepEqual(errors,[]);assert.deepEqual(posts,[]);
}finally{await b.close()}})().catch(e=>{console.error(e);process.exitCode=1});

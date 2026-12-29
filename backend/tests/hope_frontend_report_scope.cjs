'use strict';
const {chromium}=require('playwright'),assert=require('node:assert/strict');
const origin=process.env.HOPE_BROWSER_ORIGIN,mode=process.env.HOPE_REPORT_SCOPE_MODE;
assert.match(origin,/^http:\/\/127\.0\.0\.1:\d+$/);
(async()=>{const browser=await chromium.launch({headless:true,executablePath:process.env.HOPE_CHROMIUM_EXECUTABLE,args:['--mute-audio']});
try{
 const p=await browser.newPage({locale:'zh-CN',timezoneId:'Asia/Shanghai',viewport:{width:1440,height:980}});p.setDefaultTimeout(9500);
 const errors=[];p.on('pageerror',e=>errors.push(e.message));let outages={};
 await p.route('**/*',r=>{const u=new URL(r.request().url());if(u.origin!==origin)return r.abort();
   const k=u.pathname.match(/^\/api\/hope\/admin\/reports\/(orders|vendors|funds|usage)$/)?.[1];
   if(k&&outages[k])return r.fulfill({status:outages[k],contentType:'application/json',body:'{"detail":"合成短暂读取失败"}'});
   return r.continue();
 });
 await p.goto(origin+'/previous-admin');await p.locator('#admin-password').fill(process.env.OPS_TEST_LOGIN);await p.locator('#admin-login button').click();await p.locator('#admin-workspace').waitFor();
 const panel=k=>p.locator('[data-panel=ops-'+k+']'),btn=(host,name)=>host.getByRole('button',{name,exact:true});
 const response=(view,predicate=()=>true)=>p.waitForResponse(r=>new URL(r.url()).pathname==='/api/hope/admin/reports/'+view&&predicate(new URL(r.url()).searchParams));
 const show=async key=>{await p.locator('#operations aside nav a[href="#ops-'+key+'"]').click();await panel(key).waitFor();};
 async function query(key,{start='2026-12-24',end=start,batch='',from='',to='',seats='',source=''}={}){
  const area=panel(key),fold=area.locator('.op-filter-fold'),form=fold.locator('form');
  if(!await form.isVisible())await fold.locator('summary').first().click();
  if(key!=='summary'&&(batch||from||to||seats||source)&&!await form.locator('[name=batch]').isVisible())await form.locator('details summary').click();
  await form.locator('[name=start]').fill(from?'':start);await form.locator('[name=end]').fill(to?'':end);
  if(key==='summary'||batch)await form.locator('[name=batch]').fill(batch);
  if(from){await form.locator('[name=from_time]').fill(from);await form.locator('[name=to_time]').fill(to);}
  if(seats)await form.locator('[name=seats]').fill(seats);
  if(source)await form.locator('[name=source]').selectOption(source);
  const view={summary:'orders',shops:'vendors',payments:'orders',ledger:'funds'}[key];
  const read=response(view,u=>from?u.get('from_time')===from:u.get('start')===start&&u.get('end')===end);
  await btn(form,'查询').click();return read;
 }
 const shops=p.locator('#ops-summary-shops'),summaryFigures=p.locator('#ops-summary-figures'),shopReport=p.locator('#ops-report-shops');
 const refundLink=()=>summaryFigures.getByRole('link').filter({hasText:'成功退款'});
 const figure=(target,caption)=>target.getByRole('link').filter({hasText:caption});
 async function bootSummary(){
   const booth=response('vendors',u=>u.get('start')==='2026-12-24'&&u.get('end')==='2026-12-25');
   const o=await query('summary',{start:'2026-12-24',end:'2026-12-25'});
   assert.equal((await o.json()).summary.reference_balance_fen,4600);assert((await booth).ok());
   await shops.getByText(/模拟花摊/).waitFor();await summaryFigures.getByText('¥46.00',{exact:true}).waitFor();
 }
 if(mode==='drill'){
  await bootSummary();await show('shops');
  await p.locator('#ops-shop-detail select').waitFor();
  let response0=await query('shops',{batch:'模拟五张码'}),source=await response0.json();
  const flower=source.items.find(i=>i.vendor_name.includes('花摊'));assert.equal(flower.paid_count,2);assert.equal(flower.gross_fen,4000);
  const select=p.locator('#ops-shop-detail select');await select.selectOption(String(flower.vendor_id));
  const drill=p.locator('#ops-shop-detail').getByRole('link',{name:/按摊位查单/});
  await drill.waitFor();const read=response('orders',u=>u.get('vendor_id')===String(flower.vendor_id));await drill.click();const result=await (await read).json();
  assert.deepEqual([result.from,result.to,result.filters.batch,result.filters.vendor_id,result.summary.paid_count,result.summary.gross_fen],
    [source.from,source.to,source.filters.batch,flower.vendor_id,2,4000]);
  await p.goBack();await shopReport.locator('tbody tr').filter({hasText:'模拟花摊'}).waitFor();
  // More precise (Beijing local) time window contains both flower payments.
  response0=await query('shops',{batch:'模拟五张码',from:'2026-12-24T20:58',to:'2026-12-25T00:00',seats:'6',source:'DIRECT_SCAN'});source=await response0.json();
  assert.equal(source.summary.gross_fen,3000);
  const row=shopReport.locator('tbody tr').filter({hasText:'模拟花摊'});
  const second=response('orders',u=>u.get('vendor_id')===String(flower.vendor_id));await btn(row,'该摊位逐单对账').click();const rr=await (await second).json();
  assert.deepEqual([rr.from,rr.to,rr.filters.batch,rr.filters.vendor_id,rr.filters.seats,rr.filters.source,rr.summary.paid_count,rr.summary.gross_fen],
    [source.from,source.to,source.filters.batch,flower.vendor_id,6,'DIRECT_SCAN',1,3000]);
  // The period's vendor money belongs to paid-day orders, not to the
  // later split event. The 30-yuan order's commission arrives next day.
  await show('shops');await figure(p.locator('#ops-shops-figures'),'已到账').getByText('¥3.00',{exact:true}).waitFor();
  const third=response('orders');await figure(p.locator('#ops-shops-figures'),'已到账').click();const aggregate=await (await third).json();
  assert.equal(aggregate.summary.settled_fen,300);assert.deepEqual([aggregate.from,aggregate.to,aggregate.filters.seats,aggregate.filters.source],[source.from,source.to,6,'DIRECT_SCAN']);
 }else if(mode==='refund'){
  await bootSummary();const day1=await (await query('summary')).json();assert.equal(day1.summary.refund_fen,1000);
  await refundLink().getByText('¥10.00',{exact:true}).waitFor();
  const landed=p.waitForResponse(r=>/\/api\/hope\/admin\/reports\/(orders|funds)$/.test(new URL(r.url()).pathname));
  await refundLink().click();const target=await landed,cohort=await target.json();
  assert(target.url().includes('/reports/orders?'),'refund card must show original payment cohort, not event-day ledger');
  assert.deepEqual([cohort.from,cohort.to,cohort.summary.refund_fen,cohort.summary.gross_fen],[day1.from,day1.to,1000,5000]);
  const region=panel('payments');await region.locator('.op-report-footer [role=status]').filter({hasText:/原支付日.*退款|成功退款.*原支付日/}).waitFor();
  const order=cohort.items.find(item=>item.refund_fen===1000);assert(order);const row=region.locator('tbody tr').filter({hasText:order.order_no});
  const ledger=response('funds');await btn(row,'跨日流水').click();const events=await (await ledger).json();
  assert.equal(events.range_mode,'ORDER_LIFETIME');assert.equal(events.filters.search,order.order_no);
  const r=events.items.find(x=>x.event_type==='REFUND');assert(r);assert.equal(r.order_no,order.order_no);assert.equal(new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Shanghai',year:'numeric',month:'2-digit',day:'2-digit'}).format(new Date(r.moment)),'2026-12-25');assert.equal(r.amount_fen,1000);
  await p.locator('#ops-ledger-figures').getByText('退款成功',{exact:true}).waitFor();
  const eventRead=response('funds',q=>q.get('event')==='REFUND');await figure(p.locator('#ops-ledger-figures'),'退款成功').click();const refunds=await (await eventRead).json();
  assert.equal(refunds.summary.refund_fen,1000);assert.equal(refunds.filters.search,order.order_no);assert.equal(refunds.range_mode,'ORDER_LIFETIME');
  assert.deepEqual(refunds.items.map(x=>x.event_type),['REFUND']);
  await show('summary');await figure(summaryFigures,'参考余额').getByText('¥34.00',{exact:true}).waitFor();
  const ref=p.waitForResponse(r=>/\/api\/hope\/admin\/reports\/(orders|funds)$/.test(new URL(r.url()).pathname));
  await figure(summaryFigures,'参考余额').click();const refResp=await ref;assert(refResp.url().includes('/reports/orders?'));assert.equal((await refResp.json()).summary.reference_balance_fen,3400);
 }else if(mode==='summary-failure'){
  await bootSummary();const prior=await shops.locator('tbody').innerText();
  outages={vendors:503};await query('summary',{start:'2026-12-24',end:'2026-12-25'});
  await shops.getByText(/合成短暂读取失败/).first().waitFor();
  assert.equal(await shops.locator('tbody').innerText(),prior);
  assert.match(await shops.innerText(),/上次成功.*北京时间|北京时间.*上次成功/);
  await query('summary',{start:'2026-12-25'});await shops.getByText(/合成短暂读取失败/).first().waitFor();
  assert.equal(await shops.locator('tbody tr').count(),0);assert.equal(await shops.getByText(/模拟花摊/).count(),0);
  outages={};const recover=response('vendors',q=>q.get('start')==='2026-12-25');await btn(shops,'重试').click();assert((await recover).ok());await shops.getByText(/模拟花摊/).waitFor();
  await summaryFigures.getByText('¥12.00',{exact:true}).waitFor();
  // An incomplete time filter may fail local validation; don't leave the
  // previous numbers visible as if the invalid new range had succeeded.
  const fold=panel('summary').locator('.op-filter-fold'),form=fold.locator('form');
  if(!await form.isVisible())await fold.locator('summary').first().click();
  await form.locator('[name=start]').fill('');await form.locator('[name=begin_clock]').fill('19:00');
  await btn(form,'查询').click();await panel('summary').getByText('按时刻筛选时，请先选择开始与结束日。',{exact:true}).waitFor();
  assert.equal(await summaryFigures.locator('a').count(),0);assert.equal(await shops.locator('tbody tr').count(),0);
  await form.locator('[name=begin_clock]').fill('');
  outages={orders:503};await query('summary',{start:'2026-12-25'});
  await panel('summary').getByText(/合成短暂读取失败/).first().waitFor();assert.equal(await summaryFigures.getByText('¥12.00',{exact:true}).count(),1);
  assert.match(await p.locator('#ops-summary-time').innerText(),/上次成功/);
  outages={orders:503,vendors:503};await query('summary',{start:'2026-12-24'});
  await shops.getByText(/合成短暂读取失败/).first().waitFor();assert.equal(await summaryFigures.locator('a').count(),0);assert.equal(await shops.locator('tbody tr').count(),0);
  outages={orders:401};await query('summary',{start:'2026-12-24'});await p.locator('#admin-login').waitFor();
  assert.equal(await summaryFigures.locator('a').count(),0);assert.equal(await shops.locator('tbody tr').count(),0);
 }else if(mode==='report-failure'){
  await bootSummary();await show('shops');await p.locator('#ops-shop-detail select').waitFor();
  await query('shops');await shopReport.getByText('¥40.00',{exact:true}).first().waitFor();
  const prior=await shopReport.locator('tbody').innerText();
  outages={vendors:503};await query('shops');await shopReport.getByText(/查询失败.*保留上次快照/).first().waitFor();
  assert.equal(await shopReport.locator('tbody').innerText(),prior);
  await query('shops',{start:'2026-12-25'});
  await shopReport.getByText(/查询失败/).first().waitFor();
  assert.equal(await shopReport.locator('tbody tr').count(),0);assert.equal(await p.locator('#ops-shop-detail select').count(),0);
  assert.equal(await p.locator('#ops-shops-figures a').count(),0);
  // Usage has no date filters; its old value and timestamp remain explicitly
  // stale on failure, and the user's existing Refresh retries it.
  outages={};const usageResponse=response('usage');await show('usage');const usage=await (await usageResponse).json();
  await p.locator('#ops-usage-time').filter({hasText:/截至/}).waitFor();
  const priorUsage=await p.locator('#ops-usage-detail').innerText(),usedStamp=await p.locator('#ops-usage-time').innerText();
  assert(usage.as_of&&usedStamp.includes('北京时间'));
  outages={usage:503};const failing=response('usage');await p.locator('#admin-refresh').click();await failing;
  await p.locator('#ops-usage-time').filter({hasText:/更新失败.*上次成功.*北京时间/}).waitFor();
  assert.equal(await p.locator('#ops-usage-detail').innerText(),priorUsage);
 }
 assert.deepEqual(errors,[]);
}finally{await browser.close()}})().catch(e=>{console.error(e);process.exitCode=1});

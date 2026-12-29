'use strict';
const {chromium}=require('playwright'),assert=require('node:assert/strict');
const base=process.env.HOPE_BROWSER_ORIGIN,mode=process.env.MODE,a=process.env.A,b=process.env.B;
assert.match(base,/^http:\/\/127\.0\.0\.1:\d+$/);
(async()=>{const br=await chromium.launch({executablePath:process.env.HOPE_CHROMIUM_EXECUTABLE,headless:true,args:['--mute-audio']});
 try{
  const p=await br.newPage({viewport:{width:1440,height:980},locale:'zh-CN',timezoneId:'Asia/Shanghai'});p.setDefaultTimeout(9000);
  const errors=[];p.on('pageerror',e=>errors.push(e.message));
  await p.route('**/*',r=>new URL(r.request().url()).origin===base?r.continue():r.abort());
  await p.goto(base+'/previous-admin');await p.locator('#admin-password').fill(process.env.OPS_LOGIN);await p.locator('#admin-login button').click();await p.locator('#admin-workspace').waitFor();
  const resp=(path,pred=()=>true)=>p.waitForResponse(r=>{const u=new URL(r.url());return u.pathname===path&&pred(u.searchParams,r.request().method())});
  const rpt='/api/hope/admin/reports/orders',day='2026-12-24';
  const pane=p.locator('#ops-report-payments>div>div[role=status]').first();
  const table=p.locator('#ops-report-payments table'),status=p.locator('#ops-report-payments .op-report-footer [role=status]');
  const nav=async key=>{await p.locator('#operations aside nav a[href="#ops-'+key+'"]').click();await p.locator('[data-panel=ops-'+key+']').waitFor()};
  const row=no=>table.locator('tbody tr').filter({hasText:no});
  async function query(key,start=day,end=start,search=''){
   const fold=p.locator('[data-panel=ops-'+key+'] .op-filter-fold'),f=fold.locator('form');
   if(!await f.isVisible())await fold.locator('summary').first().click();
   await f.locator('[name=start]').fill(start);await f.locator('[name=end]').fill(end);
   if(key==='payments')await f.locator('[name=search]').fill(search);
   const read=resp(rpt,q=>q.get('start')===start&&q.get('end')===end&&(!search||q.get('search')===search));
   await f.getByRole('button',{name:'查询',exact:true}).click();const out=await(await read).json();
   await f.waitFor({state:'hidden'});return out;
  }
  async function disclose(no){const line=row(no);await line.waitFor();const d=line.locator('details');if(!await d.evaluate(x=>x.open))await d.locator('summary').click();return line}
  const actionPath=(no,suffix='channel-check')=>'/api/hope/admin/orders/'+no+'/'+suffix;
  const action=async(no,name,method,suffix='channel-check')=>{
    const line=await disclose(no),read=resp(actionPath(no,suffix),(_,m)=>m===method);
    await line.getByRole('button',{name,exact:true}).click();return read;
  };
  if(mode==='amounts'||mode==='day-ledger'){
   const cases=[
    [day,day,a,1,0,1,'待核实（1 笔，尚无已核实实付）'],
    [day,day,'',2,1500,1,'已核实 ¥15.00，另有 1 笔待核'],
    ['2026-12-25','2026-12-25','',1,0,1,'待核实（1 笔，尚无已核实实付）'],
    ['2026-12-26','2026-12-26','',1,1000,0,'¥10.00'],
    ['2026-12-27','2026-12-27','',1,0,0,'¥0.00'],
    ['2026-12-28','2026-12-28','',0,0,0,'无确认付款原单']];
   if(mode==='amounts'){
   const denied=await br.newContext();const no=await denied.request.get(base+'/api/hope/admin/reconciliation?day='+day);assert.equal(no.status(),401);await denied.close();
   const m=await query('summary');assert.equal(m.summary.unknown_customer_count,1);
   const tile=p.locator('#ops-summary-figures a').filter({hasText:'顾客实付'});await tile.getByText('部分待核',{exact:true}).waitFor();
   const entered=resp(rpt);await tile.click();assert.equal((await(await entered).json()).summary.known_customer_fen,1500);
   await status.filter({hasText:'已核实 ¥15.00，另有 1 笔待核'}).waitFor();
   for(const [start,end,search,count,known,unknown,words] of cases){
    const d=await query('payments',start,end,search);assert.equal(d.summary.paid_count,count);assert.equal(d.summary.known_customer_fen,known);assert.equal(d.summary.unknown_customer_count,unknown);
    await status.filter({hasText:words}).waitFor();
    const summary=p.locator('#ops-report-payments .op-more');if(!await summary.evaluate(x=>x.open))await summary.locator('summary').click();
    assert.match(await summary.innerText(),new RegExp(words.replace(/[.*+?^$${}()|[\]\\]/g,'\\$&')));
    if(unknown===count&&unknown)assert(!((await status.innerText()).includes('顾客实付 ¥0.00')));
    if(count===0)assert.equal(await table.locator('tbody tr').count(),0);
    if(search===a)assert.equal(d.items[0].customer_fen,null);
   }
   }
   if(mode==='day-ledger'){
   await nav('ledger');await p.locator('summary').filter({hasText:'订单日对账与累计指标'}).click();
   for(const [start,,search,count,known,unknown,words] of cases.filter(x=>!x[2])){
    const read=resp('/api/hope/admin/reconciliation',q=>q.get('day')===start);
    await p.locator('#ledger-day').fill(start);await p.locator('#ledger-day').dispatchEvent('change');
    const d=await(await read).json();assert.equal(d.orders.paid_orders,count);assert.equal(d.orders.payer_total_fen,known);assert.equal(d.orders.unknown_customer_count,unknown);
    await p.waitForFunction(date=>{try{return JSON.parse(document.querySelector('#admin-ledger').textContent).day===date}catch{return false}},start);
    const ui=JSON.parse(await p.locator('#admin-ledger').innerText());assert.equal(ui.orders.payer_total_receipt,words);assert.match(ui.orders.payer_total_basis,/仅为已核实实付合计/);
    assert.equal(ui.orders.gross_paid_fen,d.orders.gross_paid_fen);
   }
   }
  }else{
   await nav('payments');await query('payments');
   const check=actionPath(a), bhist=actionPath(b);
   if(mode==='read-race'){
    const initial=await action(a,'微信原单核对','POST');assert.equal((await initial.json()).order_no,a);
    await pane.filter({hasText:'模拟核对'}).waitFor();
   }
   // Hold the actual authorized HTTP reply after the original server request
   // completes, then deliver it following a different selected order/action.
   async function hold(no,kind,suffix='channel-check',fail=false){
    let ready,release;const received=new Promise(r=>ready=r),paused=new Promise(r=>release=r);
    const path=actionPath(no,suffix);let captured;
    const handler=async r=>{
      if(r.request().method()!==kind)return r.fallback();
      if(fail){captured={failure:true};ready();await paused;return r.fulfill({status:503,json:{detail:'合成旧原单查询失败'}});}
      const actual=await r.fetch();captured=await actual.json();ready();await paused;await r.fulfill({response:actual});
    };
    await p.route('**'+path,handler);
    return {received,release:async()=>{const done=resp(path,(_,m)=>m===kind);release();await done;await p.unroute('**'+path,handler);await p.waitForTimeout(80);},get captured(){return captured}};
   }
   const oldName=mode==='read-race'?'查看核对历史':mode==='write-race'?'微信原单核对':'核实历史原单实付';
   const oldMethod=mode==='read-race'?'GET':'POST',suffix=mode==='legacy-race'?'verify-original-payment':'channel-check';
   const line=await disclose(a);const late=await hold(a,oldMethod,suffix);
   await line.getByRole('button',{name:oldName,exact:true}).click();await late.received;
   if(mode==='legacy-race')assert.equal(late.captured.status,'VERIFIED_ORIGINAL');
   else if(mode==='read-race')assert(late.captured.items.length>0&&late.captured.items.every(x=>x.order_no===a));
   else assert.equal(late.captured.order_no,a);
   // A/B are on the same page, selecting B itself invalidates the old action.
   await row(b).getByRole('button',{name:'查看原单摘要 '+b}).click();
   const empty=await action(b,'查看核对历史','GET');assert.equal((await empty.json()).items.length,0);
   await pane.filter({hasText:'尚无原单核对记录'}).waitFor();
   const before=await pane.innerText();await late.release();assert.equal(await pane.innerText(),before);assert(before.includes(b));
   // Real filter then late error: B's receipt must survive any old A error.
   await query('payments',day,day,a);let held=await hold(a,'GET','channel-check',true);
   await(await disclose(a)).getByRole('button',{name:'查看核对历史',exact:true}).click();await held.received;
   await query('payments',day,day,b);
   const current=await action(b,'查看核对历史','GET');assert.equal((await current.json()).items.length,0);
   await pane.filter({hasText:b}).filter({hasText:'尚无原单核对记录'}).waitFor();const prior=await pane.innerText();
   await held.release();assert.equal(await pane.innerText(),prior);
   if(mode==='read-race'){
    await query('payments');
    held=await hold(a,'GET','channel-check');
    await(await disclose(a)).getByRole('button',{name:'查看核对历史',exact:true}).click();await held.received;
    const next=resp(rpt,q=>q.has('cursor'));await p.getByRole('button',{name:'下一页',exact:true}).click();const nextData=await(await next).json();
    assert(nextData.items.length>0);await row(nextData.items[0].order_no).waitFor();
    const target=nextData.items[0].order_no,read=await action(target,'查看核对历史','GET');assert.equal((await read.json()).items.length,0);
    await pane.filter({hasText:target}).filter({hasText:'尚无原单核对记录'}).waitFor();const p2=await pane.innerText();
    await held.release();assert.equal(await pane.innerText(),p2);
    await query('payments',day,day,b);
   }
   // Same order newest action wins even when action kinds differ.
   held=await hold(b,'GET','channel-check');
   await(await disclose(b)).getByRole('button',{name:'查看核对历史',exact:true}).click();await held.received;
   const newest=await action(b,'微信原单核对','POST');assert.equal((await newest.json()).order_no,b);
   await pane.filter({hasText:b}).filter({hasText:'模拟核对'}).waitFor();const last=await pane.innerText();
   await held.release();assert.equal(await pane.innerText(),last);
   // Leaving and returning is an invalidation, even if the same DOM is retained.
   held=await hold(b,'GET','channel-check');
   await(await disclose(b)).getByRole('button',{name:'查看核对历史',exact:true}).click();await held.received;
   await nav('ledger');await nav('payments');await held.release();assert.equal(await pane.innerText(),'');
   const restored=await action(b,'查看核对历史','GET');assert((await restored.json()).items.length>0);
   await pane.filter({hasText:b}).filter({hasText:'模拟核对'}).waitFor();
   // Auth expiry clears private results (actual protected data response held).
   held=await hold(b,'GET','channel-check');await(await disclose(b)).getByRole('button',{name:'查看核对历史',exact:true}).click();await held.received;
   // Release on logout; no change of original payment due to these read actions.
   await p.locator('#admin-logout').click();await p.locator('#admin-login').waitFor();await held.release();
   assert.equal(await p.locator('#ops-report-payments').innerText(),'');
  }
  assert.deepEqual(errors,[]);
 }finally{await br.close()}
})().catch(e=>{console.error(e);process.exitCode=1});

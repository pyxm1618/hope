'use strict';
const assert=require('node:assert/strict'),{chromium}=require('playwright');
const origin=process.env.HOPE_BROWSER_ORIGIN,mode=process.env.SCENARIO;
assert.match(origin,/^http:\/\/127\.0\.0\.1:\d+$/);
(async()=>{
 const b=await chromium.launch({executablePath:process.env.HOPE_CHROMIUM_EXECUTABLE});
 try{
  const p=await b.newPage({locale:'zh-CN',timezoneId:'Asia/Shanghai',viewport:{width:1366,height:900}});
  await p.clock.setFixedTime(new Date(process.env.HOPE_BROWSER_NOW));
  const errors=[];
  p.on('pageerror',e=>errors.push(e.message));
  await p.route('**/*',r=>new URL(r.request().url()).origin===origin?r.continue():r.abort());
  p.setDefaultTimeout(5000);
  const el=s=>p.locator(s),btn=(host,name)=>host.getByRole('button',{name,exact:true});
  const panel=k=>el('[data-panel=ops-'+k+']');
  const go=async k=>{await el('aside a[href="#ops-'+k+'"]').click();await panel(k).waitFor()};
  const clickFor=async(control,suffix,method='GET')=>{
   const [r]=await Promise.all([p.waitForResponse(res=>new URL(res.url()).pathname.endsWith(suffix)&&res.request().method()===method),control.click()]);
   assert.equal(r.status(),200,suffix);return r.json();
  };
  const open=async k=>{
   const fold=panel(k).locator('.op-filter-fold');
   if(!await fold.locator('form').isVisible())await fold.locator('summary').first().click();
   return fold.locator('form');
  };
  const query=async(k,view)=>{
   const f=await open(k);
   await f.locator('[name=start]').fill('2026-12-24');
   await f.locator('[name=end]').fill('2026-12-25');
   const d=await clickFor(btn(f,'查询'),'/reports/'+view);
   await f.waitFor({state:'hidden'});return d;
  };
  const login=async()=>{
   await p.goto(origin+'/previous-admin');
   await el('#admin-password').fill(process.env.OPS_LOGIN);await el('#admin-login button').click();
   await el('#admin-workspace').waitFor();await el('#ops-summary-figures > a').first().waitFor();
  };
  await login();
  if(mode==='lost'){
   await p.context().clearCookies();await p.goto(origin+'/h5/cases?role=admin');
   await el('#case-gate-status').filter({hasText:/失效|结束/}).waitFor();
   assert.doesNotMatch(await el('#case-gate-status').innerText(),/微信/);
   await el('#case-gate a').click();await el('#admin-login').waitFor();return;
  }
  if(mode==='zero'){
   await go('shops');await el('#ops-report-shops tbody tr').nth(1).waitFor();
   const rates=await el('#ops-report-shops tbody tr td:nth-child(4)').allInnerTexts();
   assert.deepEqual(rates,['—','—']);
  }
  if(mode==='scan'){
   await go('shops');await el('#ops-report-shops tbody tr').nth(1).waitFor();
   for(const n of [0,1]){
    await el('#ops-shops-figures a').nth(n).click();
    assert.equal(await p.evaluate(()=>document.activeElement?.closest('#ops-report-shops')?.id),'ops-report-shops');
   }
  }
  if(mode==='ratios'){
   await go('payments');await query('payments','orders');
   await el('#ops-report-payments .op-report-footer summary').click();
   assert.match(await el('#ops-report-payments .op-report-footer details').innerText(),/扫码成交率：75(?:\.0)?%/);
  }
  if(mode==='inventory'){
   await go('codes');
   const rows=el('#codes-list tbody tr');
   await rows.nth(29).waitFor();
   const first=await rows.first().innerText();
   assert.equal(await el('#codes-prev').isDisabled(),true);
   await clickFor(el('#codes-next'),'/admin/codes');
   await rows.nth(29).waitFor();
   assert.notEqual(await rows.first().innerText(),first);
   assert.equal(await el('#codes-next').isDisabled(),true,'60 records must end on page 2');
   await clickFor(el('#codes-prev'),'/admin/codes');await rows.nth(29).waitFor();
   assert.equal(await rows.first().innerText(),first);
  }
  if(mode==='scope'){
   await go('codes');await el('#codes-list tbody tr').first().waitFor();
   const f=await open('codes');await f.locator('[name=batch]').fill('不存在的批次');
   await f.locator('details summary').click();
   const d=await clickFor(btn(f,'昨天'),'/reports/codes');
   assert.equal(d.items.length,0);await f.waitFor({state:'hidden'});
   await p.waitForLoadState('networkidle');
   assert.equal(await el('#codes-list tbody tr').count(),0,'quick date and inventory cannot disagree on batch');
  }
  if(mode==='privacy'){
   await go('ledger');await el('.op-ledger-details summary').first().click();
   await el('#admin-metrics').getByText(/买家封存/).waitFor();
   const stats=await el('#admin-metrics').innerText();
   assert.doesNotMatch(stats,/null|undefined/);assert.match(stats,/买家封存.*不披露/);
  }
  if(mode==='filters'){
   for(const key of ['payments','shops','codes','ledger']){
    await go(key);const f=await open(key);
    await f.locator('details summary').click();
    for(const n of ['event','undated','crossday','sort']){
     const relevant=n==='sort'?['codes','shops'].includes(key):key==='ledger';
     assert.equal(await f.locator('[name='+n+']').isVisible(),relevant,key+' '+n);
    }
   }
  }
  if(mode==='dates'){
   await go('ledger');await query('ledger','funds');
   const f=await open('ledger');await f.locator('details summary').click();
   await f.locator('[name=undated]').check();
   const d=await clickFor(btn(f,'查询'),'/reports/funds');
   assert.equal(d.items.length,0);
   assert.equal(d.from,null);assert.equal(d.to,null);
   const [file]=await Promise.all([p.waitForEvent('download'),btn(panel('ledger'),'下载本筛选的 CSV').click()]);
   assert.match(require('node:fs').readFileSync(await file.path(),'utf8'),/,,,待核日期（不按日期筛选）/);
   assert.match(await panel('ledger').locator('.op-filter-description').innerText(),/待核日期/);
   assert.doesNotMatch(await panel('ledger').locator('.op-filter-description').innerText(),/2026/);
  }
  if(mode==='exports'){
   for(const [key,view,n] of [['payments','orders',4],['shops','vendors',2],['ledger','funds',7],['codes','codes',5]]){
    await go(key);const d=await query(key,view);
    const dl=btn(panel(key),'下载本筛选的 CSV');
    const [file]=await Promise.all([p.waitForEvent('download'),dl.click()]);
    const lines=require('node:fs').readFileSync(await file.path(),'utf8').trim().split(/\r?\n/);
    assert.equal(lines.length,n+3);assert.equal(d.summary.rows,n);
    const f=await open(key);await f.locator('[name=start]').fill('2026-12-25');
    assert.equal(await dl.isDisabled(),true,'unsent date must not export prior cohort');
    await f.locator('[name=start]').fill('2026-12-24');assert.equal(await dl.isEnabled(),true);
   }
  }
  if(mode==='cases'){
   await go('cases');
   const trigger=panel('cases').locator('.op-filter-fold > summary');
   await el('#ops-cases-time').filter({hasText:'更新'}).waitFor();
   for(const width of [320,390]){
    await p.setViewportSize({width,height:740});
    assert.ok((await trigger.boundingBox()).width>=90);
    await trigger.click();await el('#work-start').waitFor();
    await trigger.click();await el('#work-start').waitFor({state:'hidden'});
   }
   await p.getByText('买家与摊主工单 ›',{exact:true}).click();
   await el('#cases select').first().waitFor();
   const action=async(label,value)=>{
    await btn(p,label).first().click();await el('dialog :is(input,textarea)').fill(value);
    const [response]=await Promise.all([p.waitForResponse(r=>r.request().method()==='POST'),el('dialog button[type=submit]').click()]);
    assert.equal(response.status(),200);await el('#cases').getByText(value,{exact:false}).first().waitFor();
   };
   await action('分派','运营甲');await action('内部备注','仅内部可见');await action('公开回复','合成公开答复');
   for(const value of ['IN_REVIEW','WAITING_EXTERNAL','CLOSED']){
    await el('#cases select').first().selectOption(value);
    const reply=await clickFor(btn(p,'更新工单进度（不改变资金状态）').first(),'/admin/cases');
    if(value==='CLOSED')assert.equal(reply.items.length,0);else {assert.equal(reply.items[0].status,value);await p.waitForFunction(v=>document.querySelector('#cases select')?.value===v&&!document.querySelector('#cases').inert,value);}
   }
   await el('#filter').selectOption('CLOSED');await el('#cases select').first().waitFor();
   await clickFor(el('#refresh'),'/admin/cases');await el('#back').click();await el('[data-tab=tasks][aria-current=true]').waitFor();await el('#appeals').waitFor();
  }
  await el('#admin-logout').click();await el('#admin-password').waitFor();
  assert.deepEqual(errors,[]);
 }finally{await b.close()}
})().catch(e=>{console.error(e);process.exitCode=1});

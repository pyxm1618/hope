'use strict';
const assert=require('node:assert/strict'),{chromium}=require('playwright'),origin=process.env.HOPE_BROWSER_ORIGIN;
assert.match(origin,/^http:\/\/127\.0\.0\.1:\d+$/);
(async()=>{
 const browser=await chromium.launch({headless:true,executablePath:process.env.HOPE_CHROMIUM_EXECUTABLE,args:['--mute-audio']});
 try{
  for(const role of [process.env.HOPE_OPS_DIALOG_ROLE]) for(const status of [Number(process.env.HOPE_OPS_DIALOG_STATUS)]){
   assert(['cases','bills'].includes(role)&&[401,403].includes(status));
   const page=await browser.newPage({viewport:{width:800,height:840}}), errors=[],posts=[];
   page.on('pageerror',e=>errors.push(e.message));page.setDefaultTimeout(6500);
   if(process.env.HOPE_OPS_DIALOG_FALLBACK==='1')await page.addInitScript(()=>{HTMLDialogElement.prototype.showModal=undefined;});
   const isCase=role==='cases',loadPath='/api/hope/admin/'+role;
   let phase='initial',resolveArrival;
   const hold=new Promise(resolve=>resolveArrival=resolve);let held;
   const sample='fixture-private-note',newNote='fixture-new-session-note';
   await page.route('**/*',async r=>{
    const u=new URL(r.request().url()),method=r.request().method();
    if(u.origin!==origin)return r.abort();
    if(u.pathname==='/api/hope/admin/session')return r.fulfill({json:{csrf_token:'fixture-'+phase,mock:true}});
    if(method==='POST'&&u.pathname.startsWith(loadPath+'/')){
     posts.push({path:u.pathname,body:r.request().postDataJSON(),csrf:r.request().headers()['x-csrf-token']});
     return r.fulfill({json:{}});
    }
    if(u.pathname===loadPath){
     if(phase==='hold'){held=r;resolveArrival();return;}
     return r.fulfill({json:isCase?{items:[{case_no:'FIXTURE',status:'IN_REVIEW',order_no:'ORDER',assigned_to:'staff',entries:[]}],next_offset:null}:{label:'fixture',differences:[]}});
    }
    if(!isCase&&u.pathname===loadPath+'/alerts')return r.fulfill({json:{alerts:[{id:1,signal:'ORDER_CLOSE_REVIEW',order_ref:'ORDER',
      present:true,local_state:'UNPAID',assigned_to:'fixture-staff',next_step:phase==='fresh'?'':sample}]}});
    if(u.pathname.startsWith('/api/'))return r.fulfill({status:418,body:'isolated test blocks other API actions'});
    return r.continue();
   });
   const entry=()=>page.getByRole('button',{name:isCase?'内部备注':'登记核查',exact:true});
   const nav=()=>page.goto(origin+(isCase?'/h5/cases?role=admin':'/h5/admin/bills'));
   const modal=()=>page.locator('.ops-prompt[open]');
   await nav();await entry().waitFor();
   await page.evaluate(()=>{window.testClose=window.HopeOpsDialog.form('pagehide',[{label:'fixture',value:'sample'}]);});
   const detached=await modal().locator('input').elementHandle();
   await page.evaluate(()=>window.dispatchEvent(new Event('pagehide')));
   assert.equal(await modal().count(),0);
   assert.equal(await detached.evaluate(el=>el.value),'');
   assert.equal(await page.evaluate(()=>window.testClose),null);
   await nav();await entry().waitFor();
   if(!isCase){phase='hold';await page.locator('#load').click();await hold;}
   // Open a private form. Staff rows are now inert while their own query
   // is pending; open before that query instead of defeating the gate. Reopen via the shared dialog API to exercise its
   // single active resolver: displaced inputs must not survive or submit.
   await entry().click();await modal().waitFor();
   await modal().locator('textarea').fill(sample);
   const oldForm=await modal().locator('form').elementHandle();
   await page.evaluate(()=>{window.__replacement=window.HopeOpsDialog.form('fixture replacement',[{label:'fixture',long:true,value:'fixture-replaced'}]);});
   assert.equal(await modal().count(),1);
   assert.equal(await oldForm.evaluate(f=>f.isConnected),false);
   assert.equal(await oldForm.evaluate(f=>f.querySelector('textarea').value),'');
   await page.getByRole('button',{name:'取消',exact:true}).click();
   assert.equal(await page.evaluate(()=>window.__replacement),null);
   const staleButton=await entry().elementHandle();
   await entry().click();await modal().locator('textarea').fill(sample);
   const staleForm=await modal().locator('form').elementHandle();
   if(isCase){
     phase='hold';
     // An already-open form can overlap a programmatically queued refresh.
     // The network result must still clear it and every private field.
     await page.evaluate(()=>{document.getElementById('refresh').onclick();});await hold;
     assert.equal(await staleButton.evaluate(el=>Boolean(el.closest('[inert]'))),true);
   }
   await held.fulfill({status,json:{detail:'fixture session ended'}});
   if(isCase)await page.locator('#case-gate').waitFor();
   else await page.getByText('会话已结束，请返回运营后台登录。',{exact:true}).waitFor();
   assert(await page.locator(isCase?'main':'#desk').isHidden());
   if(isCase)assert(await page.locator('main').evaluate(el=>el.inert));
   assert.equal(await page.locator('.ops-prompt').count(),0,role+' '+status+' old form still present');
   assert.equal(await staleForm.evaluate(f=>f.querySelector('textarea').value),'');
   // Simulate an already queued stale submit on the removed form. Cancellation
   // must settle the original action only once and never launch a write.
   await staleForm.evaluate(f=>f.dispatchEvent(new Event('submit',{cancelable:true})));
   await staleButton.evaluate(el=>el.dispatchEvent(new MouseEvent('click',{bubbles:true,cancelable:true})));
   assert.deepEqual(posts,[]);assert.equal(await page.locator('.ops-prompt').count(),0);
   // A fresh legitimate session still opens and submits an independently chosen action.
   phase='fresh';
   if(isCase)await nav();
   else{
    const visibility=async hidden=>page.evaluate(value=>{Object.defineProperty(document,'hidden',{configurable:true,get:()=>value});document.dispatchEvent(new Event('visibilitychange'));},hidden);
    await visibility(true);await visibility(false);await entry().waitFor();
    await staleButton.evaluate(el=>el.dispatchEvent(new MouseEvent('click',{bubbles:true,cancelable:true})));
    assert.equal(await page.locator('.ops-prompt').count(),0);assert.deepEqual(posts,[]);
   }
   await entry().waitFor();await entry().click();
   assert.equal(await modal().locator('textarea').inputValue(),'');
   await modal().locator('textarea').fill(newNote);
   const response=page.waitForResponse(r=>r.request().method()==='POST'&&r.url().includes(loadPath+'/'));
   await modal().getByRole('button',{name:isCase?'保存备注':'确认登记',exact:true}).click();
   await response;
   assert.equal(posts.length,1);
   assert.equal(posts[0].csrf,'fixture-fresh');
   assert.equal(isCase?posts[0].body.message:posts[0].body.next_step,newNote);
   assert.deepEqual(errors,[]);await page.close();
   console.log(role,status,'removed, cancelled, no stale write, fresh action succeeds');
  }
 }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});

'use strict';
const {chromium}=require('playwright'), assert=require('node:assert/strict');
const E=process.env,base=E.HOPE_BROWSER_ORIGIN;
assert.match(base,/^http:\/\/127\.0\.0\.1:\d+$/);
(async()=>{
 const b=await chromium.launch({executablePath:E.HOPE_CHROMIUM_EXECUTABLE,headless:true});
 try{
  for(const width of [320,390]){
   const ctx=await b.newContext({isMobile:true,hasTouch:true,viewport:{width,height:844},locale:'zh-CN'});
   const p=await ctx.newPage(),writes=[],external=[],errors=[];p.setDefaultTimeout(6000);
   await ctx.route('**/*',r=>new URL(r.request().url()).origin===base?r.continue():(external.push(r.request().url()),r.abort()));
   p.on('pageerror',e=>errors.push(e.message));
   await p.goto(base+'/h5?mock_openid=buyer-order-picker-owner');
   await p.locator('#j-navigation summary').click();await p.locator('#j-navigation [data-nav=orders]').click();
   p.on('request',r=>{if(r.method()!=='GET')writes.push(r.method());});
   const list=p.locator('[data-j-page="25"]:visible'),toggle=list.getByRole('button',{name:'申诉',exact:true});
   const panel=list.getByRole('region',{name:'选择售后订单'});
   await toggle.waitFor();assert.equal(await list.locator('.j-purchase-detail').count(),3);
   for(const ref of [E.OLD,E.CURRENT]){
    // Each full-page return from support has its own signed document URL.
    const start=p.url();
    await toggle.press('Enter');assert.equal(p.url(),start);
    assert.equal(await toggle.getAttribute('aria-expanded'),'true');assert.equal(await panel.getByRole('link').count(),2);
    const names=await panel.innerText();assert(!names.includes(E.PENDING)&&!names.includes(E.OTHER));
    let selected=panel.getByRole('link',{name:new RegExp(ref)});
    await selected.focus();await selected.press('Escape');
    assert.equal(await toggle.evaluate(e=>document.activeElement===e),true);assert.equal(await panel.count(),0);
    await toggle.tap();selected=panel.getByRole('link',{name:new RegExp(ref)});
    assert((await selected.boundingBox()).height>=44);
    const sheet=base+'/__picker-large.css';await p.route(sheet,r=>r.fulfill({contentType:'text/css',body:'.j-support-receipt :is(strong,span){font-size:200%!important}'}),{times:1});
    const style=await p.addStyleTag({url:sheet});
    assert(await panel.evaluate(e=>e.scrollWidth<=e.clientWidth&&document.documentElement.scrollWidth<=innerWidth));
    await style.evaluate(e=>e.remove());
    await selected.press('Enter');await p.locator('[data-j-page="28"]:visible').waitFor();
    assert.equal(new URL(p.url()).searchParams.get('ref'),ref);assert.equal(new URL(p.url()).searchParams.get('mode'),'progress');
    await p.getByText('还没有已提交的工单。',{exact:true}).waitFor();
    await p.getByRole('button',{name:'我的订单',exact:true}).click();await toggle.waitFor();
   }
   assert.equal(await toggle.getAttribute('aria-expanded'),'false');
   // A normal foreground refresh keeps the complete case workspace (including
   // the separate J footer submit) unavailable until this generation verifies.
   if(width===390){
    const main=p.locator('main');
    for(const [mode,id] of [['progress','28'],['submit','27']]){
      await p.goto(base+'/h5/cases?'+new URLSearchParams({role:'buyer',mode,ref:E.CURRENT}));
      const screen=main.locator('[data-j-page="'+id+'"]');
      await screen.waitFor();
      const form=p.locator('#message');if(mode==='submit')await form.fill('本地测试草稿');
      let pending=[],waiting=[];
      const routeHandler=async r=>{
        if(waiting.length){const began=waiting.shift();await new Promise(release=>{pending.push(release);began();});}
        await r.continue();
      };
      await p.route('**/api/hope/session',routeHandler);
      try{
        for(let i=0;i<2;i++){
          const start=new Promise(resolve=>waiting.push(resolve));
          await p.evaluate(()=>document.dispatchEvent(new Event('visibilitychange')));
          await start;
          assert(await main.evaluate(m=>m.inert&&m.hidden));assert(!(await screen.isVisible()));
          assert(!(await p.locator('#case-send').isVisible()));
        }
        const older=p.waitForResponse(r=>new URL(r.url()).pathname==='/api/hope/session');
        pending.shift()();await older;
        assert(await main.evaluate(m=>m.inert&&m.hidden));
        pending.shift()();await screen.waitFor();
        assert(await main.evaluate(m=>!m.inert&&!m.hidden));
        if(mode==='submit')assert.equal(await form.inputValue(),'本地测试草稿');
      }finally{for(const release of pending)release();await p.unroute('**/api/hope/session',routeHandler);}
    }
   }
   await ctx.clearCookies();await p.goto(base+'/h5?mock_openid=buyer-order-picker-empty');await p.locator('#j-navigation summary').click();await p.locator('#j-navigation [data-nav=orders]').click();
   await p.getByText('暂无订单记录。',{exact:true}).waitFor();assert.equal(await toggle.count(),0);
   assert.deepEqual(writes,[]);assert.deepEqual(errors,[]);assert.deepEqual(external,[]);await ctx.close();
  }
 }finally{await b.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});

'use strict';
// All identities, quotes and receipts are produced by the loopback test merchant.
const assert=require('node:assert/strict');
const {chromium}=require('playwright');
const origin=process.env.HOPE_BROWSER_ORIGIN;assert.match(origin,/^http:\/\/127\.0\.0\.1:\d+$/);
(async()=>{
 const browser=await chromium.launch({headless:true,executablePath:process.env.HOPE_CHROMIUM_EXECUTABLE,args:['--disable-dev-shm-usage']});
 try{
  for(const w of [320,390,430]){
   const ctx=await browser.newContext({viewport:{width:w,height:w===320?693:844},deviceScaleFactor:1,isMobile:true,hasTouch:true});
   const errs=[],calls=[],external=[],assets=[];const p=await ctx.newPage();
   await ctx.route('**/*',route=>{const u=new URL(route.request().url());if(u.origin!==origin){external.push(u.href);return route.abort();}return route.continue();});
   p.on('pageerror',e=>errs.push(e.message));p.on('console',m=>{if(m.type()==='error')errs.push(m.text());});
   p.on('response',r=>{if(new URL(r.url()).pathname.includes('/j/'))assets.push([r.url().split('/').pop(),r.status(),r.headers()['content-type']]);});
   p.on('request',r=>{if(r.method()==='POST'&&new URL(r.url()).pathname==='/api/hope/orders')calls.push(r.postDataJSON());});
   await p.goto(origin+'/h5?mock_openid=jcheckout-test-'+w);await p.locator('#view-home').waitFor();
   await p.goto(origin+'/h5/app?view=checkout');await p.locator('#j-confirm:enabled').waitFor();
   await p.emulateMedia({reducedMotion:w===320?'reduce':'no-preference'});
   const shot=async id=>{
    const root=p.locator('[data-j-page="'+id+'"]:visible').first();await root.waitFor();await p.evaluate(()=>document.fonts.ready);
    assert.equal(await root.evaluate(e=>e.getBoundingClientRect().width),w);
    assert(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
    if(process.env.HOPE_VISUAL_DIR)await root.screenshot({path:process.env.HOPE_VISUAL_DIR+'/J'+id+'-'+w+'.png'});
    console.log('J'+id,w,await root.evaluate(e=>({y:e.getBoundingClientRect().y,h:e.getBoundingClientRect().height})));
   };
   await shot('01');await p.locator('#j-confirm').tap();await p.locator('[data-scene=choose]').tap();for(let i=0;i<2;i++)await p.locator('#j-plus').tap();
   assert.match(await p.locator('#btn-pay').innerText(),/20/);assert.equal(calls.length,0);await shot('02');
   await p.locator('#agree-terms').check();await p.locator('#j-edit-order').tap();
   assert(await p.locator('#unlock-date').evaluate(input=>input.readOnly));await p.locator('#j-confirm').tap();
   await p.locator('[data-scene=friend]').tap();assert.equal(await p.locator('#agree-terms').isChecked(),false);
   assert.match(await p.locator('#j-order time[data-date]').innerText(),/2027\.12\.31/);
   if(w!==430){
    // A stale or unknowable payment is still the original order. Withhold the local
    // mock acknowledgement; no actual provider request can leave this browser.
    await p.route('**/api/hope/mock/pay-success/*',route=>route.fulfill({json:{}}));
   }
   await p.locator('#agree-terms').check();await p.locator('#btn-pay').tap();
   await p.locator(w===430?'#j-idea':'#pay-result article').waitFor();assert.equal(calls.length,1);assert.equal(calls[0].seat_count,2);
   if(w!==430){
    await shot('29');
    const pending=p.locator('[data-j-page="29"]:visible');
    // Frozen confirmation uses one precise, visible safety notice (no
    // duplicate legacy banner). Keep the original no-repeat and lookup checks.
    await pending.getByText('如果微信已经扣款，请不要再付一次。查询原单不会扣款。',{exact:true}).waitFor();
    assert.equal(await pending.getByRole('button',{name:'继续这笔原单支付'}).isVisible(),true);
    const primary=await pending.getByRole('button',{name:'只查询原单'}).boundingBox();assert(primary.height>=44&&primary.y+primary.height<=(w===320?693:844));
    const openRef=pending.locator('.j-pending-reference > summary');await openRef.press('Enter');
    await pending.getByText('2 人 · ¥10 · 开封日 2027-12-31',{exact:true}).waitFor();
    await pending.getByText('只查原单不会扣款；若想继续原笔支付，请先核对。',{exact:true}).waitFor();
    const ref=await pending.getByRole('textbox',{name:'完整原单编号'}).inputValue();
    const checked=p.waitForResponse(r=>new URL(r.url()).pathname==='/api/hope/orders/'+encodeURIComponent(ref));
    await p.getByRole('button',{name:'只查询原单'}).tap();await checked;assert.equal(calls.length,1);
   }
   else{assert(await p.locator('#j-studio-screen #j-idea').isVisible());}
   console.log(JSON.stringify({w,errs,external,assets}));
   assert.deepEqual(errs,[]);assert.deepEqual(external,[]);assert(assets.every(x=>x[1]===200));
   assert(assets.some(x=>x[0]==='body.woff2'&&x[2]==='font/woff2'));
   await ctx.close();
  }
 }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1});

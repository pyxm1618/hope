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
   await p.goto(origin+'/h5?mock_openid=jcheckout-test-'+w);
   await p.locator('#j-confirm:enabled').waitFor();
   await p.emulateMedia({reducedMotion:w===320?'reduce':'no-preference'});
   const shot=async id=>{
    const root=p.locator('[data-j-page="'+id+'"]:visible').first();await root.waitFor();await p.evaluate(()=>document.fonts.ready);
    assert.equal(await root.evaluate(e=>e.getBoundingClientRect().width),w);
    assert(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
    if(process.env.HOPE_VISUAL_DIR)await root.screenshot({path:process.env.HOPE_VISUAL_DIR+'/J'+id+'-'+w+'.png'});
    console.log('J'+id,w,await root.evaluate(e=>({y:e.getBoundingClientRect().y,h:e.getBoundingClientRect().height})));
   };
   await shot('01');await p.locator('#j-confirm').tap();await p.locator('[data-scene=friends]').tap();
   assert.match(await p.locator('#j-show-terms').innerText(),/20/);assert.equal(calls.length,0);await shot('02');
   await p.locator('#j-show-terms').click();await p.locator('#agree-terms').check();await p.locator('#entry-back').tap();await p.locator('#j-edit-order').tap();
   assert(await p.locator('#unlock-date').evaluate(input=>input.readOnly));await p.locator('#j-confirm').tap();
   await p.locator('[data-scene=couple]').tap();assert.equal(await p.locator('#agree-terms').isChecked(),false);
   await p.locator('#j-show-terms').click();
   await p.locator('#j-service').tap();
   assert.equal(await p.locator('#j-terms time[data-date]').count(),0);
   assert.match(await p.locator('#j-terms').innerText(),/按实际付款日计算，次年同日零时起可开封/);
   await p.locator('#j-terms .j-close').tap();
   if(w!==430){
    // A stale or unknowable payment is still the original order. Withhold the local
    // mock acknowledgement; no actual provider request can leave this browser.
    await p.route('**/api/hope/mock/pay-success/*',route=>route.fulfill({json:{}}));
   }
   await p.locator('#agree-terms').check();await p.locator('#btn-pay').tap();
   await p.locator(w===430?'#j-idea':'#j-order[data-payment-state="UNPAID"] #pay-result').waitFor();assert.equal(calls.length,1);assert.equal(calls[0].seat_count,2);
   if(w!==430){
    const pending=p.locator('#j-order #pay-result');
    await pending.getByText('付款结果还在确认中，请勿重复付款。',{exact:true}).waitFor();
    assert.equal(await p.locator('[data-design="43"]').count(),0);
    assert(await p.locator('#btn-pay').isHidden());
    assert.equal(await pending.getByRole('button',{name:'核对原单'}).count(),0);
    assert.equal(await pending.getByRole('button',{name:'订单'}).count(),1);
    const primary=await pending.getByRole('button',{name:'查询结果'}).boundingBox();assert(primary.height>=44&&primary.y+primary.height<=(w===320?693:844));
    const openRef=pending.locator('.j-pending-reference > summary');await openRef.press('Enter');
    await pending.getByText('2 人 · ¥10',{exact:true}).waitFor();
    assert.doesNotMatch(await pending.innerText(),/重复支付|不要再付|不会扣款/);
    const ref=await pending.getByRole('textbox',{name:'完整原单编号'}).inputValue();
    const checked=p.waitForResponse(r=>new URL(r.url()).pathname==='/api/hope/orders/'+encodeURIComponent(ref));
    await pending.getByRole('button',{name:'查询结果'}).tap();
    const response=await (await checked).json();
    assert.equal(response.unpaid_confirmed,true);
    await pending.getByRole('button',{name:'核对原单'}).waitFor();assert.equal(calls.length,1);
    if(w===390){
     await pending.getByRole('button',{name:'稍后处理',exact:true}).tap();await p.locator('#view-orders').waitFor();
     assert.equal(calls.length,1,'leaving the receipt must not submit a second order');
    }
   }
   else{
    // A paid buyer who has not written a wish can still send more gifts.
    assert(await p.locator('#j-studio-screen #j-idea').isVisible());
    await p.goto(origin+'/h5/app?view=home');
    const again=p.getByRole('button',{name:'再送礼',exact:true});
    const heading=p.getByRole('heading',{name:'还想送给几位朋友？',exact:true});
    await again.tap();await heading.waitFor();
    assert.equal(await p.locator('#j-front:visible,#tier-list:visible,.folio-allocation:visible,.folio-stepper input').count(),0);
    assert.doesNotMatch(await p.locator('#view-checkout').innerText(),/自己一份|想和谁一起许愿|另一笔新购/);
    assert(await p.locator('#j-minus').isDisabled());
    assert.equal(await p.locator('#j-qty').innerText(),'送出 1 份');
    assert.equal(await p.locator('[data-price]').innerText(),'5');
    const giftShot=async label=>{
     await require('./hope_frozen_capture.cjs')(p);
     if(process.env.HOPE_VISUAL_DIR)await p.screenshot({path:process.env.HOPE_VISUAL_DIR+'/gift-only-'+label+'.png',animations:'disabled'});
     assert(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
    };
    await giftShot('entry');
    await p.setViewportSize({width:320,height:568});
    await p.locator('#j-plus').tap();
    assert.equal(await p.locator('[data-price]').innerText(),'10');
    for(let n=2;n<500;n++)await p.locator('#j-plus').dispatchEvent('click');
    assert.equal(await p.locator('#j-qty').innerText(),'送出 500 份');
    assert(await p.locator('#j-plus').isDisabled());
    assert.equal(await p.locator('[data-price]').innerText(),'2500');
    await giftShot('maximum');
    await p.locator('#j-show-terms').tap();
    assert.equal(await p.locator('#entry-price').innerText(),'2500');
    assert(!await p.locator('#dup-warn-wrap').isVisible());
    await p.locator('#entry-back').tap();await p.locator('#j-edit-order').tap();
    await again.tap();await heading.waitFor();
    assert.equal(calls.length,1);
    await p.route('**/api/hope/mock/pay-success/*',route=>route.fulfill({json:{}}));
    await p.locator('#j-show-terms').tap();
    assert.equal(await p.locator('#entry-price').innerText(),'5');
    await p.locator('#agree-terms').check();await giftShot('review');
    await p.locator('#btn-pay').tap();
    const pending=p.locator('#j-order[data-payment-state="UNPAID"] #pay-result');
    await pending.waitFor();await giftShot('pending');
    assert.equal(calls.length,2);
    assert.equal(calls[1].gift_only,true);assert.equal(calls[1].seat_count,1);
    assert.equal(await pending.locator('.j-payment-total').textContent(),'送出 1 份¥5');
    await p.reload();await p.getByRole('button',{name:'核对上次订单'}).tap();
    await pending.getByRole('button',{name:'核对原单'}).waitFor();
    assert.equal(await pending.locator('.j-payment-total').textContent(),'送出 1 份¥5');
    await pending.getByRole('button',{name:'核对原单'}).tap();await p.locator('#sheet-submit').tap();
    await p.locator('#j-review[open]').waitFor();
    assert.match(await p.locator('#entry-original').innerText(),/送出 1 份/);
    assert.equal(await p.locator('#entry-price').innerText(),'5');
    assert(!await p.locator('#agree-terms').isChecked());
    await p.locator('#j-service').tap();
    assert.match(await p.locator('#j-terms #j-duration').innerText(),/30 天内请朋友领取.*7 天/);
    assert.equal(await p.locator('#j-terms time[data-date]').count(),0);
    assert.match(await p.locator('#j-terms').innerText(),/按实际付款日计算，次年同日零时起可开封/);
    await p.locator('#j-terms .j-close').tap();
    assert.equal(calls.length,2,'querying the original gift order must not create another');
   }
   console.log(JSON.stringify({w,errs,external,assets}));
   assert.deepEqual(errs,[]);assert.deepEqual(external,[]);assert(assets.every(x=>x[1]===200));
   // Business UI uses system sans. The purchase surface uses the shipped serif.
   assert(assets.some(x=>x[0]==='serif-emphasis.woff2'&&x[2]==='font/woff2'));
   assert(!assets.some(x=>x[0]==='body.woff2'));
   await ctx.close();
  }
 }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1});

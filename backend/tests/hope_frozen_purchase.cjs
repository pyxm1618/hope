'use strict';
// Real quote -> accessible selection -> real test order. The provider is always synthetic.
const assert=require('node:assert/strict');
const {chromium}=require('playwright');const origin=process.env.HOPE_BROWSER_ORIGIN;
assert.match(origin,/^http:\/\/127\.0\.0\.1:\d+$/);
(async()=>{
 const b=await chromium.launch({headless:true,executablePath:process.env.HOPE_CHROMIUM_EXECUTABLE,args:['--mute-audio']});
 try{for(const [w,h] of [[390,693],[390,632],[390,844],[320,568],[375,812]]){
  const ctx=await b.newContext({viewport:{width:w,height:h},deviceScaleFactor:1,isMobile:true,hasTouch:true,reducedMotion:'reduce'}),p=await ctx.newPage(),errors=[],outside=[],orders=[];
  await ctx.route('**/*',r=>{if(new URL(r.request().url()).origin!==origin){outside.push(r.request().url());return r.abort();}return r.continue();});
  p.on('pageerror',e=>errors.push(e.message));p.on('request',r=>{if(r.method()==='POST'&&new URL(r.url()).pathname==='/api/hope/orders')orders.push(r.postDataJSON());});
  const shot=async key=>{await require('./hope_frozen_capture.cjs')(p);if(process.env.HOPE_VISUAL_DIR)await p.screenshot({path:process.env.HOPE_VISUAL_DIR+'/'+key+'-'+w+'x'+h+'.png'});assert(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));};
  if(w===390&&h===693){
   const scanUrl=origin+'/q/'+process.env.HOPE_TEST_CODE+'?mock_openid=folio-scan';
   let claims=0;
   p.on('request',r=>{if(r.method()==='POST'&&r.url().endsWith('/checkout/intro'))claims++});
   const film=p.locator('#daylight[open]');
   // Leave without starting, retry a browser refusal, then fail the media
   // request. None of these attempts may consume this customer's first scan.
   for(let visit=0;visit<3;visit++){
    await p.goto(scanUrl,{waitUntil:'domcontentloaded'});await film.waitFor();
    assert.equal(await film.locator('video').getAttribute('src'),null);
    assert.equal(await film.getAttribute('data-playing'),null);
    assert.equal(await film.locator('.film-caption').innerText(),'今年的愿望，\n明年的礼物。');
    assert.equal(await film.getByRole('button').count(),1);
    assert.equal(await film.locator('progress').count(),0);
    assert.equal(claims,0);
    if(visit===1){
     await film.locator('video').evaluate(v=>{
      v.play=()=>{delete v.play;return Promise.reject(new DOMException('Playback blocked','NotAllowedError'));};
     });
     await film.getByRole('button',{name:'准备好了吗？'}).tap();
     await film.getByRole('button',{name:'轻触再试'}).waitFor();
     assert.equal(claims,0);assert(await film.locator('#daylight-skip').isHidden());
     await p.route('**/j/assets/daylight.mp4',r=>r.abort(),{times:1});
     await film.getByRole('button',{name:'轻触再试'}).tap();
     await film.waitFor({state:'hidden'});
     assert.equal(claims,0);
    }
   }
   let release;const blocked=new Promise(ok=>{release=ok});await p.route('**/j/assets/daylight.mp4',async r=>{await blocked;return r.continue();},{times:1});
   await shot('01-poster');
   await film.getByRole('button',{name:'准备好了吗？'}).tap();
   assert.equal(claims,0);
   assert(await film.locator('#daylight-skip').isHidden());
   const started=p.waitForResponse(r=>r.url().endsWith('/checkout/intro')&&r.ok());
   release();
   await p.locator('#daylight[open][data-playing=true]').waitFor();
   assert.equal((await (await started).json()).play,true);
   assert.equal(claims,1);
   assert(await film.locator('.film-caption').isHidden());
   assert.equal(await film.locator('video').evaluate(v=>v.muted),false);
   await film.getByRole('button',{name:'关闭影片声音'}).tap();
   assert(await film.locator('video').evaluate(v=>v.muted));
   await shot('01');await film.getByRole('button',{name:'跳过'}).click();
   await p.locator('#j-confirm:enabled').waitFor();
   await p.goto(scanUrl);await p.locator('#j-confirm:enabled').waitFor();
   assert.equal(await film.count(),0);assert.equal(claims,1);await ctx.clearCookies();}
  await p.goto(origin+'/h5?mock_openid=folio-purchase-'+w+'x'+h);
  await p.locator('#j-confirm:enabled').waitFor();await shot('02');
  assert.equal(await p.locator('#j-navigation,#mock-mark,#j-checkout-source').count(),0);
  assert.equal(await p.locator('#front-bar [data-nav],#hope-tabs,#midnight-notice,#front-sound,#j-front .j-sound').count(),0);
  assert(await p.locator('#front-back').isHidden());
  assert.equal(await p.locator('#j-confirm').innerText(),'开始许愿');
  assert.equal(await p.locator('.folio-front-letter p').innerText(),'各自许愿，互写祝福，明年一起拆开。');
  await p.locator('#j-confirm').tap();await p.locator('#j-order h2').waitFor();await shot('03-couple');
  assert.deepEqual(await p.locator('#tier-list strong').allTextContents(),['情侣','父母','挚友']);
  assert.equal(await p.locator('#tier-list [aria-pressed=true]').innerText(),'情侣');
  assert.equal(await p.locator('#j-qty').innerText(),'送出 1 份');
  assert.equal(await p.locator('#j-order .j-legal-line,#purchase-rules,#j-order a:visible').count(),0);
  assert.match(await p.locator('#j-show-terms').innerText(),/10/);
  assert.equal(await p.locator('#j-front').evaluate(e=>e.inert),true);
  assert.equal(orders.length,0);await p.locator('[data-scene=parents]').tap();
  assert.match(await p.locator('#j-scene-summary').innerText(),/父母各一份/);
  assert.match(await p.locator('#j-show-terms').innerText(),/15/);await shot('03-parents');
  await p.locator('#j-show-terms').tap();assert.equal(orders.length,0);
  await p.locator('#j-review').waitFor();await shot('03-review');
  assert.match(await p.locator('#entry-window').innerText(),/30 天.*7 天/);
  assert.doesNotMatch(await p.locator('#j-review').innerText(),/72 小时|720 小时|AI 梳理|DeepSeek|反悔|原则上不退|依法或依约/);
  assert.match(await p.locator('#j-terms #refund-summary').textContent(),/原则上不予退款。依法或依约应退的除外/);
  assert.equal(await p.locator('#agree-terms').isChecked(),false);
  assert(await p.locator('#btn-pay').isDisabled());
  assert.equal(await p.locator('#agree-terms').locator('..').innerText(),'已保存');
  await p.locator('#agree-terms').check();
  assert(await p.locator('#entry-qr').evaluate(i=>i.naturalWidth>0));
  assert.equal(await p.locator('#btn-pay').isEnabled(),true);
  await p.locator('#entry-back').click();await p.locator('#j-minus').tap();
  assert.equal(await p.locator('#agree-terms').isChecked(),false);
  assert.match(await p.locator('#j-scene-desc').innerText(),/爸爸或妈妈/);await shot('03-parents-one');
  await p.locator('[data-scene=friends]').tap();
  assert.match(await p.locator('#j-show-terms').innerText(),/20/);
  assert.equal(await p.locator('#j-qty').innerText(),'送出 3 份');
  await shot('03-friends');
  for(let i=0;i<2;i++)await p.locator('#j-plus').tap();
  assert(await p.locator('#j-plus').isEnabled());assert.equal(await p.locator('#j-qty').innerText(),'送出 5 份');
  assert.equal(orders.length,0);await p.locator('#j-edit-order').tap();await p.locator('#j-confirm').tap();
  assert.match(await p.locator('#j-qty').innerText(),/5/);
  assert.equal(await p.locator('.folio-stepper input').count(),0);
  if(w===320){
   for(let n=5;n<500;n++)await p.locator('#j-plus').dispatchEvent('click');
   assert.equal(await p.locator('#j-qty').innerText(),'送出 500 份');
   assert(await p.locator('#j-plus').isDisabled());
   assert.equal(await p.locator('[data-price]').innerText(),'2505');
   await shot('03-maximum');await p.locator('#j-show-terms').tap();
   assert.equal(await p.locator('#entry-price').innerText(),'2505');
   await p.locator('#entry-back').tap();await p.locator('#j-minus').tap();
   assert.equal(await p.locator('#j-qty').innerText(),'送出 499 份');
   assert.equal(await p.locator('[data-price]').innerText(),'2500');
   assert.equal(orders.length,0);
  }
  const withhold=w===320||w===375||w===390&&h===693;
  if(withhold){
    await p.route('**/api/hope/mock/pay-success/*',r=>r.fulfill({json:{}}));
    await p.route(/\/api\/hope\/orders\/HP[A-Za-z0-9]+$/,async r=>{
      await p.locator('#j-order[data-payment-state="WAITING"]').waitFor();
      await shot('03-waiting');await r.continue();
    },{times:1});
  }
  await p.locator('[data-scene=couple]').tap();await p.locator('#j-show-terms').click();await p.locator('#agree-terms').check();await p.locator('#btn-pay').tap();
  if(withhold){const pending=p.locator('#j-order[data-payment-state="UNPAID"] #pay-result');await pending.waitFor();await shot('03-delayed');
   assert.equal(await p.locator('[data-design="43"]').count(),0);
   assert(await p.locator('#btn-pay').isHidden());
   await Promise.all([p.waitForResponse(r=>r.request().method()==='GET'&&/\/orders\/HP/.test(r.url())),pending.getByRole('button',{name:'查询结果'}) .click()]);await pending.waitFor();}
  else await p.locator('#j-idea').waitFor();assert.equal(orders.length,1);assert.equal(orders[0].seat_count,2);assert.equal(orders[0].return_entry_saved,true);
  assert.deepEqual(errors,[]);assert.deepEqual(outside,[]);await ctx.close();
 }
 // Inline confirmation in the same purchase sheet with a real five-seat quote and original
 // order. Withholding only the synthetic payment acknowledgment keeps it
 // undecided; the query must not create a second order.
 const c=await b.newContext({viewport:{width:390,height:693},hasTouch:true,isMobile:true,reducedMotion:'reduce'}),p=await c.newPage(),orders=[];
 await c.route('**/*',r=>new URL(r.request().url()).origin===origin?r.continue():r.abort());
 p.on('request',r=>{if(r.method()==='POST'&&new URL(r.url()).pathname==='/api/hope/orders')orders.push(r.postDataJSON());});
 await p.goto(origin+'/h5?mock_openid=folio-pending-matched');
 await p.locator('#j-confirm:enabled').click();await p.locator('[data-scene=friends]').click();
 await p.locator('#j-plus').click();
 assert.match(await p.locator('#btn-pay').innerText(),/25/);await p.route('**/api/hope/mock/pay-success/*',r=>r.fulfill({json:{}}));
 await p.locator('#j-show-terms').click();await p.locator('#agree-terms').check();await p.locator('#btn-pay').click();
 const pending=p.locator('#j-order[data-payment-state="UNPAID"] #pay-result');await pending.waitFor();
 await pending.getByText('付款结果还在确认中，请勿重复付款。',{exact:true}).waitFor();await pending.getByText(/送出 4 份.*¥25/).waitFor();
 await require('./hope_frozen_capture.cjs')(p);if(process.env.HOPE_VISUAL_DIR)await p.screenshot({path:process.env.HOPE_VISUAL_DIR+'/03-original-390x693.png'});
 const query=pending.getByRole('button',{name:'查询结果'});const box=await query.boundingBox();assert(box&&box.y+box.height<=693);
 await pending.locator('.j-pending-reference summary').click();const ref=await pending.getByRole('textbox',{name:'完整原单编号'}).inputValue();assert(ref.length>4);
 await pending.locator('.j-pending-reference summary').click();
 await Promise.all([p.waitForResponse(r=>r.request().method()==='GET'&&r.url().endsWith('/orders/'+ref)),query.click()]);assert.equal(orders.length,1);await c.close();
 }
 finally{await b.close();}
})().catch(e=>{console.error(e);process.exitCode=1});

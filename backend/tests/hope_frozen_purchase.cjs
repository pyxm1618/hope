'use strict';
// Real quote -> accessible selection -> real test order. The provider is always synthetic.
const assert=require('node:assert/strict');
const {chromium}=require('playwright');const origin=process.env.HOPE_BROWSER_ORIGIN;
assert.match(origin,/^http:\/\/127\.0\.0\.1:\d+$/);
(async()=>{
 const b=await chromium.launch({headless:true,executablePath:process.env.HOPE_CHROMIUM_EXECUTABLE,args:['--mute-audio']});
 try{for(const [w,h] of [[390,693],[390,844],[320,568]]){
  const ctx=await b.newContext({viewport:{width:w,height:h},deviceScaleFactor:1,isMobile:true,hasTouch:true,reducedMotion:'reduce'}),p=await ctx.newPage(),errors=[],outside=[],orders=[];
  await ctx.route('**/*',r=>{if(new URL(r.request().url()).origin!==origin){outside.push(r.request().url());return r.abort();}return r.continue();});
  p.on('pageerror',e=>errors.push(e.message));p.on('request',r=>{if(r.method()==='POST'&&new URL(r.url()).pathname==='/api/hope/orders')orders.push(r.postDataJSON());});
  const shot=async key=>{await require('./hope_frozen_capture.cjs')(p);if(process.env.HOPE_VISUAL_DIR)await p.screenshot({path:process.env.HOPE_VISUAL_DIR+'/'+key+'-'+w+'x'+h+'.png'});assert(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));};
  if(w===390&&h===693){await p.goto(origin+'/q/'+process.env.HOPE_TEST_CODE+'?mock_openid=folio-scan');const film=p.locator('#daylight[open]');await film.waitFor();assert(await film.locator('video').evaluate(v=>v.muted));await shot('01');await film.getByRole('button',{name:'跳过'}).click();await p.locator('#j-confirm:enabled').waitFor();
   await p.goto(origin+'/q/'+process.env.HOPE_TEST_CODE+'?mock_openid=folio-scan');await p.locator('#j-confirm:enabled').waitFor();assert.equal(await film.count(),0);await ctx.clearCookies();}
  await p.goto(origin+'/h5?mock_openid=folio-purchase-'+w+'x'+h);await p.locator('#view-home').waitFor();await p.goto(origin+'/h5/app?view=checkout');
  await p.locator('#j-confirm:enabled').waitFor();await shot('02');
  await p.locator('#j-confirm').tap();await p.locator('#j-order h2').waitFor();await shot('03-friend');
  assert.equal(await p.locator('#j-front').evaluate(e=>e.inert),true);
  assert.equal(orders.length,0);await p.locator('[data-scene=parents]').tap();
  assert.match(await p.locator('#j-scene-summary').innerText(),/爸妈各一份/);
  assert.match(await p.locator('#btn-pay').innerText(),/15/);await shot('03-parents');
  await p.locator('#agree-terms').check();await p.locator('#j-minus').tap();
  assert.equal(await p.locator('#agree-terms').isChecked(),false);
  assert.match(await p.locator('#j-scene-desc').innerText(),/爸爸或妈妈/);await shot('03-parents-one');
  await p.locator('[data-scene=choose]').tap();for(let i=0;i<4;i++)await p.locator('#j-plus').tap();
  assert(await p.locator('#j-plus').isDisabled());assert.match(await p.locator('#j-qty').innerText(),/5/);
  assert.equal(orders.length,0);await p.locator('#j-edit-order').tap();await p.locator('#j-confirm').tap();
  assert.match(await p.locator('#j-qty').innerText(),/5/);
  if(w===320)await p.route('**/api/hope/mock/pay-success/*',r=>r.fulfill({json:{}}));
  await p.locator('[data-scene=friend]').tap();await p.locator('#agree-terms').check();await p.locator('#btn-pay').tap();
  if(w===320){const pending=p.locator('#pay-result [data-design="43"]');await pending.waitFor();await shot('43');
   await Promise.all([p.waitForResponse(r=>r.request().method()==='GET'&&/\/orders\/HP/.test(r.url())),pending.getByRole('button',{name:'只查询原单'}) .click()]);await pending.waitFor();}
  else await p.locator('#j-idea').waitFor();assert.equal(orders.length,1);assert.equal(orders[0].seat_count,2);
  assert.deepEqual(errors,[]);assert.deepEqual(outside,[]);await ctx.close();
 }}
 finally{await b.close();}
})().catch(e=>{console.error(e);process.exitCode=1});

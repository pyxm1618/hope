'use strict';
const {chromium}=require('playwright'),assert=require('node:assert/strict');
const base=process.env.HOPE_BROWSER_ORIGIN;
assert.match(base,/^http:\/\/127\.0\.0\.1:\d+$/);
(async()=>{
  const b=await chromium.launch({executablePath:process.env.HOPE_CHROMIUM_EXECUTABLE});
  try {
    const p=await b.newPage({isMobile:true,hasTouch:true,viewport:{width:390,height:760},reducedMotion:'reduce'});
    p.setDefaultTimeout(6900);
    await p.clock.setFixedTime(new Date(process.env.HOPE_BROWSER_NOW));
    await p.route('**/*',r=>new URL(r.request().url()).origin===base?r.continue():r.abort());
    const scan=()=>p.goto(base+'/q/PREOPEN_SALE?mock_openid=preopen-buyer');
    const get=path=>p.evaluate(async u=>(await fetch('/api/hope/'+u)).json(),path);
    await scan();
    await p.locator('#j-confirm:enabled').waitFor();
    const q=await get('checkout/quote');
    assert.equal(q.gift_only,false);assert.equal(q.promo_status,'VALID');
    assert.equal(q.entry_source,'DIRECT_SCAN');assert.equal(q.has_records,true);
    assert.equal((await get('orders/mine')).items.length,2);
    await p.locator('#j-confirm').click();await p.locator('#j-show-terms').click();
    await p.locator('#agree-terms').check();await p.locator('#btn-pay').click();
    await p.locator('#j-idea').waitFor();
    await scan();await p.locator('.wish-book').waitFor();
    assert.equal((await get('checkout/quote')).gift_only,true);
    assert.equal((await get('orders/mine')).items.length,3);
  } finally {await b.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});

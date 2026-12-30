'use strict';
// Loopback checkout, with an older quote and a cancelling bridge as transport fixtures.
const {chromium}=require('playwright'),assert=require('node:assert/strict');
const {HOPE_BROWSER_ORIGIN:origin,ORIGINAL_INTENT:intent,ORIGINAL_ORDER:order}=process.env;
assert.match(origin,/^http:\/\/127\.0\.0\.1:\d+$/);
(async()=>{
 const browser=await chromium.launch({executablePath:process.env.HOPE_CHROMIUM_EXECUTABLE});
 try{
  const page=await browser.newPage({viewport:{width:375,height:760},isMobile:true,hasTouch:true,reducedMotion:'reduce'});
  page.setDefaultTimeout(7000);
  const errors=[],posts=[];
  const button=name=>page.getByRole('button',{name,exact:true});
  page.on('pageerror',error=>errors.push(error.message));
  page.on('request',r=>{if(r.method()==='POST'&&r.url().endsWith('/orders'))posts.push(r.url());});
  await page.route('**/*',r=>new URL(r.request().url()).origin===origin?r.continue():r.abort());
  await page.goto(origin+'/h5?mock_openid=stale-quote-buyer');
  await page.locator('#j-confirm:enabled').waitFor();
  await page.route('**/api/hope/checkout/quote',async r=>{
    const quote=await (await r.fetch()).json();
    await r.fulfill({json:{...quote,after_sales_terms_version:'HOPE_AFTERSALES_V4_2026'}});
  },{times:1});
  await page.goto(origin+'/h5/app?view=checkout');
  await page.locator('#pay-result').getByText(/刷新整个页面/).waitFor();
  const reload=page.waitForEvent('domcontentloaded');
  await button('刷新页面').tap();await reload;
  await page.locator('#j-confirm:enabled').tap();await page.locator('#j-show-terms').tap();
  await page.locator('#agree-terms').check();
  await page.locator('#purchase-full .legal-copy').evaluate(node=>node.remove());
  await page.locator('#btn-pay').tap();
  await button('刷新页面').waitFor();
  assert.deepEqual(posts,[]);

  for(const path of ['/api/hope/session','/api/hope/orders/'+order]){
    await page.route(origin+path,async r=>{
      const response=await r.fetch();assert(response.ok());
      await r.fulfill({json:{...await response.json(),mock:false}});
    });
  }
  await page.goto(origin+'/h5?mock_openid=prior-terms-buyer');
  await button('查原单').waitFor();
  await page.evaluate(async intent=>{
    const session=await (await fetch('/api/hope/session')).json();
    sessionStorage.setItem('hope_checkout_'+session.appid+':'+session.user_id,JSON.stringify({intent}));
    window.calls=0;
    window.WeixinJSBridge={invoke(name,params,done){window.calls++;done({err_msg:'get_brand_wcpay_request:cancel'});}};
  },intent);
  // An outstanding payment must be recovered from the archive, without starting a new checkout.
  assert.equal(await button('首页').count(),0);
  assert.equal(await button('再许愿').count(),0);
  await button('查原单').tap();
  for(let attempt=0;attempt<2;attempt++){
    await button('核对原单').waitFor();
    assert.equal(await page.evaluate(()=>window.calls),attempt);
    await button('核对原单').tap();await page.locator('#sheet-submit').tap();
    await page.locator('#entry-original').waitFor();
    assert.equal(await page.locator('#entry-limits,#entry-refunds').count(),0);
    assert.match(await page.locator('#refund-summary').textContent(),/按原单约定/);
    assert((await page.locator('#entry-original').innerText()).includes(order.slice(-4)));
    assert.match(await page.locator('#entry-original').innerText(),/沿用原协议/);
    assert.match(await page.locator('#entry-window').innerText(),/30 天.*7 天/);
    assert(!await page.locator('#agree-terms').isChecked());
    await page.locator('#j-service').tap();
    const edition=process.env.ORIGINAL_EDITION;
    await page.locator('#original-rules a[href="/h5/legal/purchase-'+edition+'"]').tap();
    const copy=page.locator('dialog.legal-reader[open] .legal-copy');
    await copy.waitFor();
    assert.equal(await copy.getAttribute('data-edition'),'HOPE_AFTERSALES_'+edition.toUpperCase()+'_2026');
    await page.locator('dialog.legal-reader[open] .j-close').tap();
    assert(await page.locator('#purchase-full').isHidden());
    await page.locator('#j-terms .j-close').tap();
    await page.locator('#agree-terms').check();await page.locator('#btn-pay').tap();
    await page.waitForFunction(expected=>window.calls===expected,attempt+1);
    await button('核对原单').and(page.locator(':enabled')).waitFor();
  }
  await button('核对原单').waitFor();
  assert.equal(await page.evaluate(()=>window.calls),2);
  assert.deepEqual(posts,[]);assert.deepEqual(errors,[]);
 }finally{await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});

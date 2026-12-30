'use strict';
const assert=require('node:assert/strict');
const {chromium}=require('playwright');
const {HOPE_BROWSER_ORIGIN:origin,HOPE_LEGACY_INVITE:invite,HOPE_LEGAL_SHOTS:shots}=process.env;
assert.match(origin,/^http:\/\/127\.0\.0\.1:\d+$/);
(async()=>{
  const browser=await chromium.launch({executablePath:process.env.HOPE_CHROMIUM_EXECUTABLE});
  try{
    const page=await browser.newPage({viewport:{width:320,height:568},isMobile:true,hasTouch:true,reducedMotion:'reduce'});
    page.setDefaultTimeout(6500);
    const errors=[],writes=[];
    page.on('pageerror',e=>errors.push(e.message));
    page.on('request',r=>{
      const path=new URL(r.url()).pathname;
      if(r.method()==='POST'&&(/\/claim$/.test(path)||path==='/api/hope/orders'))writes.push(path);
    });
    await page.route('**/*',r=>new URL(r.request().url()).origin===origin?r.continue():r.abort());
    const reader=page.locator('dialog.legal-reader[open]');
    const saved=page.locator('#agree-terms');
    async function checkCheckout(){
      assert(await page.locator('#j-review[open]').isVisible());
      assert(await saved.isChecked());
      assert(await page.locator('#btn-pay').isEnabled());
    }
    // Back traverses only one reader at a time, with or without an earlier in-app view.
    for(const direct of [false,true]){
      if(direct)await page.goto(origin+'/h5/app?view=checkout');
      else{
        await page.goto(origin+'/h5?mock_openid=reader-checkout');
        await page.locator('#j-confirm:enabled').waitFor();
      }
      await page.locator('#j-confirm:enabled').tap();
      await page.locator('#j-show-terms').tap();
      await saved.check();
      const privacy=page.locator('#j-review [href="/h5/privacy"]');
      await privacy.tap();
      await reader.locator('.legal-copy').waitFor();
      await reader.locator('[data-legal]').tap();
      await reader.nth(1).locator('.legal-copy[data-edition="operator"]').waitFor();
      await page.goBack();
      await reader.nth(1).waitFor({state:'detached'});
      assert.equal(await reader.locator('h2').innerText(),'隐私政策');
      await page.goBack();
      await reader.waitFor({state:'detached'});
      await checkCheckout();
      assert(await privacy.evaluate(el=>el===document.activeElement));

      await page.locator('#j-service').tap();
      await page.locator('#j-terms [href="/h5/privacy"]').tap();
      await reader.locator('.legal-copy').waitFor();
      await page.goBack();
      await reader.waitFor({state:'detached'});
      assert(await page.locator('#j-terms[open]').isVisible());
      await page.goBack();
      await page.locator('#j-terms').waitFor({state:'hidden'});
      await checkCheckout();
    }

    // A direct landing has no in-app parent. Back must still keep the invitation.
    await page.goto(origin+'/h5/c/'+encodeURIComponent(invite)+'?mock_openid=reader-friend');
    const notice=page.locator('#invite-detail .claim-legal');
    await notice.waitFor();
    assert.match(await notice.innerText(),/全员共用 72 小时[\s\S]*7 天的规则不适用/);
    assert(await notice.locator('[href="/h5/legal/purchase-v6"]').isVisible());
    const claim=page.getByRole('button',{name:'立即领取'});
    for(const [width,height] of [[320,568],[390,844]]){
      await page.setViewportSize({width,height});
      await page.evaluate(()=>document.fonts.ready);
      assert(await claim.evaluate(el=>el.getBoundingClientRect().bottom<=innerHeight));
      assert(await notice.evaluate(el=>el.scrollWidth<=innerWidth));
      if(shots)await page.screenshot({path:shots+'/invite-v3-'+width+'.png'});
    }
    await notice.locator('[href="/h5/legal/purchase-v3"]').tap();
    await reader.locator('.legal-copy').waitFor();
    assert.match(await reader.innerText(),/全员共用 72 小时/);
    await page.goBack();
    await reader.waitFor({state:'detached'});
    assert(await claim.isEnabled());

    // Fail just the enhancement script, then use the real archive, order and dashboard.
    let failures=0;
    await page.route('**/legal.js',r=>{failures++;return r.abort();});
    await page.goto(origin+'/h5?mock_openid=reader-buyer');
    await page.locator('#view-home .wish-book').waitFor();
    assert.equal(await page.locator('#view-home [href="/h5/privacy"],.wish-index').count(),0);
    await page.getByRole('button',{name:'订单',exact:true}).tap();
    await page.locator('.j-purchase-detail').first().tap();
    await page.locator('.j-customer-order').waitFor();
    assert.equal(await page.locator('.j-customer-order .legal-row,.j-customer-order [data-legal]').count(),0);
    const orders=await (await page.request.get(origin+'/api/hope/orders/mine')).json();
    assert.equal(orders.items[0].purchase_edition,'purchase-v3');
    await page.goto(origin+'/h5/legal/'+orders.items[0].purchase_edition);
    await page.locator('body.legal-public').waitFor();
    assert.match(await page.locator('article').innerText(),/全员共用 72 小时/);
    await page.goto(origin+'/vendor?mock_openid=reader-vendor');
    await page.locator('.workspace [href="/h5/legal/vendor-v2"]').waitFor();
    await page.getByRole('button',{name:'查看推广订单'}).tap();
    await page.locator('[data-j-page="35"]').waitFor();
    assert.equal(failures,2);
    assert.deepEqual(errors,[]);
    assert.deepEqual(writes,[]);
  }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});

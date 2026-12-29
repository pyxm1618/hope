'use strict';
const assert=require('node:assert/strict');
const {chromium}=require('playwright');
const {HOPE_BROWSER_ORIGIN:origin,HOPE_LEGAL_SHOTS:shots}=process.env;
assert.match(origin,/^http:\/\/127\.0\.0\.1:\d+$/);
(async()=>{
 const browser=await chromium.launch({executablePath:process.env.HOPE_CHROMIUM_EXECUTABLE});
 try{
 for(const [width,height] of [[320,568],[390,844],[430,932]]){
  const page=await browser.newPage({viewport:{width,height},isMobile:true,hasTouch:true,reducedMotion:'reduce'});
  const errors=[],orders=[];
  page.setDefaultTimeout(6500);
  page.on('pageerror',e=>errors.push(e.message));
  page.on('request',r=>{if(r.method()==='POST'&&r.url().endsWith('/orders'))orders.push(r)});
  await page.route('**/*',r=>new URL(r.request().url()).origin===origin?r.continue():r.abort());
  const snap=async label=>{
    await page.evaluate(()=>document.fonts.ready);
    if(shots)await page.screenshot({path:shots+'/'+label+'-'+width+'.png'});
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
  };
  async function read(link,title,fragment){
    await link.tap();
    const reader=page.locator('dialog.legal-reader[open]').last();
    await reader.locator('.legal-copy').waitFor();
    assert.equal(await reader.locator('h2').innerText(),title);
    assert((await reader.innerText()).includes(fragment));
    await snap(title);
    assert(await reader.locator('.j-terms-body').evaluate(el=>{
      el.scrollTop=el.scrollHeight;
      return el.scrollWidth<=el.clientWidth+1 && el.scrollHeight-el.scrollTop<=el.clientHeight+1;
    }));
    await reader.locator('.j-close').tap();
    assert(await link.evaluate(e=>document.activeElement===e));
  }
  await page.goto(origin+'/h5/privacy');
  await snap('public');
  await page.goto(origin+'/h5?mock_openid=terms-browser-'+width);
  await page.locator('.fa-records').waitFor();
  await page.locator('details.j-privacy summary').tap();
  await snap('history');
  await read(page.locator('.j-privacy [href="/h5/privacy"]'),'隐私政策','接收方');
  await page.goto(origin+'/h5/app?view=checkout');
  await page.locator('#j-confirm:enabled').waitFor();
  await snap('front');
  await read(page.locator('#j-front [href="/h5/legal/operator"]'),'主体信息','西关路');
  async function checkLinks(selector){
    const row=page.locator(selector);
    await page.evaluate(()=>document.fonts.ready);
    assert.deepEqual(await row.locator('.folio-legal').allTextContents(),['用户协议','隐私政策']);
    const metrics=await row.evaluate(el=>[...el.children].map(item=>{
      const style=getComputedStyle(item),box=item.getBoundingClientRect();
      const range=document.createRange();range.selectNodeContents(item);
      const ink=range.getBoundingClientRect();
      return {top:ink.top,bottom:ink.bottom,hit:box.height,
        font:style.fontFamily+' '+style.fontSize+' '+style.fontWeight+' '+style.lineHeight,
        line:style.textDecorationLine+' '+style.textUnderlineOffset,color:style.color};
    }));
    for(const m of metrics){
      assert(Math.abs(m.top-metrics[0].top)<0.5&&Math.abs(m.bottom-metrics[0].bottom)<0.5,JSON.stringify(metrics));
      assert(m.hit>=44);
    }
    assert.deepEqual(metrics.at(-3),metrics.at(-1));
    assert.match(metrics.at(-1).line,/underline/);
  }
  await page.locator('#j-confirm').tap();
  await checkLinks('#j-order .j-legal-line');
  await snap('selection');
  await page.locator('#purchase-rules').tap();
  assert.equal(await page.locator('#j-terms-title').innerText(),'用户协议');
  await page.locator('#j-terms .j-close').tap();
  await page.locator('#j-show-terms').tap();
  await checkLinks('#j-review .j-agreement');
  assert(await page.locator('#j-order .j-legal-line').isHidden());
  const saved=page.locator('#agree-terms');
  await saved.check();
  const payment=page.locator('#btn-pay');
  await snap('payment');
  assert(await payment.evaluate(el=>el.getBoundingClientRect().bottom<=innerHeight));
  assert.match(await payment.innerText(),/同意并支付/);
  await read(page.locator('#j-review [href="/h5/privacy"]'),'隐私政策','撤回同意');
  assert(await saved.isChecked()&&await payment.isEnabled());
  await page.locator('#j-service').tap();
  await snap('purchase');
  await page.locator('#purchase-full summary').tap();
  const full=page.locator('#purchase-full');
  assert((await full.innerText()).includes('十五、违约与争议'));
  await read(full.locator('[data-legal]'),'主体信息','经营地址');
  assert(await full.evaluate(d=>d.open));
  await page.locator('#j-terms .j-close').tap();
  assert(await saved.isChecked()&&await payment.isEnabled());
  assert.equal(orders.length,0);
  assert.deepEqual(errors,[]);
  await page.close();
 }
 }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});

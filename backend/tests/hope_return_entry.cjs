'use strict';
const {chromium}=require('playwright');
const assert=require('node:assert/strict');
const origin=process.env.HOPE_BROWSER_ORIGIN;
assert.match(origin,/^http:\/\/127\.0\.0\.1:\d+$/);

(async()=>{
  const browser=await chromium.launch({headless:true,executablePath:process.env.HOPE_CHROMIUM_EXECUTABLE});
  let orders=0,turns=0;
  const errors=[];
  async function enter(){
    const p=await browser.newPage({viewport:{width:390,height:693},isMobile:true,hasTouch:true,reducedMotion:'reduce'});
    p.setDefaultTimeout(7500);
    await p.route('**/*',route=>new URL(route.request().url()).origin===origin?route.continue():route.abort());
    p.on('pageerror',e=>errors.push(e.message));
    p.on('request',r=>{
      if(r.method()!=='POST')return;
      if(r.url().endsWith('/orders'))orders++;
      if(r.url().endsWith('/ai/turn'))turns++;
    });
    await p.goto(origin+'/h5?mock_openid=return-entry-visitor');
    await p.locator('.fa-records').waitFor();
    return p;
  }
  const button=(p,name)=>p.getByRole('button',{name,exact:true});
  try{
    let p=await enter();
    await button(p,'去许愿').click();
    await p.locator('#j-confirm:enabled').click();
    await p.route('**/api/hope/cards/qr.png?kind=return_entry',r=>r.abort(),{times:1});
    await p.locator('#j-show-terms').click();
    await p.locator('#entry-retry').waitFor();
    assert(await p.locator('#agree-terms').isDisabled());
    assert(await p.locator('#btn-pay').isDisabled());
    await p.locator('#entry-retry').click();
    await p.locator('#agree-terms').check();
    await p.locator('#entry-back').click();
    assert.equal(orders,0);
    await p.locator('#j-show-terms').click();
    assert(!await p.locator('#agree-terms').isChecked());
    await p.locator('#agree-terms').check();
    await p.route('**/api/hope/mock/pay-success/*',r=>r.abort(),{times:1});
    await p.locator('#btn-pay').click();
    await p.locator('#pay-result').waitFor();
    await p.close();
    p=await enter();
    assert.equal(await button(p,'去许愿').count(),0);
    await button(p,'查原单').click();
    await button(p,'核对原单').click();
    await p.locator('#sheet-submit').click();
    await p.locator('#j-review[open]').waitFor();
    assert(await p.locator('#btn-pay').isDisabled());
    await p.locator('#agree-terms').check();
    await p.locator('#btn-pay').click();
    const opening='我想多陪家人吃饭，就这么写';
    await p.locator('#j-idea').fill(opening);
    await p.locator('#j-unsaved').filter({hasText:'已保存'}).waitFor();
    assert.equal(turns,0);
    await p.close();
    p=await enter();
    for(const width of [320,375,390,430]){
      await p.setViewportSize({width,height:650});
      assert(await p.locator('.fa-records').evaluate(x=>x.scrollWidth===x.clientWidth));
    }
    await button(p,'继续写').click();
    assert.equal(await p.locator('#j-idea').inputValue(),opening);
    await button(p,'帮我理一理').click();
    await p.getByRole('button',{name:'确认许愿',exact:true}).waitFor();
    assert.equal(await p.locator('#j-navigation,#mock-mark').count(),0);
    await button(p,'确认许愿').click();
    const wish='每周五和爸妈吃顿饭。';
    await p.route('**/seats/*/draft',async r=>{
      if(r.request().method()!=='PUT')return r.continue();
      assert((await r.fetch()).ok());
      await r.abort();
    });
    await p.locator('#j-wish').fill(wish);
    await p.locator('#j-unsaved').filter({hasText:'已保存'}).waitFor();
    await p.close();
    p=await enter();
    await button(p,'继续写').click();
    assert.equal(await p.locator('#j-wish').inputValue(),wish);
    await p.close();
    p=await enter();
    await button(p,'送礼物给朋友').click();
    await p.locator('#sent-heading .ff-main').click();
    await p.locator('#sheet-fields textarea').fill('愿你勇敢做自己。');
    await p.locator('#sheet-submit').click();
    await p.locator('.hg-from textarea').fill('阿月');
    await p.locator('#sheet-submit').click();
    assert(await p.locator('.hg-who.hg-focus input').evaluate(el=>el===document.activeElement));
    assert(await p.locator('.hg-error').isVisible());
    await p.locator('.hg-who input').fill('小星');
    await p.locator('#sheet-submit').click();
    await p.locator('#input-sheet[data-design="20"]').waitFor();
    await p.close();
    p=await enter();
    await button(p,'送礼物给朋友').click();
    await p.locator('#sent-heading .ff-main').click();
    assert.equal(await p.locator('#sheet-fields textarea').inputValue(),'愿你勇敢做自己。');
    await p.locator('#sheet-submit').click();
    assert.equal(await p.locator('.hg-who input').inputValue(),'小星');
    assert.equal(await p.locator('.hg-from textarea').inputValue(),'阿月');
    assert.equal(orders,1);
    assert.equal(turns,1);
    assert.deepEqual(errors,[]);
  }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});

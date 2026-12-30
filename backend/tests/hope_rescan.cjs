'use strict';
const {chromium}=require('playwright'),assert=require('node:assert/strict');
const {HOPE_BROWSER_ORIGIN:base,HOPE_BROWSER_NOW:now,PHASE:phase,HOPE_VISUAL_DIR:shots}=process.env;
assert.match(base,/^http:\/\/127\.0\.0\.1:\d+$/);
(async()=>{
 const browser=await chromium.launch({headless:true,executablePath:process.env.HOPE_CHROMIUM_EXECUTABLE,args:['--mute-audio']});
 try{
  const p=await browser.newPage({viewport:{width:390,height:720},isMobile:true,hasTouch:true,reducedMotion:'reduce'});
  p.setDefaultTimeout(7500);await p.clock.setFixedTime(new Date(now));
  await p.route('**/*',r=>new URL(r.request().url()).origin===base?r.continue():r.abort());
  const errors=[],writes=[],quotes=[];
  p.on('pageerror',e=>errors.push(e.name));
  p.on('request',r=>{
    const path=new URL(r.url()).pathname;
    if(path==='/api/hope/checkout/quote')quotes.push(path);
    if(r.method()==='POST'&&(path==='/api/hope/orders'||path.includes('/mock/pay-success/')))writes.push(r.method());
  });
  const scan='/q/RESCAN_FIRST_001?mock_openid=buyer-rescan',other='/q/RESCAN_SECOND_02?mock_openid=buyer-rescan';
  const go=path=>p.goto(base+path),tap=s=>p.locator(s).first().tap(),wait=s=>p.locator(s).first().waitFor();
  const button=name=>p.getByRole('button',{name,exact:true}).first().tap();
  async function shot(name){
    if(!shots)return;
    await p.evaluate(()=>document.fonts.ready);await p.waitForTimeout(300);
    await p.screenshot({path:shots+'/scan-'+name+'.png'});
  }
  async function recover(path,state){
   const count=quotes.length,created=writes.length;
   await go(path);await wait('.wish-leaf[data-state="'+state+'"]');
   assert.equal(await p.locator('#j-front:visible,#daylight[open],#j-review[open],#btn-pay:visible').count(),0);
   assert.equal(quotes.length,count);assert.equal(writes.length,created);
  }
  if(phase==='buy'||phase==='pending'){
    await go(scan);await tap('#daylight-play');await tap('#daylight-skip');await wait('#j-confirm:enabled');
    assert.equal(await p.locator('#j-confirm').innerText(),'开始许愿');
    await go(scan);await wait('#j-confirm:enabled');assert(!await p.locator('#daylight').isVisible());
    await tap('#j-confirm');await tap('#j-show-terms');await p.locator('#agree-terms').check();
    if(phase==='pending')await p.route('**/api/hope/mock/pay-success/*',r=>r.abort());
    await tap('#btn-pay');
    if(phase==='pending'){
      await wait('#pay-result');await go(scan);await wait('.j-customer-order');
      assert(!await p.locator('#j-front').isVisible());await shot('pending');
      await tap('.j-customer-order .ui-back');await wait('.purchases .j-purchase-detail');
      assert.equal(await p.getByRole('button',{name:'去许愿',exact:true}).count(),0);
      await tap('.purchases .j-purchase-detail');
      await button('查原单');await wait('#pay-result');assert.equal(writes.length,2);
    }else{
      await p.fill('#j-idea','一起看日出');await p.locator('#j-unsaved[data-saved=true]').waitFor({state:'attached'});
      await recover(scan,'writing');await shot('paid');await button('继续写');await wait('#j-idea');
      assert.equal(await p.inputValue('#j-idea'),'一起看日出');
      await recover('/h5?mock_openid=buyer-rescan','writing');
      await recover(scan,'writing'); // Duplicate warnings apply to this seller, not the public return link.
      await button('再送礼');await wait('#j-show-terms:enabled');
      assert.equal(await p.locator('#j-front:visible,#tier-list:visible,#confirm-dup:visible').count(),0);
      assert.equal(await p.locator('#j-qty').innerText(),'送出 1 份');
      await shot('again');await tap('#j-edit-order');await wait('.wish-leaf');
      assert.equal(await p.locator('#hope-tabs').count(),0);
      await button('再送礼');await wait('#j-show-terms:enabled');await tap('#j-edit-order');await wait('.wish-leaf');
      await recover(scan,'writing');assert.equal(writes.length,2);
      await p.route('**/api/hope/wishes/mine?*',r=>r.fulfill({status:503,json:{detail:'暂时无法读取愿望'}}),{times:1});
      await go(scan);await wait('#page-feedback');assert.equal(await p.locator('#j-front:visible,#hope-tabs:visible').count(),0);
      await tap('#page-retry');await wait('.wish-leaf');assert.equal(writes.length,2);
    }
  }else if(phase==='closed'){
    await go('/h5?mock_openid=buyer-rescan');
    await wait('.purchases .j-order-number');
    assert.equal(await p.locator('.purchases .j-payment-status').innerText(),'已关闭');
    const shop=p.getByRole('button',{name:'去许愿',exact:true});
    await shop.waitFor();await shot('closed');
    await tap('.purchases .j-purchase-detail');await tap('.j-customer-order .ui-back');
    await shop.waitFor();assert.equal(quotes.length,0);
    await shop.tap();await wait('#j-confirm:enabled');
    assert.equal(await p.locator('#j-confirm').innerText(),'开始许愿');
    assert.equal(await p.locator('#daylight[open],#j-review[open]').count(),0);
    await tap('#j-confirm');await wait('#j-show-terms');
    assert.equal(writes.length,0);
  }else if(phase==='repurchase'){
    await recover(scan,'writing');
    await button('再送礼');await wait('#j-show-terms:enabled');
    assert.doesNotMatch(await p.locator('body').innerText(),/想和谁一起许愿|开始写我的愿望|另买一份/);
    assert.equal(await p.locator('#j-order input[type=number],#tier-list:visible').count(),0);
    assert.match(await p.locator('#j-show-terms').textContent(),/¥5$/);
    const count=Number(process.env.GIFT_COUNT);
    for(let i=1;i<count;i++)await tap('#j-plus');
    await shot('gifts-'+count);
    await tap('#j-show-terms');await p.locator('#agree-terms').check();
    assert.equal(await p.locator('#entry-price').innerText(),String(count*5));
    assert.equal(writes.length,0);
    await tap('#entry-back');await tap('#j-show-terms');
    assert(!await p.locator('#agree-terms').isChecked());
    await p.locator('#agree-terms').check();await shot('gift-pay-'+count);
    await tap('#btn-pay');await wait('#sent-heading .ff-main');assert.equal(writes.length,2);
    assert.equal(await p.locator('#j-idea:visible,#pay-result:visible,#input-sheet[open]').count(),0);
    assert.equal(await p.locator('#sent-heading h2 b').innerText(),String(count+1));await shot('gift-sent-'+count);
    await recover(scan,'writing');assert.equal(await p.locator('.wish-leaf').count(),2);
    assert.equal(await p.locator('.wish-leaf[data-state=writing]').count(),1);await shot('multiple');
    await button('订单');await wait('.purchases .j-order-number');
    assert.deepEqual(await p.locator('.receipt-heading strong').allInnerTexts(),['¥'+(count*5),'¥10']);
    const ids=await p.locator('.j-order-number').allInnerTexts();
    assert.equal(new Set(ids).size,2);await shot('gift-orders-'+count);
    await tap('.j-purchase-detail');await wait('.j-customer-order');
    assert.equal(await p.locator('.j-customer-order .j-order-number').innerText(),ids[0]);
    assert.doesNotMatch(await p.locator('.j-customer-order').innerText(),/含本人/);
    await button('赠送给好友');await wait('#sent-heading .ff-main');
    assert.equal(await p.locator('#sent-heading h2 b').innerText(),String(count+1));
    await recover(scan,'writing');
    assert.deepEqual(await p.locator('.wish-leaf footer p b').allInnerTexts(),[String(count+1),String(count+1)]);
    await button('继续写');await wait('#j-idea');
    assert.equal(await p.inputValue('#j-idea'),'一起看日出');assert.equal(writes.length,2);
    assert((await p.locator('.folio-gift-link').innerText()).includes('还有 '+(count+1)+' 份'));
    await tap('.folio-gift-link');await tap('#sent-heading .ff-main');
    await p.locator('#sheet-fields textarea').fill('愿你天天开心');await tap('#sheet-submit');
    await p.locator('#sheet-fields input').first().fill('小雨');
    await p.locator('#sheet-fields .hg-from textarea').fill('阿森');await tap('#sheet-submit');await tap('#sheet-submit');
    await wait('#btn-copy-card');await tap('#btn-close-card');
    assert.equal(await p.locator('#sent-heading h2 b').innerText(),String(count));await shot('gift-balance-'+count);
    await recover(scan,'writing');
    assert.deepEqual(await p.locator('.wish-leaf footer p b').allInnerTexts(),[String(count),String(count)]);
  }else if(phase==='friend'){
    await go('/h5/c/'+process.env.INVITE+'?mock_openid=recipient-rescan');
    await button('立即领取');await wait('#j-idea');
    await recover('/q/RESCAN_FIRST_001?mock_openid=recipient-rescan','writing');
    assert.deepEqual(await p.locator('.wish-leaf footer button').allInnerTexts(),['继续写']);
    await shot('recipient');assert.equal(writes.length,0);
  }else if(phase==='later'){
    await recover(scan,'writing');await recover(other,'writing');
    await button('继续写');await wait('#j-idea');assert.equal(await p.inputValue('#j-idea'),'一起看日出');
    await p.fill('#j-idea','一起看日出，就这么写');await tap('[data-j-act=ask]');await tap('[data-j-act=hand]');await wait('#j-wish');await p.fill('#j-wish','一起看日出');
    await tap('[data-j-act=seal]');await tap('#sheet-submit');await wait('#j-studio-screen[data-design="15"]');
    await recover(scan,'sealed');await shot('sealed');assert.equal(writes.length,0);
  }else if(phase==='anniversary'){
    await recover(scan,'ready');await shot('ready');await button('打开');await button('打开我的愿望');await wait('.wish-original');
    assert.equal(await p.locator('.wish-original').textContent(),'一起看日出');
    await recover(scan,'opened');await shot('opened');await button('打开');await wait('.wish-original');assert.equal(writes.length,0);
  }else throw Error('unknown phase');
  assert.deepEqual(errors,[]);
 }finally{await browser.close()}
})().catch(e=>{console.error(e.message.split('\n').slice(0,3).join(' '),e.stack.split('\n').filter(l=>l.includes('.cjs:')).slice(-2));process.exitCode=1});

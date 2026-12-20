// Real Chromium + local FastAPI/PostgreSQL, synthetic WeChat/AI; never visits external sites.
const assert = require('node:assert/strict');
const { chromium } = require('playwright');

const origin = process.env.HOPE_BROWSER_ORIGIN;
assert.match(origin, /^http:\/\/127\.0\.0\.1:\d+$/);
const get = (p, id) => p.locator('#' + id);
const text = (p, txt) => p.getByRole('button', { name: txt, exact: true });
const nav = (p, name) => p.locator('nav [data-nav="' + name + '"]');
const match = (url, suffix) => new URL(url).pathname.endsWith(suffix);
const posted = (page, suffix) => page.waitForResponse(r => r.request().method() === 'POST' && match(r.url(),suffix));
// Exercise the actual bottom-sheet form, including focus, accessible labels and touch.
async function sheet(page,values,confirm=true){
  const dlg=page.locator('#input-sheet');await dlg.waitFor();
  for(const [n,value] of values.entries())await dlg.locator('input,textarea').nth(n).fill(value);
  const note=await dlg.innerText();await dlg.locator(confirm?'#sheet-submit':'#sheet-cancel').tap();
  return note;
}
const open = async (page, target, identity) => {
  const u = new URL(target, origin);
  assert.equal(u.origin, origin);
  u.searchParams.set('mock_openid',identity);
  const response = await page.goto(u.href);
  assert.ok(response.ok(), 'H5 OAuth/mock navigation must complete');
  assert.match(response.headers()['content-security-policy'] || '', /connect-src 'self'/);
  assert.deepEqual(await page.locator('script[src]').evaluateAll(scripts =>
    scripts.map(script => new URL(script.src).origin).filter(source => source !== location.origin)), []);
};

async function main() {
  const browser = await chromium.launch({
    ...(process.env.HOPE_CHROMIUM_EXECUTABLE ? {executablePath:process.env.HOPE_CHROMIUM_EXECUTABLE} : {}),
    headless:true, args:['--disable-dev-shm-usage'],
  });
  console.log('Chromium', browser.version());
  const failures = [], external = [];
  try {
    const context = async () => {
      const c = await browser.newContext({viewport:{width:320,height:693},isMobile:true,hasTouch:true,deviceScaleFactor:2});
      c.on('request', req => {
        if (new URL(req.url()).origin !== origin) external.push(req.url());
      });
      await c.route('**/*', r => new URL(r.request().url()).origin === origin ? r.continue() : r.abort());
      const page = await c.newPage();await page.clock.setFixedTime(new Date(process.env.HOPE_BROWSER_NOW));
      page.setDefaultTimeout(9000);
      page.on('pageerror', error => failures.push(error.message));
      return page;
    };
    const buyer = await context();
    await buyer.addInitScript(() => {
      Object.defineProperty(HTMLDialogElement.prototype,'showModal',{value:undefined});
      Object.defineProperty(window, 'sessionStorage', {get(){throw new DOMException('Blocked for smoke test','SecurityError');}});
    });
    await open(buyer,'/h5','browser-buyer');
    await get(buyer,'view-home').waitFor();
    await nav(buyer,'checkout').tap();
    await buyer.getByText('共 6 人', {exact:true}).click();
    await get(buyer,'agree-terms').check();

    let checkoutCount = 0;
    const dropFirstCheckoutResponse = async route => {
      if (route.request().method() !== 'POST') return route.fallback();
      checkoutCount++;
      const committed = await route.fetch();
      assert.ok(committed.ok(), 'first real synthetic order must commit');
      await route.abort('failed');
    };
    const checkoutURL = '**/api/hope/orders';
    await buyer.route(checkoutURL,dropFirstCheckoutResponse);
    await get(buyer,'btn-pay').click();
    await buyer.waitForFunction(() => !document.getElementById('btn-pay').disabled);
    assert.equal(checkoutCount,1);
    await buyer.unroute(checkoutURL,dropFirstCheckoutResponse);
    const recovery = buyer.waitForResponse(r => new URL(r.url()).pathname.includes('/api/hope/checkout/intents/'));
    const order = posted(buyer,'/api/hope/orders');
    await get(buyer,'btn-pay').click();
    assert.ok((await recovery).ok());
    const sale = await order;
    assert.ok(sale.ok());
    const saleData = await sale.json();
    assert.equal(saleData.seat_count,6);
    assert.equal(saleData.amount_fen,3000);
    await buyer.getByText(/支付成功！填写截止/).waitFor();
    await nav(buyer,'orders').click();
    await get(buyer,'orders-list').getByText(saleData.out_trade_no,{exact:true}).waitFor();
    assert.equal(await get(buyer,'orders-list').locator('.subcard').count(),1);
    await nav(buyer,'home').click();

    const names=['测试甲','测试乙','测试丙','测试丁','测试戊'];
    const guests=[];
    for (const [index,name] of names.entries()) {
      if (index > 0) await nav(buyer,'home').click();
      await text(buyer,'我送出的愿望').click();
      const inviteButton = text(buyer,'请你写（发邀请+夹便笺）').first();
      const prompts = ['测试买家',name,''];

      const invite = posted(buyer,'/invite');
      await inviteButton.click();
      await sheet(buyer,prompts);
      const issued=await invite;
      assert.ok(issued.ok());
      const {share_url: url} = await issued.json();
      await get(buyer,'share-card-modal').waitFor();
      await get(buyer,'btn-close-card').click();

      const guest=await context();
      guests.push(guest);
      await open(guest,url,'browser-guest-'+index);
      await get(guest,'btn-unbox-skip').click();

      const claim=posted(guest,'/claim');
      await text(guest,'确认领取这份愿望名额（免费）').click();
      await sheet(guest,[name]);
      assert.ok((await claim).ok());
      await get(guest,'btn-save-draft').waitFor();
    }

    await nav(buyer,'home').click();
    // One writer keeps the exact sentence without sending any text to a model.
    const [manual, exploring] = guests;
    const ownWords='希望现在这样的日子能久一点。';
    let guideCalls=0;
    manual.on('request',r=>{if(match(r.url(),'/ai/turn'))guideCalls++;});
    await get(manual,'btn-ai-starter').click();
    await get(manual,'ai-input').fill(ownWords);
    await get(manual,'btn-ai-own').click();
    assert.equal(await get(manual,'draft-text').inputValue(),ownWords);
    const manualSave=manual.waitForResponse(r=>r.request().method()==='PUT' && match(r.url(),'/draft'));
    await get(manual,'btn-save-draft').click();
    assert.ok((await manualSave).ok());
    assert.equal(guideCalls,0);

    // A first draft is reversible. Cancellation, navigation and a real topic reset
    // must neither auto-seal nor leave the old phrases in the page.
    const firstIdea='先把每个周末留出来';
    await get(exploring,'ai-input').fill(firstIdea);
    await get(exploring,'btn-ai-finish').click();
    await get(exploring,'btn-ai-revise').waitFor();
    await get(exploring,'btn-ai-restart').click();
    await sheet(exploring,[],false);
    assert.equal(await get(exploring,'draft-text').inputValue(),firstIdea);
    await nav(exploring,'home').tap();
    assert.equal(await get(exploring,'ai-phrase-list').textContent(),'');
    await text(exploring,'继续写愿望').click();
    await get(exploring,'btn-ai-revise').click();
    await get(exploring,'ai-phrases').locator('summary').click();
    assert.equal(await get(exploring,'ai-phrase-list').textContent(),firstIdea);
    const restart=posted(exploring,'/ai/restart');
    await get(exploring,'btn-ai-restart').click();
    await sheet(exploring,[]);
    assert.ok((await restart).ok());
    await get(exploring,'btn-ai-restart').waitFor({state:'hidden'});
    await exploring.waitForFunction(()=>!document.getElementById('ai-input').disabled);
    assert.equal(await get(exploring,'draft-text').inputValue(),'');
    assert.equal(await get(exploring,'ai-phrase-list').textContent(),'');
    assert(!JSON.stringify(await exploring.evaluate(()=>history.state)).includes(firstIdea));

    const choice=buyer.getByLabel('选择同伴');
    await choice.selectOption({label:names[4]});
    const recipient=Number(await choice.inputValue());
    const note='这条便笺只寄给第六席';

    const sent=posted(buyer,'/notes');
    await text(buyer,'给同伴寄密封便笺').click();
    const noteText=await sheet(buyer,['测试买家',note]);
    const noteResponse=await sent;
    assert.ok(noteResponse.ok());
    assert.equal(noteResponse.request().postDataJSON().recipient_user_id,recipient);
    assert.ok(noteText.includes(names[4]));
    const lastGuest = guests[4];
    await nav(lastGuest,'home').click();
    await text(lastGuest,'保存我的回访凭证').click();
    await get(lastGuest,'share-card-modal').waitFor({state:'visible'});
    assert.match(await get(lastGuest,'share-card-qr').getAttribute('src'),/return-card\.png$/);
    assert.equal(new URL(await get(lastGuest,'share-card-url').textContent()).pathname,'/h5');
    await get(lastGuest,'btn-close-card').click();
    await text(lastGuest,'分享开封提醒卡').click();
    await get(lastGuest,'share-card-modal').waitFor({state:'visible'});
    assert.match(await get(lastGuest,'share-card-qr').getAttribute('src'),/reminder=true$/);


    await text(buyer,'继续写愿望').click();
    await get(buyer,'draft-text').fill('等待 AI 时新输入的愿望');
    await get(buyer,'ai-input').fill('假期陪家人');
    let release, ready;
    const gate = new Promise(r => release=r);
    const waiting = new Promise(r => ready=r);
    const delay = async route => {
      const response = await route.fetch();
      ready(response.ok());
      await gate;
      await route.fulfill({response});
    };
    await buyer.route('**/api/hope/seats/*/ai/turn',delay);
    await get(buyer,'btn-ai-finish').click();
    assert.ok(await waiting);
    await nav(buyer,'home').click();
    const late = posted(buyer,'/ai/turn');
    release();
    await late;
    await buyer.unroute('**/api/hope/seats/*/ai/turn',delay);
    let releaseReload;
    const reloadGate = new Promise(r => releaseReload=r);
    const delayReload = async route => {
      const response = await route.fetch();
      await reloadGate;
      await route.fulfill({response});
    };
    const draftURL='**/api/hope/seats/*/draft';
    await buyer.route(draftURL,delayReload);
    await text(buyer,'继续写愿望').click();
    assert.ok(await get(buyer,'draft-text').isDisabled(), 'no text entry before the requested draft arrives');
    assert.ok(await get(buyer,'ai-input').isDisabled());
    const loaded=buyer.waitForResponse(r => r.request().method()==="GET" && match(r.url(),"/draft"));
    releaseReload();
    assert.ok((await loaded).ok());
    await buyer.unroute(draftURL,delayReload);
    const own='把时间留给在意的人';
    await get(buyer,'draft-text').fill(own);

    const seal=posted(buyer,'/seal');
    await get(buyer,'btn-confirm-seal').click();
    const confirmation=await sheet(buyer,[]);
    const sealed=await seal;
    assert.ok(sealed.ok());
    assert.match(confirmation,/开封日：2027-12-24/);
    assert.equal(sealed.request().postDataJSON().final_wish_override,own);
    await get(buyer,'studio-sealed-panel').waitFor();
    assert.equal(await get(buyer,'draft-text').inputValue(),'');
    // Back returns to the previous screen without putting the wish/body/card in history.
    await get(buyer,'mobile-back').tap();await get(buyer,'view-home').waitFor();
    assert(!JSON.stringify(await buyer.evaluate(()=>history.state)).includes(own));
    const dims=await buyer.evaluate(()=>({w:innerWidth,scroll:document.documentElement.scrollWidth,buttons:[...document.querySelectorAll('nav button:not([hidden])')].map(e=>e.getBoundingClientRect().height)}));
    assert.ok(dims.scroll<=dims.w,'no horizontal page scroll');assert.ok(dims.buttons.every(h=>h>=44));
    // A failed primary read is visible and recoverable by retrying a GET, never a mutation.
    await buyer.route('**/api/hope/orders/mine',r=>r.abort('failed'));
    await nav(buyer,'orders').tap();await get(buyer,'page-feedback').waitFor();
    await buyer.unroute('**/api/hope/orders/mine');
    await get(buyer,'page-retry').tap();await get(buyer,'orders-list').getByText(saleData.out_trade_no,{exact:true}).waitFor();
    // Changing identity in the same cookie jar invalidates the old tab.
    const other=await buyer.context().newPage();await open(other,'/h5','browser-another-owner');
    await nav(buyer,'home').tap();await get(buyer,'session-stop').waitFor();
    assert.equal(await get(buyer,'my-wishes-list').innerText(),'');
    assert.deepEqual(failures,[]);
    assert.deepEqual(external,[],'mock H5 must not attempt external requests');
  } finally {
    await browser.close();
  }
}

main().catch(e=>{console.error(e);process.exitCode=1;});

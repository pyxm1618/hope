// Real Chromium + local FastAPI/PostgreSQL, synthetic WeChat/AI; never visits external sites.
const assert = require('node:assert/strict');
const { chromium } = require('playwright');

const origin = process.env.HOPE_BROWSER_ORIGIN;
assert.match(origin, /^http:\/\/127\.0\.0\.1:\d+$/);
const get = (p, id) => p.locator('#' + id);
const text = (p, txt) => p.getByRole('button', { name: txt, exact: true });
async function nav(p,name) {
  if(name==='orders'&&await p.locator('#view-home').isVisible())return p.locator('#view-home').getByRole('button',{name:/^(查看|我的)?订单/}).first().tap();
  if(name==='home'&&await p.locator('#orders-list .ui-back').isVisible())return p.locator('#orders-list .ui-back').tap();
  if(name==='checkout'&&await p.locator('#j-confirm').isVisible())return;
  await p.goto(origin+'/h5/app?view='+name);
}
async function wishActions(p) {
  const menu=p.locator('#my-wishes-list details.j-more').first();
  if(await menu.getAttribute('open')===null)await menu.locator('summary').tap();
}

async function checkOrderReference(p,number) {
  const summary=get(p,'orders-list').getByLabel('查看完整订单编号 '+number,{exact:true});
  await summary.waitFor();
  const disclosure=summary.locator('xpath=..');
  assert.equal(await disclosure.getAttribute('open'),null);
  await summary.press('Enter');
  const original=disclosure.getByRole('textbox',{name:'完整订单编号',exact:true});
  await original.waitFor();assert.equal(await original.inputValue(),number);
  await summary.press('Space');await original.waitFor({state:'hidden'});
}

const match = (url, suffix) => new URL(url).pathname.endsWith(suffix);
const posted = (page, suffix) => page.waitForResponse(r => r.request().method() === 'POST' && match(r.url(),suffix));
// Exercise the actual bottom-sheet form, including focus, accessible labels and touch.
async function sheet(page,values,confirm=true){
  const dlg=page.locator('#input-sheet');await dlg.waitFor();
  for(const [n,value] of values.entries()){
      const ctl=dlg.locator('input,textarea').nth(n);
      if(!await ctl.isVisible())await dlg.locator('.j-private-memo summary').click();
      await ctl.fill(value);
    }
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
    await nav(buyer,'checkout');
    await get(buyer,'j-confirm').click();
    await buyer.locator('[data-scene=choose]').tap();
    for(let i=1;i<5;i++)await buyer.locator('#j-plus:enabled').tap();
    await get(buyer,'j-show-terms').tap();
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
    await buyer.locator('#pay-result').getByText(/付款结果还在确认中/).waitFor();
    assert.equal(checkoutCount,1);
    assert(await get(buyer,'btn-pay').isHidden());
    const recovery = buyer.waitForResponse(r => new URL(r.url()).pathname.includes('/api/hope/checkout/intents/'));
    await get(buyer,'pay-result').getByRole('button',{name:'查询结果',exact:true}).tap();
    const recovered=await recovery;
    assert.ok(recovered.ok());
    const saleData=(await recovered.json()).order;
    await get(buyer,'pay-result').getByRole('button',{name:'核对原单',exact:true}).tap();
    await buyer.locator('#sheet-submit').tap();
    await buyer.locator('#j-review[open]').waitFor();
    assert(await get(buyer,'btn-pay').isDisabled());
    await get(buyer,'agree-terms').check();await get(buyer,'btn-pay').tap();
    assert.equal(checkoutCount,1);
    await buyer.unroute(checkoutURL,dropFirstCheckoutResponse);
    assert.equal(saleData.seat_count,6);
    assert.equal(saleData.amount_fen,3000);
    await buyer.getByText(/支付成功！填写截止/).waitFor();
    await nav(buyer,'orders');
    await checkOrderReference(buyer,saleData.out_trade_no);
    assert.equal(await get(buyer,'orders-list').locator('.slip:visible').count(),1);
    await nav(buyer,'home');

    const names=['测试甲','测试乙','测试丙','测试丁','测试戊'];
    const guests=[];
    for (const [index,name] of names.entries()) {
      if (index > 0) await nav(buyer,'home');
      await text(buyer,'我送出的愿望').click();
      const inviteButton = text(buyer,'请你写（发邀请+夹便笺）').first();
      const prompts = [name,'测试买家',''];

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
      await text(guest,'确认领取，开始写').click();
      await sheet(guest,[name]);
      assert.ok((await claim).ok());
      await guest.locator('[data-j-page="03"]:visible').waitFor();
    }

    await nav(buyer,'home');
    await wishActions(buyer);
    const choice=buyer.getByLabel('选择同伴');
    await choice.selectOption({label:names[4]});
    const recipient=Number(await choice.inputValue());
    const note='这条便笺只寄给第六席';

    const sent=posted(buyer,'/notes');
    await text(buyer,'给同伴寄密封便笺').click();
    const noteText=await sheet(buyer,[note,'测试买家']);
    const noteResponse=await sent;
    assert.ok(noteResponse.ok());
    assert.equal(noteResponse.request().postDataJSON().recipient_user_id,recipient);
    assert.ok(noteText.includes(names[4]));
    const lastGuest = guests[4];
    await nav(lastGuest,'home');
    await wishActions(lastGuest);
    await text(lastGuest,'保存我的回访凭证').click();
    await get(lastGuest,'share-card-modal').waitFor({state:'visible'});
    assert.match(await get(lastGuest,'share-card-qr').getAttribute('src'),/return-card\.png$/);
    assert.equal(new URL(await get(lastGuest,'share-card-url').textContent()).pathname,'/h5');
    await get(lastGuest,'btn-close-card').click();
    await text(lastGuest,'分享开封提醒卡').click();
    await get(lastGuest,'share-card-modal').waitFor({state:'visible'});
    assert.match(await get(lastGuest,'share-card-qr').getAttribute('src'),/reminder=true$/);


    await get(lastGuest,'btn-close-card').click();
    await text(buyer,'继续写').click();
    await get(buyer,'j-idea').fill('假期陪家人');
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
    await buyer.locator('[data-j-act=ask]:visible').click();
    assert.ok(await waiting);
    // Keep this in the same document so the delayed response reaches the old view.
    await buyer.locator('#front-bar [data-nav=home]').evaluate(button=>button.click());
    await sheet(buyer,[]); // explicitly abandon only the unconfirmed legacy text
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
    await text(buyer,'继续写').click();
    assert.ok(await get(buyer,'draft-text').isDisabled(), 'no text entry before the requested draft arrives');
    assert.ok(await get(buyer,'ai-input').isDisabled());
    assert.equal(await buyer.locator('#j-studio-screen:visible').count(),0);
    const loaded=buyer.waitForResponse(r => r.request().method()==="GET" && match(r.url(),"/draft"));
    releaseReload();
    assert.ok((await loaded).ok());
    await buyer.unroute(draftURL,delayReload);
    const own='把时间留给在意的人';
    await buyer.locator('[data-j-act=hand]:visible').click();
    await buyer.locator('#j-wish').fill(own);

    const seal=posted(buyer,'/seal');
    await buyer.locator('[data-j-act=seal]:visible').click();
    const confirmation=await sheet(buyer,[]);
    const sealed=await seal;
    assert.ok(sealed.ok());
    assert.match(confirmation,/开封日：2027-12-24/);
    assert.equal(sealed.request().postDataJSON().final_wish_override,own);
    await buyer.locator('[data-j-page="06"]:visible').waitFor();
    assert.equal(await get(buyer,'draft-text').inputValue(),'');
    // Back returns to the previous screen without putting the wish/body/card in history.
    await buyer.locator('[data-j-page="06"]:visible').getByRole('button',{name:/返回历史记录|我的存折/}).click();await get(buyer,'view-home').waitFor();
    assert(!JSON.stringify(await buyer.evaluate(()=>history.state)).includes(own));
    assert.equal(await buyer.locator('#j-navigation').count(),0);
    const dims=await buyer.evaluate(()=>({w:innerWidth,scroll:document.documentElement.scrollWidth,buttons:[...document.querySelectorAll('nav button:not([hidden])')].map(e=>e.getBoundingClientRect().height)}));
    assert.ok(dims.scroll<=dims.w,'no horizontal page scroll');assert.ok(dims.buttons.every(h=>h>=44));
    // A failed primary read is visible and recoverable by retrying a GET, never a mutation.
    await buyer.route('**/api/hope/orders/mine',r=>r.abort('failed'));
    await nav(buyer,'orders');await get(buyer,'page-feedback').waitFor();
    await buyer.unroute('**/api/hope/orders/mine');
    await get(buyer,'page-retry').tap();await checkOrderReference(buyer,saleData.out_trade_no);
    // Changing identity in the same cookie jar invalidates the old tab.
    const other=await buyer.context().newPage();await open(other,'/h5','browser-another-owner');
    await nav(buyer,'home');await get(buyer,'session-stop').waitFor();
    assert.equal(await get(buyer,'my-wishes-list').innerText(),'');
    assert.deepEqual(failures,[]);
    assert.deepEqual(external,[],'mock H5 must not attempt external requests');
  } finally {
    await browser.close();
  }
}

main().catch(e=>{console.error(e);process.exitCode=1;});

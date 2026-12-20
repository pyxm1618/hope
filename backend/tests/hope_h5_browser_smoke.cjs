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
const dialog = (page, values, observed=[]) => {
  const handler = d => {
    observed.push(d.message());
    if (values.length) {
      const answer = values.shift();
      return d.type() === 'prompt' ? d.accept(answer) : d.accept();
    }
    return d.dismiss();
  };
  page.on('dialog', handler);
  return () => page.off('dialog',handler);
};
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
      const c = await browser.newContext({viewport:{width:390,height:844}});
      c.on('request', req => {
        if (new URL(req.url()).origin !== origin) external.push(req.url());
      });
      await c.route('**/*', r => new URL(r.request().url()).origin === origin ? r.continue() : r.abort());
      const page = await c.newPage();
      page.setDefaultTimeout(9000);
      page.on('pageerror', error => failures.push(error.message));
      return page;
    };
    const buyer = await context();
    await buyer.addInitScript(() => {
      Object.defineProperty(window, 'sessionStorage', {get(){throw new DOMException('Blocked for smoke test','SecurityError');}});
    });
    await open(buyer,'/h5','browser-buyer');
    await nav(buyer,'checkout').click();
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
      const clean = dialog(buyer,prompts);
      const invite = posted(buyer,'/invite');
      await inviteButton.click();
      const issued=await invite;
      clean();
      assert.ok(issued.ok());
      const {share_url: url} = await issued.json();
      await get(buyer,'share-card-modal').waitFor();
      await get(buyer,'btn-close-card').click();

      const guest=await context();
      guests.push(guest);
      await open(guest,url,'browser-guest-'+index);
      await get(guest,'btn-unbox-skip').click();
      const stop=dialog(guest,[name]);
      const claim=posted(guest,'/claim');
      await text(guest,'确认领取这份愿望名额（免费）').click();
      assert.ok((await claim).ok());
      stop();
      await get(guest,'btn-save-draft').waitFor();
    }

    await nav(buyer,'home').click();
    const choice=buyer.getByLabel('选择同伴');
    await choice.selectOption({label:names[4]});
    const recipient=Number(await choice.inputValue());
    const note='这条便笺只寄给第六席';
    let promptSeen=[];
    const unbind=dialog(buyer,['测试买家',note],promptSeen);
    const sent=posted(buyer,'/notes');
    await text(buyer,'给同伴寄密封便笺').click();
    const noteResponse=await sent;
    unbind();
    assert.ok(noteResponse.ok());
    assert.equal(noteResponse.request().postDataJSON().recipient_user_id,recipient);
    assert.ok(promptSeen[1].includes(names[4]));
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
    let confirmation=[];
    const stop=dialog(buyer,['confirm'],confirmation);
    const seal=posted(buyer,'/seal');
    await get(buyer,'btn-confirm-seal').click();
    const sealed=await seal;
    stop();
    assert.ok(sealed.ok());
    assert.match(confirmation[0],/开封日：2027-12-24/);
    assert.equal(sealed.request().postDataJSON().final_wish_override,own);
    await get(buyer,'studio-sealed-panel').waitFor();
    assert.equal(await get(buyer,'draft-text').inputValue(),'');
    assert.deepEqual(failures,[]);
    assert.deepEqual(external,[],'mock H5 must not attempt external requests');
  } finally {
    await browser.close();
  }
}

main().catch(e=>{console.error(e);process.exitCode=1;});

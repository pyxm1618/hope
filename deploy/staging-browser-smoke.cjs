// Disposable H5 browser smoke. Permit only the synthetic loopback origin.
'use strict';

const assert = require('node:assert/strict');
const {randomUUID} = require('node:crypto');
const {chromium} = require('playwright');

const origin = process.env.HOPE_BROWSER_ORIGIN || '';
let phase = 'validate sandbox';

async function main() {
  assert.match(origin, /^http:\/\/127\.0\.0\.1:[1-9]\d*$/);
  const browser = await chromium.launch({
    ...(process.env.HOPE_CHROMIUM_EXECUTABLE ? {executablePath: process.env.HOPE_CHROMIUM_EXECUTABLE} : {}),
    headless: true,
    args: ['--disable-dev-shm-usage', '--disable-background-networking', '--disable-component-update', '--disable-sync'],
  });
  try {
    const context = await browser.newContext({
      viewport: {width: 390, height: 844}, isMobile: true, hasTouch: true, serviceWorkers: 'block',
    });
    let attemptedOutside = 0;
    let pageErrors = 0;
    let orderPosts = 0;
    let modelPosts = 0;
    const allowed = url => new URL(url).origin === origin;
    context.on('request', request => {
      const url = new URL(request.url());
      if (url.origin !== origin) attemptedOutside++;
      if (url.origin === origin && url.pathname === '/api/hope/orders' && request.method() === 'POST') orderPosts++;
      if (url.origin === origin && /\/ai\/(?:turn|tone)$/.test(url.pathname) && request.method() === 'POST') modelPosts++;
    });
    await context.route('**/*', route => allowed(route.request().url()) ? route.continue() : route.abort('blockedbyclient'));
    const page = await context.newPage();
    page.setDefaultTimeout(12000);
    page.on('pageerror', () => pageErrors++);

    phase = 'open H5';
    const home = new URL('/h5', origin);
    home.searchParams.set('mock_openid', 'wx_ci_browser_' + randomUUID().replaceAll('-', ''));
    const landing = await page.goto(home.href);
    assert.ok(landing.ok());
    assert.match(landing.headers()['content-security-policy'] || '', /connect-src 'self'/);
    assert.equal(await page.locator('script[src]').evaluateAll(scripts => scripts.every(
      script => new URL(script.src).origin === location.origin,
    )), true);

    async function navigate(target) {
      const nav = page.locator('#j-navigation');
      const summary = nav.getByText('更多入口', {exact: true});
      await summary.waitFor();
      if (await nav.getAttribute('open') === null) await summary.tap();
      await nav.locator('nav [data-nav="' + target + '"]').tap();
    }

    phase = 'select six-seat package';
    await navigate('checkout');
    const front = page.locator('#j-front');
    await front.locator('#j-confirm:enabled').waitFor();
    await front.locator('#j-confirm').tap();
    await page.locator('[data-scene=choose]').tap();
    for(let i=1;i<5;i++)await page.locator('#j-plus:enabled').tap();
    phase = 'confirm quote and pay';
    const confirmation = page.locator('#j-order');
    await confirmation.waitFor();
    await confirmation.locator('#j-show-terms').tap();
    const consent = confirmation.locator('#agree-terms');
    assert.equal(await consent.isChecked(), false);
    assert.equal(orderPosts, 0, 'Reviewing the quote must not create an order');
    await consent.check();
    const [purchase] = await Promise.all([
      page.waitForResponse(r => r.request().method() === 'POST' && new URL(r.url()).pathname === '/api/hope/orders'),
      confirmation.locator('#btn-pay').tap(),
    ]);
    assert.ok(purchase.ok());
    const order = await purchase.json();
    assert.equal(order.seat_count, 6);
    assert.equal(order.amount_fen, 3000);
    await page.locator('#j-idea').waitFor();

    phase = 'confirm mock order twice';
    const session = await context.request.get(origin + '/api/hope/session', {maxRedirects: 0});
    assert.ok(session.ok());
    const headers = {'X-Hope-CSRF': (await session.json()).csrf};
    const mockPay = origin + '/api/hope/mock/pay-success/' + encodeURIComponent(order.out_trade_no);
    const paid = await Promise.all([1, 2].map(() => context.request.post(mockPay, {
      headers, data: {}, maxRedirects: 0,
    })));
    assert.ok(paid.every(response => response.ok()));
    const [a, b] = await Promise.all(paid.map(r => r.json()));
    assert.equal(a.pay_status, 'PAID');
    assert.equal(b.pay_status, 'PAID');
    assert.ok(a.experience_id);
    assert.equal(a.experience_id, b.experience_id);

    phase = 'verify consumer order and browser isolation';
    await navigate('orders');
    const list = page.locator('#orders-list [data-j-page="25"]');
    const details = list.getByRole('button', {name: '查看详情', exact: true});
    await details.first().waitFor();
    assert.equal(await details.count(), 1);
    await details.tap();
    const receipt = page.locator('#orders-list [data-j-page="26"]');
    await receipt.getByText('支付成功', {exact: true}).waitFor();
    await receipt.getByText('6 人 · 含本人', {exact: true}).waitFor();
    await receipt.getByLabel('查看完整订单编号', {exact: true}).tap();
    assert.equal(await receipt.getByRole('textbox', {name: '完整订单编号', exact: true}).inputValue(), order.out_trade_no);
    phase = 'write and restore original words in J studio';
    await page.goto(home.href);
    async function enterStudio() {
      await page.locator('#view-home').getByRole('button', {name: /继续写|去写|开始写/}).first().tap();
    }
    await enterStudio();
    const opening = page.locator('article[data-j-page="03"]:visible');
    await opening.locator('#j-idea').fill('我想保留每周一起吃饭的时间，就这么写');
    await opening.getByRole('button', {name:'帮我理一理'}).tap();
    assert.equal(modelPosts, 0);
    await opening.locator('#folio-consent').check();
    await opening.getByRole('button', {name:'同意并发送'}).tap();
    const draft = page.locator('article[data-j-page="05"]:visible');
    await draft.locator('#j-wish').waitFor();
    await draft.locator('#j-wish').fill('我想保留每周一起吃饭的时间');
    const saved = page.waitForResponse(r => r.request().method() === 'PUT' && new URL(r.url()).pathname.endsWith('/draft'));
    await draft.getByRole('button', {name: '保存草稿'}).tap();
    assert.ok((await saved).ok());
    await page.goto(home.href);
    await enterStudio();
    await draft.locator('#j-wish').waitFor();
    assert.equal(await draft.locator('#j-wish').inputValue(), '我想保留每周一起吃饭的时间');
    assert.equal(await page.locator('article[data-j-page="06"]:visible').count(), 0);
    assert.equal(modelPosts, 1);
    assert.equal(orderPosts, 1);
    assert.equal(pageErrors, 0);
    assert.equal(attemptedOutside, 0);
  } finally {
    await browser.close();
  }
}

main().catch(() => {
  console.error('Synthetic H5 failed during: ' + phase);
  process.exitCode = 1;
});

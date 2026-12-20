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
    const context = await browser.newContext({viewport: {width: 390, height: 844}, serviceWorkers: 'block'});
    let attemptedOutside = 0;
    let pageErrors = 0;
    const allowed = url => new URL(url).origin === origin;
    context.on('request', request => { if (!allowed(request.url())) attemptedOutside++; });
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

    phase = 'checkout six seats';
    await page.locator('nav [data-nav="checkout"]').click();
    await page.getByText('共 6 人', {exact: true}).click();
    await page.locator('#agree-terms').check();
    const postResponse = pathname => page.waitForResponse(r =>
      r.request().method() === 'POST' && new URL(r.url()).pathname === pathname);
    const sale = postResponse('/api/hope/orders');
    await page.locator('#btn-pay').click();
    const purchase = await sale;
    assert.ok(purchase.ok());
    const order = await purchase.json();
    assert.equal(order.seat_count, 6);
    assert.equal(order.amount_fen, 3000);
    await page.getByText(/支付成功！填写截止/).waitFor();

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
    await page.locator('nav [data-nav="orders"]').click();
    await page.locator('#orders-list').getByText(order.out_trade_no, {exact: true}).waitFor();
    assert.equal(await page.locator('#orders-list .subcard').count(), 1);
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

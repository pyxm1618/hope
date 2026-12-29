'use strict';
const assert = require('node:assert/strict');
const {chromium} = require('playwright');
const origin = process.env.HOPE_BROWSER_ORIGIN;
assert.match(origin, /^http:\/\/127[.]0[.]0[.]1:\d+$/);

(async () => {
  const browser = await chromium.launch({
    executablePath: process.env.HOPE_CHROMIUM_EXECUTABLE || undefined, headless: true,
  });
  try {
    const page = await browser.newPage({viewport: {width: 390, height: 693}, isMobile: true});
    const errors = [], urls = [];
    let blockSignature = false;
    page.on('pageerror', e => errors.push(e.message));
    await page.route('**/*', route => {
      const url = new URL(route.request().url());
      if (url.origin !== origin) {
        errors.push(url.origin);
        return route.abort();
      }
      if (url.pathname.endsWith('.woff2')) {
        urls.push(url.pathname);
        assert.equal(url.search, '');
        if (blockSignature && url.pathname.includes('signature-')) return route.abort();
      }
      return route.continue();
    });
    await page.goto(origin + '/h5?mock_openid=font-check');
    await page.locator('#view-home').waitFor();
    await page.goto(origin + '/h5/app?view=checkout');
    await page.locator('#j-confirm:enabled').waitFor();
    await page.evaluate(() => document.fonts.ready);
    assert(!urls.some(path => /brush\.woff2|signature-/.test(path)));
    const cd = await page.context().newCDPSession(page);
    await cd.send('DOM.enable');
    await cd.send('CSS.enable');

    // New copy outside the design fixtures, on the actual shipped stylesheets.
    async function sample(selector, text, face, expectedFont) {
      await page.evaluate(({selector, text}) => {
        const el = document.createElement('p');
        el.id = 'type-probe';
        el.className = selector;
        el.textContent = text;
        document.body.appendChild(el);
      }, {selector, text});
      await page.waitForFunction(expected =>
        document.querySelector('#type-probe').dataset.typeface === expected, face, {timeout: 8000});
      await page.evaluate(() => document.fonts.ready);
      const {root} = await cd.send('DOM.getDocument');
      const {nodeId} = await cd.send('DOM.querySelector', {nodeId: root.nodeId, selector: '#type-probe'});
      const {fonts} = await cd.send('CSS.getPlatformFontsForNode', {nodeId});
      if (expectedFont) {
        assert.deepEqual([...new Set(fonts.map(f => f.postScriptName))], [expectedFont]);
        assert.equal(fonts.reduce((sum, f) => sum + f.glyphCount, 0), [...text].length);
      }
      const result = await page.evaluate(() => {
        const el = document.querySelector('#type-probe');
        const result = {value: el.textContent, canvas: window.HopeType.readyFamily(
          el.className === 'hg-signed' ? 'LongCang' : 'XiSong', el.textContent, 400)};
        el.remove();
        return result;
      });
      assert.deepEqual(result, {value: text, canvas: face});
    }

    await sample('ws-question', '明年一起看樱花，周末陪爸妈逛菜市场。', 'XiSong', 'HopeFolioSerif-Regular');
    await sample('hg-signed', '冬日里认真写信的老朋友啊', 'LongCang', 'HopeAlbumSignature-Regular');
    await sample('hg-signed', '小玥', 'XiSong', 'HopeFolioSerif-Regular');
    await sample('hg-signed', '小𠮷', 'system-ui');
    assert(urls.some(path => /\/type\/regular-/.test(path)));
    assert(urls.some(path => /\/type\/signature-/.test(path)));
    assert(urls.every(path => /^\/h5\/static\/v\/[a-f0-9]{24}\/j\/assets\//.test(path)));
    // Fresh document, real failed WOFF2 fetch. No mixed script for the name.
    blockSignature = true;
    await page.reload();
    await page.locator('#j-confirm:enabled').waitFor();
    await sample('hg-signed', '阿宁', 'XiHand', 'MaShanZheng-Regular');
    // Try a single unavailable page with an otherwise healthy serif.
    await page.route('**/type/regular-00.woff2', route => route.abort());
    await page.reload();
    await page.locator('#j-confirm:enabled').waitFor();
    await page.evaluate(() => {
      const host = document.createElement('section');
      host.dataset.studioTone = 'choose';
      const note = document.getElementById('sheet-note');
      host.append(note);
      document.body.append(host);
      note.textContent = '只把这段愿望交给 AI，最多尝试两次。';
      const copy = document.querySelector('.folio-front-letter p');
      copy.textContent = '尝试一次';
    });
    await page.waitForFunction(() =>
      document.querySelector('#sheet-note').dataset.typeface === 'system-ui' &&
      document.querySelector('.folio-front-letter p').hasAttribute('data-font-missing'),
      null, {timeout: 6000});
    // Font selection updates before the browser paints the replacement glyphs.
    await page.evaluate(async () => {
      await document.fonts.ready;
      await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
    });
    for (const selector of ['#sheet-note', '.folio-front-letter p']) {
      const {root} = await cd.send('DOM.getDocument');
      const {nodeId} = await cd.send('DOM.querySelector', {nodeId: root.nodeId, selector});
      const {fonts} = await cd.send('CSS.getPlatformFontsForNode', {nodeId});
      assert(fonts.length && fonts.every(f => !f.isCustomFont), selector);
    }

    // Losing the optional type helper must not break the three existing
    // canvas painters. Use the isolated service’s real public QR bitmap.
    await page.route('**/j/typography.js', route => route.abort());
    await page.reload();
    await page.locator('#j-confirm:enabled').waitFor();
    const paintings = await page.evaluate(async () => {
      if (window.HopeType) throw new Error('type script was not blocked');
      const gift = window.HopeGiftFolio;
      const canvas = document.createElement('canvas'), qr = new Image();
      qr.src = '/api/hope/cards/qr.png?kind=product_intro';
      await qr.decode();
      const meta = {recipient: '妈妈', sender: '小玥', inviteId: 'SAMPLE',
        deadline: '2026-12-28T00:00:00+08:00', unlockDate: '2027-12-25'};
      const fonts = new Set();
      const ctx = canvas.getContext('2d'), paint = ctx.fillText.bind(ctx);
      ctx.fillText = (...args) => { fonts.add(ctx.font); paint(...args); };
      await gift.readyArt('20');
      const preview = gift.invitePrint(canvas, meta, null);
      await gift.readyArt('21');
      const invite = gift.invitePrint(canvas, meta, qr);
      await gift.readyArt('42');
      const intro = gift.introPrint(canvas, qr);
      return [preview, invite, intro, fonts.size > 0 && [...fonts].every(f => f.includes('system-ui'))];
    });
    assert.deepEqual(paintings, [true, true, true, true]);
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });

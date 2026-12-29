'use strict';
// Isolated browser + operator HTTP/CSRF + local fake payment provider.
const assert = require('node:assert/strict');
const { chromium } = require('playwright');
const origin = process.env.HOPE_BROWSER_ORIGIN;
const local = new URL(origin);
assert.equal(local.protocol, 'http:'); assert.equal(local.hostname, '127.0.0.1'); assert.ok(local.port);
(async () => {
  const browser = await chromium.launch({executablePath:process.env.HOPE_CHROMIUM_EXECUTABLE||undefined,args:['--disable-dev-shm-usage']});
  try {
    const page = await browser.newPage({viewport:{width:1440,height:1000},locale:'zh-CN'});
    page.setDefaultTimeout(10000);
    await page.route('**/*', r=>new URL(r.request().url()).origin===origin?r.continue():r.abort());
    await page.goto(origin+'/previous-admin#ops-codes');
    await page.locator('#admin-password').fill(process.env.HOPE_OPS_PASS);
    await page.locator('#admin-login button').click();
    const action = page.getByRole('button',{name:'核对已发出的原登记',exact:true});
    await action.click();
    const dialog = page.locator('dialog[open]');
    const evidence='🔎'+'核'.repeat(114)+'证据135';assert.equal([...evidence].length,120);
    const evidenceField=dialog.locator('input');await evidenceField.focus();await page.keyboard.insertText(evidence);assert.equal(await evidenceField.inputValue(),evidence);
    const completed = page.waitForResponse(r=>new URL(r.url()).pathname.endsWith('/recheck-registration')&&r.request().method()==='POST');
    await dialog.getByRole('button',{name:'核对原登记',exact:true}).click();
    const result=await completed;
    assert.equal(result.status(),200);assert.equal(result.request().postDataJSON().evidence,evidence);
    assert.equal((await result.json()).state,'BOUND');
    await action.waitFor({state:'detached'});
  } finally { await browser.close(); }
})().catch(e=>{console.error(e);process.exit(1);});

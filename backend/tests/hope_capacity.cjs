'use strict';
const assert=require('node:assert/strict'),{chromium}=require('playwright');
const origin=process.env.HOPE_BROWSER_ORIGIN;
assert.match(origin,/^http:\/\/127\.0\.0\.1:\d+$/);
(async()=>{
  const browser=await chromium.launch({headless:true,executablePath:process.env.HOPE_CHROMIUM_EXECUTABLE});
  try{
    const page=await browser.newPage();
    page.setDefaultTimeout(5000);
    await page.route('**/*',route=>new URL(route.request().url()).origin===origin?route.continue():route.abort());
    await page.goto(origin+'/previous-admin');
    await page.fill('#admin-password',process.env.HOPE_LOCAL_ADMIN_FIXTURE);
    await page.click('#admin-login button');
    const summary=page.locator('#capacity-seats');
    const panel=page.locator('#capacity-panel');
    const headline=page.getByText('AI · 每日可服务人数',{exact:true});
    await summary.getByText(/新购已暂停/).waitFor();
    assert.equal(await panel.evaluate(e=>e.open),false);
    await headline.click();
    const people=page.locator('#capacity-people');
    await page.locator('#capacity-save:enabled').waitFor();
    await page.click('#capacity-recommend');
    assert.equal(await people.inputValue(),'1000');

    await page.click('#capacity-save');await page.locator('.ops-prompt[open]').getByRole('button',{name:'取消'}).click();
    assert.match(await summary.innerText(),/新购已暂停/);

    await page.click('#capacity-save');await page.locator('.ops-prompt[open]').getByRole('button',{name:'确认',exact:true}).click();
    await page.locator('#capacity-totals').getByText(/上限 52000 次/).waitFor();
    await page.reload();
    await summary.getByText('还可接 998 个名额',{exact:true}).waitFor();
    assert.equal(await panel.evaluate(e=>e.open),false);
    await headline.click();
    await page.locator('#capacity-save:enabled').waitFor();
    assert.equal(await people.inputValue(),'1000');
    await people.fill('1');
    await page.click('#capacity-save');await page.locator('.ops-prompt[open]').getByRole('button',{name:'确认',exact:true}).click();
    await page.getByText(/至少填写 2 人/).waitFor();
    await people.fill('3');
    await page.click('#capacity-save');await page.locator('.ops-prompt[open]').getByRole('button',{name:'确认',exact:true}).click();
    await summary.getByText('还可接 1 个名额 · 新购已暂停',{exact:true}).waitFor();
    await people.fill('2');
    await page.click('#capacity-save');await page.locator('.ops-prompt[open]').getByRole('button',{name:'确认',exact:true}).click();
    await page.getByText(/上限 104 次.*需保障 104 次.*可用 0 次/).waitFor();
    await page.click('#admin-logout');
    await page.locator('#admin-login').waitFor();
    assert.equal(await people.inputValue(),'');
    assert.equal(await summary.textContent(),'');
  }finally{await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});

'use strict';
const {chromium}=require('playwright');
const assert=require('node:assert/strict');
const base=process.env.HOPE_BROWSER_ORIGIN;
assert.match(base,/^http:\/\/127\.0\.0\.1:\d+$/);
(async()=>{
  const browser=await chromium.launch({executablePath:process.env.HOPE_CHROMIUM_EXECUTABLE});
  try{
    const page=await browser.newPage({viewport:{width:1440,height:900},locale:'zh-CN'});
    await page.route('**/*',r=>new URL(r.request().url()).origin===base?r.continue():r.abort());
    await page.goto(base+'/previous-admin#ops-usage');
    await page.locator('#admin-password').fill(process.env.HOPE_OPS_PASS);
    const network=page.waitForResponse(r=>r.ok()&&new URL(r.url()).pathname==='/api/hope/admin/reports/usage');
    await page.locator('#admin-login button').click();
    await network;
    const panel=page.locator('[data-panel=ops-usage]');
    await panel.getByText('项目累计 · 按份去重',{exact:true}).waitFor();
    await panel.getByText('50%',{exact:true}).waitFor();
    await panel.getByText('20 份',{exact:true}).waitFor();
    assert.equal(await panel.getByText('10 份',{exact:true}).count(),1);
    assert.equal(await panel.getByText('不披露',{exact:true}).count(),12);
    assert.equal(await panel.getByRole('button',{name:/导出|下载|筛选/}).count(),0);
  }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1});

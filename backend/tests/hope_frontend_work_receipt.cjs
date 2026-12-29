'use strict';
const {chromium}=require('playwright'),assert=require('node:assert/strict');
const env=process.env,base=env.HOPE_BROWSER_ORIGIN;
assert.match(base,/^http:\/\/127\.0\.0\.1:\d+$/);
(async()=>{const br=await chromium.launch({headless:true,executablePath:env.HOPE_CHROMIUM_EXECUTABLE,args:['--mute-audio']});
try{
 const p=await br.newPage({viewport:{width:1440,height:980},locale:'zh-CN'});p.setDefaultTimeout(8000);
 let received,release;const held=new Promise(r=>received=r),paused=new Promise(r=>release=r);
 await p.route('**/*',r=>new URL(r.request().url()).origin===base?r.continue():r.abort());
 const path='/api/hope/admin/orders/'+env.A+'/recheck-close';
 await p.route('**'+path,async r=>{
  const x=await r.fetch();assert(x.ok());received(await x.json());await paused;await r.fulfill({response:x});
 });
 await p.goto(base+'/previous-admin');await p.locator('#admin-password').fill(env.OPS_LOGIN);await p.locator('#admin-login button').click();await p.locator('#admin-workspace').waitFor();
 await p.locator('a[href="#ops-cases"]').first().click();const row=p.locator('#admin-work-items tr').filter({hasText:env.A});
 await row.getByRole('button',{name:'重新向微信核对原单',exact:true}).click();
 const actual=await held;assert(actual.status);
 const f=p.locator('[data-panel=ops-cases] .op-filter-fold');
 if(!await f.locator('form').isVisible())await f.locator('summary').first().click();
 await p.locator('#work-vendor').fill('999999');
 const r=p.waitForResponse(x=>new URL(x.url()).pathname.endsWith('/financial-review-queue')&&new URL(x.url()).searchParams.get('vendor_id')==='999999');
 await f.getByRole('button',{name:'筛选待处理'}).click();assert((await r).ok());
 await p.locator('#admin-work-items').getByText('当前范围无未结事项。').waitFor();
 const message=await p.locator('#admin-message').innerText();
 const finished=p.waitForResponse(x=>new URL(x.url()).pathname===path&&x.request().method()==='POST');
 release();await finished;await p.waitForTimeout(80);
 assert.equal(await p.locator('.ops-prompt').count(),0,'old scope modal should not appear');
 assert.equal(await p.locator('#admin-message').innerText(),message,'old action status must not overwrite selected scope');
 assert.equal(await p.locator('#admin-work-items tbody tr').count(),0);
}finally{await br.close()}
})().catch(e=>{console.error(e);process.exitCode=1});

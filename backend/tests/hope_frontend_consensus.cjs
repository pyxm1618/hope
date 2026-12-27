'use strict';
const assert=require('node:assert/strict'),{chromium}=require('playwright'),origin=process.env.HOPE_BROWSER_ORIGIN;
assert.match(origin,/^http:\/\/127\.0\.0\.1:\d+$/);
(async()=>{
 const browser=await chromium.launch({headless:true,executablePath:process.env.HOPE_CHROMIUM_EXECUTABLE,args:['--mute-audio']});
 try{
  const ctx=await browser.newContext({viewport:{width:320,height:568},isMobile:true,hasTouch:true,reducedMotion:'reduce'});
  const outside=[],errors=[];
  await ctx.route('**/*',r=>{if(new URL(r.request().url()).origin!==origin){outside.push(new URL(r.request().url()).origin);return r.abort();}return r.continue();});
  const p=await ctx.newPage();p.on('pageerror',e=>errors.push(e.message));p.setDefaultTimeout(6500);
  await p.goto(origin+'/h5/activate#'+process.env.HOPE_ACTIVATION_FIXTURE);
  const logins=[],applications=[];
  p.on('request',r=>{
    const path=new URL(r.url()).pathname;
    if(path==='/h5/activate/login')logins.push(r);
    if(path.endsWith('/activation/apply'))applications.push(r);
  });
  await p.locator('#consent').waitFor();
  assert.equal(await p.locator('#signin').count(),0);
  assert.match(await p.locator('#stall-name').innerText(),/FRONT/);
  assert(!await p.locator('body').innerText().then(t=>t.includes('隔离摊位')));
  await p.locator('#apply').click();await p.getByText(/请先核对摊位并同意收款登记/).waitFor();
  assert.equal(logins.length,0);assert.equal(applications.length,0);
  await p.locator('#agree').check();await p.locator('#apply').click();
  await p.locator('#private-code').getByText(/核对码/).waitFor();
  assert.equal(logins.length,1);assert.equal(applications.length,1);
  assert.equal(await p.evaluate(()=>sessionStorage.getItem('hopeActivationInvite')),null);
  assert(!p.url().includes(process.env.HOPE_ACTIVATION_FIXTURE));
  // On a formal session the old activation hash cannot reveal the old PII fields.
  await p.route('**/api/hope/session',async r=>{
    const resp=await r.fetch(),data=await resp.json();data.mock=false;
    await r.fulfill({response:resp,json:data});
  });
  await p.goto(origin+'/h5/app#view=vendor_activate&token=legacy_fixture_0123456');
  await p.locator('#vendor-body').getByText(/新版激活邀请/).waitFor();
  for(const id of ['v-name','v-real','v-phone','v-act'])assert.equal(await p.locator('#'+id).count(),0);
  await p.unroute('**/api/hope/session');
  // Verify actual 320-wide mobile navigation geometry, not just a selector.
  await p.goto(origin+'/h5/app?view=checkout');await p.locator('#j-confirm:enabled').waitFor();
  const measure=()=>p.evaluate(()=>({nav:document.querySelector('#j-navigation').getBoundingClientRect().top,
    screen:document.querySelector('#j-front').getBoundingClientRect().bottom,scroll:document.documentElement.scrollWidth,
    viewport:innerWidth}));
  const geometry=await measure();assert(geometry.nav-geometry.screen<=1,JSON.stringify(geometry));assert.equal(geometry.scroll,geometry.viewport);
  await p.locator('#j-confirm').click();
  await p.locator('#j-show-terms').click();await p.locator('#j-review:visible').waitFor();await p.locator('#j-service').click();await p.locator('#j-terms[open]').waitFor();
  assert(await p.evaluate(()=>document.documentElement.classList.contains('hope-dialog-open')));
  await p.locator('#j-terms .j-close').click();
  assert(await p.locator('#j-review[open]').isVisible());
  assert(await p.evaluate(()=>document.documentElement.classList.contains('hope-dialog-open')));
  await p.locator('#entry-back').click();
  assert.equal(await p.evaluate(()=>document.documentElement.classList.contains('hope-dialog-open')),false);
  // Admin gets real isolated server data; use simulated visibility to exercise
  // the platform event deterministically. Hold restoration and ensure no stale reveal.
  const desktop=await browser.newContext({viewport:{width:780,height:840}});
  await desktop.route('**/*',r=>new URL(r.request().url()).origin===origin?r.continue():r.abort());
  const a=await desktop.newPage();a.setDefaultTimeout(6500);a.on('pageerror',e=>errors.push(e.message));
  await a.goto(origin+'/h5/admin');await a.fill('#admin-password',process.env.HOPE_OPS_PASS);await a.locator('#admin-login button').click();
  await a.locator('#admin-workspace').waitFor();
  await a.locator('#capacity-panel summary').click();await a.locator('#capacity-save:enabled').waitFor();
  await a.locator('#capacity-recommend').click();await a.locator('#capacity-save').click();
  await a.locator('.ops-prompt[open]').waitFor();
  const visible=async(page,value)=>page.evaluate(hidden=>{Object.defineProperty(document,'hidden',{configurable:true,get:()=>hidden});document.dispatchEvent(new Event('visibilitychange'));},value);
  await visible(a,true);
  assert.equal(await a.locator('#admin-workspace').isHidden(),true);assert.equal(await a.locator('.ops-prompt').count(),0);
  assert.equal(await a.locator('#capacity-people').inputValue(),'');
  let release,seen;const requested=new Promise(r=>seen=r),hold=new Promise(r=>release=r);
  await a.route('**/api/hope/admin/session',async r=>{seen();await hold;await r.continue();},{times:1});
  await visible(a,false);await requested;
  assert.equal(await a.locator('#admin-workspace').isHidden(),true);
  release();await a.locator('#admin-workspace').waitFor();
  const b=await desktop.newPage();b.setDefaultTimeout(6500);
  await b.goto(origin+'/h5/admin/bills');await b.locator('#desk').waitFor();
  await visible(b,true);assert.equal(await b.locator('#desk').isHidden(),true);
  await a.locator('#admin-logout').click();await a.locator('#admin-login').waitFor();
  await visible(b,false);await b.getByText('会话已结束，请返回运营后台登录。',{exact:true}).waitFor();
  assert(await b.locator('#desk').isHidden());
  assert.deepEqual(outside,[]);assert.deepEqual(errors,[]);
  console.log(JSON.stringify({geometry,activation:'authorized-and-restored',admin:'mask/cancel/recheck',bill:'expired'}));
 }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});

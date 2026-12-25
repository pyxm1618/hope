// Out-of-order normal synthetic bill reads; no third party, money movement or real accounts.
const {chromium}=require('playwright'),assert=require('node:assert/strict');
(async()=>{
 const origin=process.env.HOPE_BROWSER_ORIGIN;
 const browser=await chromium.launch({executablePath:process.env.HOPE_CHROMIUM_EXECUTABLE,headless:true});
 try{
  const ctx=await browser.newContext(),page=await ctx.newPage();
  await ctx.route('**/*',r=>new URL(r.request().url()).origin===origin?r.continue():r.abort());
  await page.route('**/api/hope/admin/session',r=>r.fulfill({json:{csrf_token:'isolated-session',mock:true}}));
  await page.route('**/api/hope/admin/bills/alerts?*',r=>r.fulfill({json:{alerts:[]}}));
  const pending=[];
  await page.route('**/api/hope/admin/bills?*',r=>{pending.push(r);});
  await page.goto(origin+'/h5/admin/bills',{waitUntil:'domcontentloaded'});
  const wait=async n=>{for(let i=0;i<100&&pending.length<n;i++)await new Promise(f=>setTimeout(f,20));assert.equal(pending.length,n);};
  const settle=(index,label)=>{const q=new URL(pending[index].request().url()).searchParams;return pending[index].fulfill({json:{label,day:q.get('day'),kind:q.get('kind'),differences:[],next_after:null}});};
  await wait(1);
  await page.locator('#day').fill('2026-12-01');await page.locator('#day').dispatchEvent('change');await page.locator('#load').click();
  await wait(2);await settle(1,'新账日的核对结果');
  await page.locator('#bill-state').getByText('新账日的核对结果').waitFor();
  const ack=page.waitForResponse(r=>r.url()===pending[0].request().url());
  await settle(0,'旧账日的核对结果');await (await ack).finished();
  await page.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve))));
  assert.equal(await page.locator('#bill-state').innerText(),'新账日的核对结果');
 }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});

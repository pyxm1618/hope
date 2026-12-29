// Real H5 + local server/PG only; the test harness advances its synthetic clock.
const {chromium}=require('playwright'),fs=require('node:fs'),assert=require('node:assert/strict');
(async()=>{
 const origin=process.env.HOPE_BROWSER_ORIGIN, signal=process.env.HOPE_QUOTE_SIGNAL;
 const browser=await chromium.launch({executablePath:process.env.HOPE_CHROMIUM_EXECUTABLE,headless:true});
 try{
  const page=await browser.newPage({viewport:{width:375,height:750}});const posts=[],checks=[],pay=[];
  await page.route('**/*',route=>{if(new URL(route.request().url()).origin!==origin)return route.abort();return route.continue();});
  page.on('response',r=>{const path=new URL(r.url()).pathname;if(path==='/api/hope/orders' && r.request().method()==='POST')posts.push([r.status(),r.request().postDataJSON().checkout_intent]);if(path.startsWith('/api/hope/checkout/intents/'))checks.push(path);if(path.includes('/mock/pay-success/'))pay.push(path);});
  await page.goto(origin+'/h5?mock_openid=clock-quote-test');await page.locator('#view-home').waitFor();
  await page.goto(origin+'/h5/app?view=checkout');await page.locator('#j-confirm:enabled').waitFor();
  assert.doesNotMatch(await page.locator('#j-front').innerText(),/跨日|实际付款日|开封日/);
  await page.locator('#j-confirm').click();await page.locator('#j-show-terms').click();
  await page.locator('#j-quote-notice:visible').waitFor();
  assert.match(await page.locator('#j-quote-notice').innerText(),/跨日付款/);
  await page.locator('#agree-terms').check();
  fs.writeFileSync(signal+'.ready','1');
  for(let i=0;i<250&&!fs.existsSync(signal+'.advanced');i++)await new Promise(r=>setTimeout(r,20));
  assert(fs.existsSync(signal+'.advanced'));
  await page.locator('#btn-pay').click();
  const notice=page.locator('#j-refresh-notice:visible');await notice.waitFor();
  assert.match(await notice.innerText(),/已更新。请重新核对/);
  await page.locator('#j-front:visible #j-confirm:enabled').waitFor();
  assert.deepEqual(posts.map(x=>x[0]),[409]); assert(checks.some(p=>p.endsWith('/'+posts[0][1])));
  assert.equal(pay.length,0);
  await page.locator('#j-confirm').click();
  assert.equal(await page.locator('#agree-terms').isChecked(),false);
  await page.locator('#j-show-terms').click();await page.locator('#agree-terms').check();
  await page.locator('#btn-pay').click();
  await page.waitForFunction(()=>document.querySelector('#j-idea')?.offsetParent || document.querySelector('#pay-result')?.textContent.includes('送给朋友'));
  assert.equal(posts.length,2);assert.equal(posts[1][0],200);assert.equal(posts[0][1],posts[1][1]);
  assert.equal(pay.length,1);
 }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});

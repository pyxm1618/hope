'use strict';
// Fake local provider; the wall clock differs from the authority by several years.
const {chromium}=require('playwright'),assert=require('node:assert/strict');
const path=require('node:path'),fs=require('node:fs');
const root=path.resolve(__dirname,'../app/hope/static'),origin='https://local-activation.invalid';
(async()=>{
 const browser=await chromium.launch({headless:true,executablePath:process.env.HOPE_CHROMIUM_EXECUTABLE});
 try{
  const p=await browser.newPage(),errors=[];p.on('pageerror',e=>errors.push(e.message));
  await p.clock.install({time:new Date('2035-08-22T04:00:00Z')});let bound=false,applied=false;
  const stamps={expires_at:'2026-06-01T12:00:03Z',server_now:'2026-06-01T12:00:00Z'};
  await p.route('**/*',async r=>{
   const url=new URL(r.request().url());assert.equal(url.origin,origin);
   if(url.pathname==='/h5/activate')return r.fulfill({path:path.join(root,'code_activation.html'),contentType:'text/html'});
   if(url.pathname.startsWith('/h5/static/')){
    const file=path.resolve(root,url.pathname.slice(11));
    return file.startsWith(root+path.sep)&&fs.existsSync(file)?r.fulfill({path:file}):r.fulfill({status:404});
   }
   if(url.pathname==='/api/hope/session')return r.fulfill({json:{csrf:'synthetic'}});
   if(url.pathname.endsWith('/status'))return r.fulfill(bound?{json:{state:'BOUND'}}:applied?{json:{state:'PENDING'}}:{status:404,json:{}});
   if(url.pathname.endsWith('/preview'))return r.fulfill({json:{code:'SAMPLE',delivery_name:'合成验证',...stamps}});
   if(url.pathname.endsWith('/apply')){applied=true;return r.fulfill({json:{short_code:'123456',...stamps}});}
   return r.fulfill({status:404});
  });
  await p.goto(origin+'/h5/activate#SyntheticInvitation');
  await p.locator('#agree').check(); await p.locator('#apply').click();
  await p.waitForFunction(()=>document.querySelector('#private-code').textContent.includes('123456'));
  // Let the immediate post-apply refresh settle before advancing the clock.
  await p.waitForFunction(()=>document.querySelector('#apply').textContent.includes('再次'));
  assert(!await p.locator('#private-code').isHidden());bound=true;await p.clock.runFor(3100);
  await p.waitForFunction(()=>document.querySelector('#status').textContent.includes('已通过'));
  assert.equal(await p.locator('#private-code').textContent(),'');
  await p.clock.runFor(25000);assert.match(await p.locator('#status').textContent(),/已通过/);assert.deepEqual(errors,[]);
 }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});

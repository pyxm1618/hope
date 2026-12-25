'use strict';
const {chromium}=require('playwright'),assert=require('node:assert/strict');
const env=process.env,base=env.HOPE_BROWSER_ORIGIN;
assert.match(base,/^http:\/\/127\.0\.0\.1:\d+$/);
(async()=>{const br=await chromium.launch({headless:true,executablePath:env.HOPE_CHROMIUM_EXECUTABLE,args:['--mute-audio']});
try{
 const p=await br.newPage({viewport:{width:390,height:844},isMobile:true,hasTouch:true});p.setDefaultTimeout(7000);
 const path='/api/hope/experiences/'+env.EID+'/help';let posts=0,mode=env.MODE,outage=false,receipt;
 await p.route('**/*',async r=>{
  const u=new URL(r.request().url());if(u.origin!==base)return r.abort();
  if(u.pathname!==path)return r.continue();
  if(r.request().method()==='GET')return outage?r.fulfill({status:503,json:{detail:'合成读取失败'}}):r.continue();
  posts++;
  if(mode==='lost-unreceived'||mode==='lost-accepted')outage=true;
  if(mode==='lost-unreceived')return r.abort('failed');
  if(mode==='lost-accepted'){const res=await r.fetch();assert(res.ok());receipt=await res.json();return r.abort('failed')}
  return r.continue();
 });
 await p.goto(base+'/h5/c/'+encodeURIComponent(env.INV)+'?mock_openid=mock-support-friend');
 await p.getByRole('button',{name:'本笔求助与进度',exact:true}).first().click();
 const text=p.locator('#sheet-fields textarea'),note=p.locator('#sheet-note'),send=p.locator('#sheet-submit'),draft='合成求助：请核实这份邀请。';
 await text.fill(draft);
 const lost=p.waitForEvent('requestfailed',r=>new URL(r.url()).pathname===path&&r.method()==='POST');
 await send.click();await lost;
 await p.waitForFunction(()=>document.querySelector('#sheet-note')?.textContent.includes('尚不能确认')||!document.querySelector('#page-feedback').hidden);
 const owned=await(await p.request.get(base+path)).json();
 assert.equal(owned.items.length,mode==='lost-accepted'?1:0);
 assert.equal(await p.locator('#input-sheet').isVisible(),true,'lost receipt must preserve the owned help form');
 await note.filter({hasText:'尚不能确认这次求助是否受理'}).waitFor();
 assert.equal(await text.inputValue(),draft);assert.equal(posts,1);assert.equal(await text.evaluate(e=>e.readOnly),true);
 await send.click();await note.filter({hasText:'暂时无法核对原单'}).waitFor();assert.equal(posts,1);
 outage=false;await send.click();
 if(mode==='lost-accepted'){
   await p.locator('#input-sheet').waitFor({state:'hidden'});assert.equal(posts,1);
   await p.locator('#toast').filter({hasText:receipt.case_no}).waitFor();
 }else{
   await note.filter({hasText:'暂未发现这次求助'}).waitFor();assert.equal(posts,1);assert.equal(await text.inputValue(),draft);
   assert.equal(await text.evaluate(e=>e.readOnly),false);mode='normal';
   await send.click();await p.locator('#input-sheet').waitFor({state:'hidden'});assert.equal(posts,2);
 }
 const real=await(await p.request.get(base+path)).json();assert.equal(real.items.length,1);assert.equal(real.items[0].entries.filter(e=>e.body===draft).length,1);
}finally{await br.close()}
})().catch(e=>{console.error(e);process.exitCode=1});

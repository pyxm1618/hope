'use strict';
const {chromium}=require('playwright'),assert=require('node:assert/strict');
const env=process.env,base=env.HOPE_BROWSER_ORIGIN,mode=env.MODE;
assert.match(base,/^http:\/\/127\.0\.0\.1:\d+$/);
(async()=>{const br=await chromium.launch({headless:true,executablePath:env.HOPE_CHROMIUM_EXECUTABLE,args:['--mute-audio']});
try{
 const p=await br.newPage({viewport:{width:1440,height:970}});p.setDefaultTimeout(8000);
 const errors=[];p.on('pageerror',e=>errors.push(e.message));
 let received,release;const held=new Promise(r=>received=r),paused=new Promise(r=>release=r);
 const bodies=[];const path='/api/hope/admin/codes';
 await p.route('**/*',async r=>{
   const u=new URL(r.request().url());if(u.origin!==base)return r.abort();
   if(u.pathname!==path||r.request().method()!=='POST')return r.continue();
   bodies.push(r.request().postDataJSON());
   if(mode==='recovery-rejected'&&bodies.length===2)return r.fulfill({status:422,json:{detail:'合成原批次核对被拒绝'}});
   if(bodies.length!==1)return r.continue();
   if(mode==='unreceived')return r.abort('failed');
   const actual=await r.fetch();assert(actual.ok());received(await actual.json());
   if(mode==='inflight-edit'){await paused;return r.fulfill({response:actual});}
   return r.abort('failed');
 });
 await p.goto(base+'/previous-admin');await p.locator('#admin-password').fill(env.OPS_LOGIN);await p.locator('#admin-login button').click();await p.locator('#admin-workspace').waitFor();
 await p.locator('a[href="#ops-codes"]').first().click();await p.getByText('生成一批码',{exact:true}).click();
 const form=p.locator('#codes-create'),submit=form.getByRole('button',{name:'批量生成'}),notice=p.locator('#codes-create-status');
 const a={name:'核对甲组',location:'北门',prefix:'AA',count:1},b={name:'核对乙组',location:'南门',prefix:'BB',count:3};
 const fill=async input=>{for(const [k,v] of Object.entries(input))await form.locator('[name='+k+']').fill(String(v))};
 const values=()=>form.evaluate(f=>Object.fromEntries(new FormData(f)));
 const list=async name=>{const r=await p.request.get(base+path+'?batch='+encodeURIComponent(name));assert(r.ok());return (await r.json()).items};
 await fill(a);await submit.click();
 if(mode==='inflight-edit'){
   await held;await fill(b);const response=p.waitForResponse(r=>new URL(r.url()).pathname===path&&r.request().method()==='POST');
   release();await response;
   await notice.filter({hasText:'当前新填写尚未提交'}).waitFor();assert.equal(bodies.length,1);
   assert.equal((await values()).name,b.name);assert.equal((await list(a.name)).length,1);assert.equal((await list(b.name)).length,0);
 }else{
   await notice.filter({hasText:'未收到可核实的批次回执'}).waitFor();
   assert.equal((await list(a.name)).length,mode==='unreceived'?0:1);
   assert.equal(bodies.length,1);
   if(mode==='recovery-rejected'){
    let resp=p.waitForResponse(r=>new URL(r.url()).pathname===path&&r.request().method()==='POST');
    await submit.click();assert.equal((await resp).status(),422);
    await p.waitForFunction(()=>!document.querySelector('#codes-create button[type=submit]').disabled);
    resp=p.waitForResponse(r=>new URL(r.url()).pathname===path&&r.request().method()==='POST');
    await submit.click();assert((await resp).ok());
    await p.locator('#codes-status').getByText('已批量生成推广码',{exact:true}).waitFor();
    assert.deepEqual(bodies[1],bodies[0]);assert.deepEqual(bodies[2],bodies[0]);assert.equal((await list(a.name)).length,1);
    await fill(b);
   }else{
   if(mode==='exact-retry'){
    const response=p.waitForResponse(r=>new URL(r.url()).pathname===path&&r.request().method()==='POST');
    await submit.click();assert((await response).ok());
    await p.locator('#codes-status').getByText('已批量生成推广码',{exact:true}).waitFor();
    assert.deepEqual(bodies[1],bodies[0]);assert.equal((await list(a.name)).length,1);await p.close();return;
   }
   // Changing any one parameter must not reuse A's request id to claim B.
   for(const [k,v] of Object.entries(b)){
    await fill(a);await form.locator('[name='+k+']').fill(String(v));await submit.click();
    await notice.filter({hasText:'当前参数已改变；请先处理原批次'}).waitFor();
    assert.equal(bodies.length,1);assert.equal((await values())[k],String(v));
   }
   await fill(b);const response=p.waitForResponse(r=>new URL(r.url()).pathname===path&&r.request().method()==='POST');
   await notice.getByRole('button',{name:'核对并完成原批次'}).click();assert((await response).ok());
   await notice.filter({hasText:'已确认原批次'}).filter({hasText:'当前新填写尚未提交'}).waitFor();
   assert.deepEqual(bodies[1],bodies[0]);assert.equal((await list(a.name)).length,1);assert.equal((await list(b.name)).length,0);
   const kept=await values();for(const [k,v] of Object.entries(b))assert.equal(kept[k],String(v));
   }
 }
 const next=p.waitForResponse(r=>new URL(r.url()).pathname===path&&r.request().method()==='POST');
 await submit.click();const out=await next;assert(out.ok());const real=await out.json();assert.equal(real.items.length,3);
 await p.locator('#codes-status').getByText('已批量生成推广码',{exact:true}).waitFor();
 const last=bodies.at(-1);assert.notEqual(last.request_id,bodies[0].request_id);
 for(const [k,v] of Object.entries(b))assert.equal(last[k],v);
 assert.equal((await list(a.name)).length,1);assert.equal((await list(b.name)).length,3);
 assert.deepEqual(errors,[]);
}finally{await br.close()}
})().catch(e=>{console.error(e);process.exitCode=1});

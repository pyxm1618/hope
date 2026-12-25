'use strict';
const {chromium}=require('playwright'),assert=require('node:assert/strict');
const base=process.env.HOPE_BROWSER_ORIGIN,mode=process.env.MODE;
assert.match(base,/^http:\/\/127\.0\.0\.1:\d+$/);
(async()=>{const br=await chromium.launch({executablePath:process.env.HOPE_CHROMIUM_EXECUTABLE,headless:true,args:['--mute-audio']});
 try{for(const [role,identity,ref,caption] of [['buyer','test_buyer_a2',process.env.BUY,'提交申诉'],['vendor','test_seller_a',process.env.SELL,'提交反馈']]){
  const p=await br.newPage({viewport:{width:390,height:844},isMobile:true,hasTouch:true});p.setDefaultTimeout(9000);
  const errors=[];p.on('pageerror',e=>errors.push(e.message));
  const path='/api/hope/'+(role==='vendor'?'vendor/':'')+'orders/'+encodeURIComponent(ref)+'/case';
  let postMode=mode,readOutage=false,posts=0,receipt=null,received,deliver;
  const held=new Promise(r=>received=r),paused=new Promise(r=>deliver=r);
  await p.route('**/*',async r=>{
    const req=r.request(),u=new URL(req.url());if(u.origin!==base)return r.abort();
    if(u.pathname!==path)return r.continue();
    if(req.method()==='GET')return readOutage?r.fulfill({status:503,json:{detail:'合成读取失败'}}):r.continue();
    posts++;
    if(['accepted-outage','lost-accepted','lost-unreceived'].includes(postMode))readOutage=true;
    if(postMode==='lost-unreceived')return r.abort('failed');
    if(postMode==='definite-rejection')return r.fulfill({status:422,json:{detail:'合成明确拒绝'}});
    const actual=await r.fetch();assert(actual.ok());receipt=await actual.json();
    if(postMode==='lost-accepted'||postMode==='identity-change')return r.abort('failed');
    if(postMode==='hide-restore'){received();await paused;}
    return r.fulfill({response:actual});
  });
  await p.goto(base+'/h5?mock_openid='+identity);await p.waitForURL('**/h5/app**');
  await p.goto(base+'/h5/cases?'+new URLSearchParams({role,ref,mode:'submit'}));
  assert.equal((await p.request.get(base+'/api/hope/admin/reconciliation?day=2026-12-24')).status(),401);
  const input=p.getByRole('textbox',{name:'补充情况'}),send=p.getByRole('button',{name:caption,exact:true}),notice=p.locator('#notice'),retry=p.locator('#case-receipt-retry');
  const draft='隔离环境验收这笔售后，保留正文与受理号。';
  const history=async()=>{const r=await p.request.get(base+path);assert(r.ok());return (await r.json()).items};
  await input.fill(draft);
  if(mode==='accepted-outage'){
   await send.click();
   await notice.filter({hasText:'处理进度暂不可读取'}).waitFor();assert(receipt&&receipt.case_no);
   assert.match(await notice.innerText(),new RegExp(receipt.case_no));
   assert.equal(await send.isVisible(),false);assert.equal(await retry.isVisible(),true);
   assert.equal(await p.locator('#cases .j-case-item').count(),1);
   assert.equal(await p.getByRole('button',{name:role==='buyer'?'提出申诉':'新建反馈',exact:true}).count(),0);
   assert.equal(posts,1);
   readOutage=false;await retry.click();
   await retry.waitFor({state:'detached'});assert.equal(await notice.innerText(),'');
   const real=await history();assert.equal(real.length,1);assert.equal(real[0].case_no,receipt.case_no);
   assert.equal(await p.locator('#cases .j-case-item').evaluate((x,no)=>x.innerText.includes(no)||[...x.querySelectorAll('input[readonly]')].some(el=>el.value===no),receipt.case_no),true);
  }else if(mode==='lost-accepted'||mode==='lost-unreceived'){
   await send.click();await notice.filter({hasText:'尚不能确认这次提交是否受理'}).waitFor();
   assert.equal(await input.inputValue(),draft);assert.equal(await send.isDisabled(),true);assert.equal(await retry.isVisible(),true);
   assert.equal(await input.evaluate(x=>x.readOnly),true);
   assert.equal((await notice.innerText()).includes('已受理，编号'),false);
   const read=p.waitForResponse(r=>new URL(r.url()).pathname===path&&r.request().method()==='GET');
   // Both the notice recovery and seller's original bottom progress
   // control are genuine GET-only paths while the POST is uncertain.
   if(role==='vendor')await p.getByRole('button',{name:'查看处理进度',exact:true}).click();else await retry.click();
   assert.equal((await read).status(),503);await notice.filter({hasText:'暂时无法核对原单'}).waitFor();
   assert.equal(await input.inputValue(),draft);assert.equal(await send.isDisabled(),true);assert.equal(posts,1);
   readOutage=false;await retry.click();
   if(mode==='lost-accepted'){
    await notice.filter({hasText:'已在原单查到相同反馈'}).waitFor();
    assert.match(await notice.innerText(),new RegExp(receipt.case_no));assert.equal(await send.isVisible(),false);
    assert.equal(posts,1);const real=await history();assert.equal(real.length,1);assert.equal(real[0].case_no,receipt.case_no);assert.equal(real[0].entries.filter(e=>e.body===draft).length,1);
   }else{
    await notice.filter({hasText:'暂未发现这次填写的反馈'}).waitFor();
    assert.equal(await input.inputValue(),draft);assert.equal(await send.isEnabled(),true);assert.equal((await history()).length,0);
    postMode='normal';await send.click();await p.locator('#cases .j-case-item:visible').waitFor();
    assert.equal(posts,2);const real=await history();assert.equal(real.length,1);assert.equal(real[0].entries.filter(e=>e.body===draft).length,1);
   }
  }else if(mode==='identity-change'){
   await send.click();await notice.filter({hasText:'尚不能确认这次提交是否受理'}).waitFor();
   assert.equal(await input.inputValue(),draft);assert.equal(posts,1);
   // Replace the actual shared cookie without navigating this old surface;
   // foreground revalidation must discard its draft and recovery context.
   assert((await p.request.get(base+'/h5?mock_openid=synthetic-stranger-'+role)).ok());
   await p.evaluate(()=>{Object.defineProperty(document,'hidden',{configurable:true,get:()=>true});document.dispatchEvent(new Event('visibilitychange'))});
   await p.evaluate(()=>{Object.defineProperty(document,'hidden',{configurable:true,get:()=>false});document.dispatchEvent(new Event('visibilitychange'))});
   await p.locator('#case-gate').waitFor();
   await p.locator('#case-gate-status').filter({hasText:'身份已变化或会话失效'}).waitFor();
   assert.equal(await p.locator('#message').inputValue(),'');assert.equal(await p.locator('main').isVisible(),false);
   assert.equal(await p.locator('#case-receipt-retry').count(),0);
   assert.equal((await p.request.get(base+path)).status(),404);assert.equal(posts,1);
  }else if(mode==='preflight-failure'){
   readOutage=true;await send.click();
   await notice.filter({hasText:'尚未提交：暂时无法核对本单已有工单'}).waitFor();
   assert.equal(posts,0);assert.equal(await input.inputValue(),draft);assert.equal(await send.isEnabled(),true);
   readOutage=false;postMode='normal';await send.click();await p.locator('#cases .j-case-item:visible').waitFor();
   assert.equal(posts,1);assert.equal((await history()).length,1);
  }else if(mode==='definite-rejection'){
   await send.click();await notice.filter({hasText:'请检查填写内容与长度后再提交'}).waitFor();
   assert.equal(await input.inputValue(),draft);assert.equal(await send.isEnabled(),true);
   assert.equal((await history()).length,0);assert.equal(posts,1);
   assert(!((await notice.innerText()).includes('尚不能确认')));
   postMode='normal';await send.click();await p.locator('#cases .j-case-item:visible').waitFor();
   assert.equal(posts,2);assert.equal((await history()).length,1);
  }else{
   // Hold a successful server reply, hide/revalidate original session while
   // it is outstanding, then return. Neither stale UI nor second POST.
   await send.click();await held;
   await p.evaluate(()=>{Object.defineProperty(document,'hidden',{configurable:true,get:()=>true});document.dispatchEvent(new Event('visibilitychange'))});
   await p.locator('main').waitFor({state:'hidden'});
   await p.evaluate(()=>{Object.defineProperty(document,'hidden',{configurable:true,get:()=>false});document.dispatchEvent(new Event('visibilitychange'))});
   await p.locator('main').waitFor({state:'visible'});
   assert.equal(await send.isDisabled(),true);
   const done=p.waitForResponse(r=>new URL(r.url()).pathname===path&&r.request().method()==='POST');
   deliver();await done;
   await retry.click();await notice.filter({hasText:'已在原单查到相同反馈'}).waitFor();
   assert.match(await notice.innerText(),new RegExp(receipt.case_no));assert.equal(posts,1);assert.equal((await history()).length,1);
  }
  assert.deepEqual(errors,[]);
  await p.close();
 }}finally{await br.close()}
})().catch(e=>{console.error(e);process.exitCode=1});

'use strict';
const {chromium}=require('playwright'),assert=require('node:assert/strict');
const env=process.env,base=env.HOPE_BROWSER_ORIGIN,mode=env.MODE;
assert.match(base,/^http:\/\/127\.0\.0\.1:\d+$/);
(async()=>{const br=await chromium.launch({headless:true,executablePath:env.HOPE_CHROMIUM_EXECUTABLE,args:['--mute-audio']});
try{
 const admin=await br.newContext();
 const login=await admin.request.post(base+'/api/hope/admin/login',{headers:{Origin:base},data:{password:env.OPS_LOGIN}});assert(login.ok());
 const adminHeaders={Origin:base,'X-CSRF-Token':(await login.json()).csrf_token};
 const close=async no=>{
  const read=await admin.request.get(base+'/api/hope/admin/cases/'+no,{headers:adminHeaders});
  assert(read.ok());const {last_public_id}=await read.json();
  const r=await admin.request.post(base+'/api/hope/admin/cases/'+no,{headers:adminHeaders,data:{action:'STATUS',status:'CLOSED',last_public_id}});assert(r.ok());return r.json()};
 const configs=env.COMPANION?[['companion','mock-support-friend',env.EID,'EXPERIENCE_HELP']]:
  [['buyer','test_buyer_a2',env.BUY,'DELIVERY'],['vendor','test_seller_a',env.SELL,'NOT_RECEIVED']];
 for(const [role,identity,ref,reason] of configs){
  const p=await br.newPage({viewport:{width:390,height:844},isMobile:true,hasTouch:true});p.setDefaultTimeout(9000);
  const errors=[];p.on('pageerror',e=>errors.push(e.message));
  const companion=role==='companion',path=companion?'/api/hope/experiences/'+ref+'/help':'/api/hope/'+(role==='vendor'?'vendor/':'')+'orders/'+encodeURIComponent(ref)+'/case';
  let posts=0,lost=mode==='closed-missing'||mode==='open-duplicate'?'not-received':'received',receipt=null,reads=0;
  await p.route('**/*',async r=>{
   const u=new URL(r.request().url());if(u.origin!==base)return r.abort();
   if(u.pathname!==path)return r.continue();
   if(r.request().method()==='GET'){reads++;return r.continue()}
   posts++;
   if(lost==='not-received')return r.abort('failed');
   const actual=await r.fetch();assert(actual.ok());receipt=await actual.json();
   if(lost==='received')return r.abort('failed');
   return r.fulfill({response:actual});
  });
  await p.goto(base+'/h5?mock_openid='+identity);await p.waitForURL('**/h5/app**');
  const session=await(await p.request.get(base+'/api/hope/session')).json();
  const draft='合成同一原单原正文再次求助。';
  const create=await p.request.post(base+path,{headers:{Origin:base,'X-Hope-CSRF':session.csrf},data:{reason,message:draft}});
  assert(create.ok(),await create.text());const original=await create.json();
  if(mode!=='open-duplicate'){const closed=await close(original.case_no);assert.equal(closed.status,'CLOSED')}
  const history=async()=>{const r=await p.request.get(base+path);assert(r.ok());return (await r.json()).items};
  const before=(await history())[0];assert.equal(before.case_no,original.case_no);
  if(companion){
   await p.goto(base+'/h5/c/'+encodeURIComponent(env.INV)+'?mock_openid='+identity);
   await p.getByRole('button',{name:'本笔求助与进度',exact:true}).first().click();
   await p.locator('#sheet-submit').filter({hasText:'再次求助'}).click();
  }else await p.goto(base+'/h5/cases?'+new URLSearchParams({role,ref,mode:'submit'}));
  const input=companion?p.locator('#sheet-fields textarea'):p.locator('#message'),
   send=companion?p.locator('#sheet-submit'):p.locator('#case-send'),
   notice=companion?p.locator('#sheet-note'):p.locator('#notice');
  await input.fill(draft);const n0=reads;await send.click();
  await notice.filter({hasText:companion?'尚不能确认这次求助是否受理':'尚不能确认这次提交是否受理'}).waitFor();
  assert.equal(posts,1);const preflightRead=reads>n0;
  const actual=(await history())[0];assert.equal(actual.case_no,original.case_no);
  if(mode==='closed-missing'||mode==='open-duplicate'){
   assert.equal(actual.status,before.status);assert.deepEqual(actual.entries,before.entries);
  }else{
   assert.equal(actual.status,'SUBMITTED');assert(actual.entries.length>before.entries.length);
   assert(actual.entries.slice(before.entries.length).some(x=>x.kind==='STATUS'&&x.body==='REOPENED'));
   if(mode==='reclosed')assert.equal((await close(original.case_no)).status,'CLOSED');
  }
  const readBefore=reads;
  if(companion)await send.click();
  else if(role==='vendor')await p.getByRole('button',{name:'查看处理进度',exact:true}).click();
  else await p.locator('#case-receipt-retry').click();
  if(mode==='closed-missing'){
   await notice.filter({hasText:companion?'暂未发现这次求助':'暂未发现这次填写的反馈'}).waitFor();
   assert.equal(await input.inputValue(),draft);assert.equal(await input.evaluate(x=>x.readOnly),false);
   assert.equal(posts,1);assert(reads>readBefore);assert.equal((await history())[0].status,'CLOSED');
   assert.equal((await history())[0].entries.length,before.entries.length);
   // An explicit manual retry must now really reopen, using the original number.
   lost='normal';await send.click();
   if(companion)await p.locator('#input-sheet').waitFor({state:'hidden'});else await p.locator('#cases .j-case-item:visible').waitFor();
   const cur=(await history())[0];assert.equal(cur.case_no,original.case_no);assert.equal(cur.status,'SUBMITTED');assert(cur.entries.length>before.entries.length);assert.equal(posts,2);
  }else if(mode==='open-duplicate'){
   await notice.filter({hasText:'已有未结工单包含相同反馈'}).waitFor();
   assert.equal(posts,1);assert.equal((await history())[0].entries.length,before.entries.length);
   const same=await p.request.post(base+path,{headers:{Origin:base,'X-Hope-CSRF':session.csrf},data:{reason,message:draft}});
   assert(same.ok());assert.deepEqual((await same.json()).entries,before.entries);
  }else{
   const phrase=companion?'已在原单查到相同求助的新记录':'已在原单查到相同反馈的新记录';
   const result=companion?p.locator('#toast'):notice;
   await result.filter({hasText:phrase}).waitFor();assert.match(await result.innerText(),new RegExp(original.case_no));
   if(mode==='reclosed')assert.match(await result.innerText(),/现已结案/);
   assert.equal(posts,1);assert(reads>readBefore);
   const cur=(await history())[0];assert.equal(cur.status,mode==='reclosed'?'CLOSED':'SUBMITTED');assert(cur.entries.length>before.entries.length);
   if(role==='buyer')assert.equal(cur.appeal_no,original.appeal_no);
  }
  assert(preflightRead,'owned pre-submit baseline was actually read');assert.deepEqual(errors,[]);await p.close();
 }
 await admin.close();
}finally{await br.close()}
})().catch(e=>{console.error(e);process.exitCode=1});

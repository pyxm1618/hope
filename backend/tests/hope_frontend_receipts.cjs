'use strict';
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),{chromium}=require('playwright');
const base=process.env.HOPE_BROWSER_ORIGIN,mode=process.env.HOPE_RECEIPT_MODE;
assert.match(base,/^http:\/\/127\.0\.0\.1:\d+$/);
(async()=>{
 const browser=await chromium.launch({headless:true,executablePath:process.env.HOPE_CHROMIUM_EXECUTABLE,args:['--mute-audio']});
 try{
  const c=await browser.newContext({viewport:{width:390,height:693},isMobile:true,hasTouch:true,timezoneId:'Asia/Shanghai',reducedMotion:'reduce'});
  const p=await c.newPage();p.setDefaultTimeout(8500);await p.clock.install({time:new Date(process.env.HOPE_BROWSER_NOW)});
  let simulateWriteError=false,verifies=0,saves=0,replyWrites=0,gets=0,delivery,deleteReceipt,conflict=false,failedRead=false;
  const errors=[];p.on('pageerror',err=>errors.push(err.message));
  await c.route('**/*',async r=>{
   const url=new URL(r.request().url()),method=r.request().method();
   if(url.origin!==base)return r.abort();
   if(['unknown','lost-request','lost-save','phone-change'].includes(mode)&&url.pathname==='/api/hope/session'){
    const response=await r.fetch();return r.fulfill({response,json:{...await response.json(),mock:false}});
   }
   if(url.pathname==='/api/hope/sms/verify-code'){
    ++verifies;const response=await r.fetch();delivery=await response.json();
    return mode==='lost-request'?r.abort():r.fulfill({response});
   }
   if(url.pathname.endsWith('/sms-reminder')&&method==='POST'){
    ++saves;const response=await r.fetch();
    return mode==='lost-save'?r.abort():r.fulfill({response});
   }
   if(url.pathname.endsWith('/sms-reminder')&&method==='DELETE'){
    const response=await r.fetch();deleteReceipt=await response.json();return r.fulfill({response});
   }
   if(url.pathname.endsWith('/draft')&&method==='GET'){
    ++gets;
    if(mode==='reply-reload-failed'&&conflict&&!failedRead){failedRead=true;return r.abort();}
   }
   if(mode.startsWith('reply-reload')&&url.pathname.endsWith('/ai/turn')&&method==='POST'&&!conflict){
    conflict=true;return r.fulfill({status:409,contentType:'application/json',body:JSON.stringify({detail:'合成草稿版本变化，需重新核对'})});
   }
   if(url.pathname.endsWith('/reply')&&method==='PUT'){
    ++replyWrites;
    if(mode==='reply-rejected'&&simulateWriteError)return r.fulfill({status:503,contentType:'application/json',body:JSON.stringify({detail:'合成未提交'})});
    if(mode==='reply-lost'&&simulateWriteError){const actual=await r.fetch();assert.equal(actual.status(),200);return r.abort();}
   }
   return r.continue();
  });
  const btn=(root,name)=>root.getByRole('button',{name,exact:true});
  const stage=id=>p.locator('[data-design="'+id+'"]:visible').first();
  const visit=async u=>{await p.goto(base+'/h5?mock_openid='+u);await p.locator('#view-home').waitFor();};
  if(['unknown','lost-request','lost-save','phone-change'].includes(mode)){
   await visit('receipt-sms');await btn(p,'设置提醒').first().click();const d=stage('16');
   await btn(d,'开启短信提醒').click();const phone=d.locator('[type=tel]'),otp=d.locator('[autocomplete=one-time-code]'),get=d.locator('.ff-code-get'),submit=btn(d,'开启短信提醒'),status=d.getByRole('status');
   await phone.fill('13800000092');await get.click();
   await status.filter({hasText:mode==='unknown'?/渠道尚未确认/:mode==='lost-request'?/未确认验证码是否发出/:/验证码已发送/}).waitFor();
   assert.equal(delivery.delivery_status,mode==='unknown'?'UNKNOWN':'SENT');
   assert.equal(verifies,1);assert(await get.isDisabled());
   if(mode==='phone-change'){
    // Real input cannot submit a code under a changed number. Put the
    // original phone back: explicitly request again after cooldown.
    await phone.fill('13800000094');await otp.fill('123456');await submit.click();
    await status.filter({hasText:'请先为这个号码获取验证码'}).waitFor();assert.equal(saves,0);
    await phone.fill('13800000092');
    // Same number is no longer bound after editing; don't bypass service
    // cooldown. Close and re-open only for a separate controlled scenario.
    await btn(d,'暂不开启短信').click();await btn(d,'暂不设置').click();
    // The initial response case gets its own tracked real challenge in a
    // fresh modal; the server time remains fixed, so do not send a second.
    // Keep provider's first code and prove re-entry cannot submit without
    // explicit matching request. A distinct case below tests valid code.
    await btn(p,'设置提醒').first().click();await btn(d,'开启短信提醒').click();
    await phone.fill('13800000092');await otp.fill(fs.readFileSync(process.env.HOPE_SYNTHETIC_OTP,'utf8'));
    await submit.click();await status.filter({hasText:'请先为这个号码获取验证码'}).waitFor();assert.equal(saves,0);
    assert.deepEqual(errors,[]);return;
   }
   await otp.fill(fs.readFileSync(process.env.HOPE_SYNTHETIC_OTP,'utf8'));await submit.click();
   await d.getByText('已开启',{exact:true}).waitFor();assert.equal(saves,1);assert.equal(verifies,1);
  }else if(mode.startsWith('cancel')){
   await visit('receipt-cancel');let cancel,d;
   if(mode==='cancel'){
    await btn(p,'设置提醒').first().click();d=stage('16');cancel=btn(d,'取消短信提醒');
   }else{
    const more=p.getByLabel('更多操作').first();await more.waitFor();await more.click();
    cancel=btn(p,'取消短信提醒').first();
   }
   await cancel.waitFor();fs.writeFileSync(path.join(process.env.HOPE_SYNC_DIR,'open'),'yes');
   for(let i=0;i<140&&!fs.existsSync(path.join(process.env.HOPE_SYNC_DIR,'ready'));i++)await new Promise(r=>setTimeout(r,50));
   assert(fs.existsSync(path.join(process.env.HOPE_SYNC_DIR,'ready')));
   await cancel.click();
   if(mode==='cancel'){
    await d.getByRole('status').filter({hasText:/本次未取消.*已发送/}).waitFor();
    assert.equal(await d.getByText('已发送',{exact:true}).count(),1);
    assert.equal(await btn(d,'开启短信提醒').count(),0);
   }else await p.locator('#toast').filter({hasText:/本次未取消/}).waitFor();
   assert.equal(deleteReceipt.cancelled,false);assert.equal(deleteReceipt.phone_purged,true);
  }else if(mode.startsWith('reply')){
   await visit('receipt-reply-receiver');await btn(p,'继续写').first().click();
   const seal=p.locator('#j-studio-screen [data-j-act=seal]:visible'),reply=stage('24');
   await seal.click();await reply.waitFor();
   const text=reply.locator('#sheet-fields textarea'),signature=reply.locator('#sheet-fields input[type=text]');
   const body='把你最喜欢的花送到新家。',sign='旧同学';
   await text.fill(body);await signature.fill(sign);
   await btn(reply,'返回愿望').first().click();await p.locator('#j-wish').waitFor();
   await p.locator('#j-wish').fill('修改自己写给未来的愿望。');
   await seal.click();await reply.waitFor();
   assert.equal(await text.inputValue(),body);assert.equal(await signature.inputValue(),sign);assert(replyWrites>0);const persisted=replyWrites;
   if(mode==='reply-back'){
    await btn(reply,'返回愿望').first().click();await p.locator('#j-navigation summary').click();
    await p.locator('#j-navigation [data-nav=home]').click();
    await stage('27').waitFor();await btn(p,'继续写').first().click();await seal.click();await reply.waitFor();
    assert.equal(await text.inputValue(),body);assert.equal(await signature.inputValue(),sign);
    assert.equal(replyWrites,persisted);
   }else if(mode==='reply-restart'||mode.startsWith('reply-reload')){
    await btn(reply,'返回愿望').first().click();
    await p.locator('#j-studio-screen [data-j-act=feedback]').click();await p.locator('#j-feedback').waitFor();
    if(mode==='reply-restart'){
     await p.locator('.ws-more summary').click();
     await p.locator('[data-j-act=restart]:visible').click();await p.locator('#input-sheet[open] #sheet-submit').click();
     await p.locator('#j-idea').waitFor();await p.locator('#j-idea').fill('我已经想清楚，想每天坚持早睡。');
     await p.locator('[data-j-act=ask]:visible').click();await p.locator('#folio-consent').check();await p.locator('[data-j-act=ask]:visible').click();
     await p.locator('#j-wish').waitFor();
    }else{
     await p.locator('#j-feedback').fill('请再核对这次修改');
     await p.locator('[data-j-act=ask]:visible').click();await btn(p.locator('#input-sheet[open]'),'同意并发送').click();await stage('38').waitFor();
     await p.locator('[data-j-act=reload]:visible').click();
     if(mode==='reply-reload-failed'){
      await p.locator('#page-feedback:not([hidden]) #page-retry').click();assert(failedRead);
     }
     await p.locator('#j-feedback').waitFor();
     assert.equal(await p.locator('#j-feedback').inputValue(),'请再核对这次修改');
     await p.locator('[data-j-act=back]:visible').click();
     await p.locator('#j-wish').waitFor();
    }
    await seal.click();await reply.waitFor();
    assert.equal(await text.inputValue(),body);assert.equal(await signature.inputValue(),sign);
    assert.equal(replyWrites,persisted);
   }else{
    const before=gets;simulateWriteError=true;
    await text.fill(body+'再见。');
    await p.locator('#sheet-submit').click();
    if(mode==='reply-rejected'){
      await reply.getByText(/草稿暂未保存/).waitFor();
      assert.equal(await text.inputValue(),body+'再见。');
      assert.equal(await signature.inputValue(),sign);
      simulateWriteError=false;
      await p.locator('#sheet-submit').click();
    }
    await stage('25').waitFor();assert(gets>before);
    if(mode==='reply-lost')assert.equal(replyWrites,persisted+1);
    else assert(replyWrites>=persisted+2);
    assert.match(await stage('25').innerText(),/把你最喜欢的花送到新家。再见。/);
    // Returning to edit the now-confirmed reply keeps the persisted original.
    await btn(stage('25'),'修改祝福').click();await reply.waitFor();
    assert.equal(await text.inputValue(),body+'再见。');assert.equal(await signature.inputValue(),sign);
   }
  }else if(mode==='date'){
   await visit('receipt-date');await btn(p,'继续写').first().click();const when=stage('13').locator('.actions time'),rule=await when.locator('..').innerText(),exact=process.env.HOPE_DATE_EXACT==='1';
   assert.equal(await when.getAttribute('datetime'),process.env.HOPE_OPEN_DATE);
   if(exact)assert.match(rule,/明年今天/);else assert(!rule.includes('明年今天'));
   if(process.env.HOPE_BROWSER_NOW.startsWith('2027-01-01'))assert(!await stage('13').getByText('给明年的自己',{exact:true}).count());
   await p.locator('#j-studio-screen [data-j-act=seal]:visible').click();
   assert.match(await p.locator('#input-sheet[open]').innerText(),new RegExp(process.env.HOPE_OPEN_DATE));
  }else if(mode==='history'){
   const exact=process.env.HOPE_DATE_EXACT==='1';
   await visit('receipt-history-buyer');
   if(exact){await btn(stage('27'),'打开').click();const arrival=stage('28');await arrival.getByText(/一年了/).waitFor();await btn(arrival,'打开我的愿望').click();}
   else {
    const a=stage('27');await a.waitFor();const open=btn(a,'打开');if(await open.count()){await open.click();await stage('28').getByText(/好久不见/).waitFor();await btn(stage('28'),'打开我的愿望').click();}
    else await btn(a,'回看').click();
   }
   const w=stage('30');await w.waitFor();const label=await w.locator('small').first().innerText();
   if(exact)assert.equal(label,'一年前写给自己');else assert.match(label,/2026-12-31 写给自己/);
   await w.getByRole('button',{name:/份未拆/}).click();const list=stage('31');await list.waitFor();
   assert.match(await list.innerText(),/当时，有一个人惦记着你。/);assert.doesNotMatch(await list.innerText(),/一年前的今天/);
   assert.equal(await list.locator('.fa-letter time').textContent(),'2027.12.31');
  }
  assert.deepEqual(errors,[]);
 }finally{await browser.close();}
})().catch(err=>{console.error(err);process.exitCode=1;});

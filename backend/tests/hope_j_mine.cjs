'use strict';
// Fully local browser fixture; synthetic accounts only.
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const {chromium}=require('playwright');
const E=process.env, base=E.HOPE_BROWSER_ORIGIN;
assert.match(base,/^http:\/\/127\.0\.0\.1:\d+$/);
(async()=>{
const b=await chromium.launch({headless:true,executablePath:E.HOPE_CHROMIUM_EXECUTABLE,args:['--disable-dev-shm-usage']});
const errors=[];
async function page(path,u){
 const ctx=await b.newContext({viewport:{width:390,height:844},hasTouch:true,isMobile:true,locale:'zh-CN'});
 await ctx.route('**/*',r=>new URL(r.request().url()).origin===base?r.continue():(errors.push('outside network'),r.abort()));
 const p=await ctx.newPage();p.setDefaultTimeout(5000);p.on('pageerror',e=>errors.push(e.message));
 const uri=new URL(path,base);uri.searchParams.set('mock_openid',u);await p.goto(uri.href);return p;
}
async function shot(p,id){
 const target=p.locator('[data-j-page="'+id+'"]:visible').first();
 await target.waitFor();
 await p.evaluate(()=>document.fonts.ready);
 for(const w of [320,375,390,430]){
  await p.setViewportSize({width:w,height:844});assert(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'overflow '+id+' '+w);
  if(id==='33'){
    const sheet=await target.locator('.paper').boundingBox(),label=await target.locator('#consent').boundingBox();
    assert.ok(label.height>=44&&sheet.y+sheet.height+9<=label.y,'activation consent needs its own tap area');
  }
 }
 await p.setViewportSize({width:390,height:844});

 if(id==='34'){
   const square=target.locator('.j-qr-square').first(),image=square.locator('img');await image.evaluate(e=>e.decode());
   const [frame,png]=await Promise.all([square.boundingBox(),image.boundingBox()]);
   assert(frame.width>=81 && Math.abs(png.width/frame.width-1.8)<.01);
   assert.equal(await image.evaluate(e=>new URL(e.closest('a').href).pathname),await image.evaluate(e=>new URL(e.src).pathname));
   if(E.HOPE_VISUAL_DIR)await square.screenshot({path:path.join(E.HOPE_VISUAL_DIR,'code-34.png')});
 }
 if(E.HOPE_VISUAL_DIR)await target.screenshot({path:path.join(E.HOPE_VISUAL_DIR,'J'+id+'-390.png'),animations:'disabled'});
}
const tap=(p,t)=>p.getByRole('button',{name:t,exact:true}).first().click();
const text=(p,t)=>p.getByText(t,{exact:false}).first().waitFor();
try{
 if(E.PHASE==='archive-tabs'){
   const p=await page('/h5','archive-reader');
   const records=p.locator('.fa-records'),selected=p.locator('.fa-tabs [aria-pressed=true]');
   const verify=async(type,count)=>{
     assert.equal(await selected.getAttribute('data-filter'),type);
     assert.equal(await records.locator('[data-purchase]').count(),count);
     assert.equal(await records.locator('[data-purchase='+type+']').count(),count);
   };
   const turn=async(next)=>{
     await tap(p,next?'下一页':'上一页');
     await records.getByRole('button',{name:next?'上一页':'下一页',exact:true}).waitFor();
   };
   await selected.waitFor();assert.equal(await selected.getAttribute('data-filter'),'all');
   assert.equal(await records.locator('[data-purchase]').count(),40);
   await tap(p,'朋友送的');await p.locator('.fa-tabs [data-filter=gift][aria-pressed=true]').waitFor();
   await verify('gift',E.OLDER==='no-gift'?1:2);
   assert.equal(await records.getByText('下一页',{exact:true}).count(),0);
   await tap(p,'我买的');await p.locator('.fa-tabs [data-filter=own][aria-pressed=true]').waitFor();
   await verify('own',40);
   if(E.OLDER==='no-gift'){await turn(true);await verify('own',1);await turn(false);await verify('own',40);}
   await tap(p,'朋友送的');await p.locator('.fa-tabs [data-filter=gift][aria-pressed=true]').waitFor();
   await p.reload();await selected.waitFor();assert.equal(await selected.getAttribute('data-filter'),'all');
 }
 if(E.PHASE==='mixed-privacy'){
   const p=await page('/h5','mixed-browser');
   const archive=p.locator('[data-j-page="21"]'),requests=[];
   p.on('request',r=>{if(r.url().endsWith('/privacy/delete-mine'))requests.push(r.postDataJSON());});
   const verifyNoGlobal=async()=>{
     await archive.getByText('其他服务',{exact:true}).click();
     assert.equal(await archive.getByRole('button',{name:'删除我的私密愿望内容'}).count(),0);
     assert.equal(await p.locator('#btn-delete-mine').evaluate(el=>el.hidden),true);
   };
   const next=async()=>{
     await tap(p,'下一页');
     await archive.getByRole('button',{name:'上一页'}).waitFor();
     assert.equal(await archive.locator('.slip,.fa-slip').count(),1);
     await verifyNoGlobal();
     await archive.getByLabel('更多操作').click();
   };
   await verifyNoGlobal();
   assert.equal(await archive.locator('.slip,.fa-slip').count(),40);
   await next();
   const remove=archive.getByRole('button',{name:'申请删除本笔私密内容',exact:true});
   await remove.click();await p.locator('#sheet-cancel').click();
   assert.deepEqual(requests,[]);
   await remove.click();
   const submitted=p.waitForResponse(r=>r.url().endsWith('/privacy/delete-mine'));
   await p.locator('#sheet-submit').click();
   const result=await submitted;assert.equal(result.status(),200);
   const receipt=await result.json();
   assert.equal(receipt.status,'PENDING');assert.match(receipt.request_no,/^DEL/);
   const pending=archive.getByRole('button',{name:'已受理删除申请 '+receipt.request_no,exact:true});
   await pending.waitFor();assert(await pending.isDisabled());
   await tap(p,'上一页');await next();
   await pending.waitFor();assert(await pending.isDisabled());
   assert.deepEqual(requests,[{impact_acknowledged:true,experience_id:Number(E.OLDEST)}]);
 }
 if(E.PHASE==='case-history'){
   const p=await page('/h5','mine-j-buyer');
   const url=new URL('/h5/cases',base);url.search=new URLSearchParams({role:'buyer',mode:'progress',ref:E.REF});
   await p.goto(url.href);
   const stage=p.locator('[data-j-page="28"]:visible');
   const reply=stage.getByText('正在核对同一笔付款。',{exact:true});
   const original=stage.getByText('仅用于本地验收的申诉。',{exact:true});
   const history=stage.getByLabel('查看原始申诉与关联订单',{exact:true});
   await reply.waitFor();
   assert.equal(await original.isVisible(),false);
   for(const width of [320,390]){
     await p.setViewportSize({width,height:844});
     const source=stage.locator('details.j-case-event-source:not([open]) > summary');
     await source.scrollIntoViewIfNeeded();
     assert.ok(await source.evaluate(el=>{const r=el.getBoundingClientRect();
       const hit=(x,y)=>document.elementFromPoint(x,y)?.closest('summary')===el;
       return hit(r.left-6,r.top+r.height/2)&&hit(r.right+6,r.top+r.height/2)&&
          hit(r.left+r.width/2,r.top-6)&&hit(r.left+r.width/2,r.bottom+6);
     }),'44px source touch target stays centred over its visible mark');
     const [frame,home,other]=await Promise.all([stage.boundingBox(),
       stage.getByRole('button',{name:'我的订单',exact:true}).boundingBox(),
       stage.getByText('其他售后操作',{exact:true}).boundingBox()]);
     assert.ok(Math.abs(home.x+home.width/2-frame.x-frame.width/2)<.1);
     assert.ok(other.x>=home.x+home.width&&other.height>=44&&home.height>=44);
     await history.press('Enter');
     assert.equal(await original.isVisible(),true);
     assert.equal(await stage.locator('.j-case-original').getByText('关联订单 '+E.REF,{exact:true}).isVisible(),true);
     await history.press('Space');assert.equal(await original.isVisible(),false);
     assert.equal(await reply.isVisible(),true);
     assert.equal(await stage.getByText('仅运营可见的本地备注。',{exact:true}).count(),0);
   }
 }
 if(E.PHASE==='buyer'){
   const p=await page('/h5','mine-j-buyer');await shot(p,'21');
   assert(!await p.getByText('这是只在开封后显示的本地合成愿望',{exact:true}).count());
   await p.locator('[data-j-page="21"] .slip').filter({hasText:'已封存'}).locator('summary').click();
   await tap(p,'开封时发短信提醒我');await shot(p,'22');
   const reminder=p.locator('[data-j-page="22"]:visible');
   const requests=[];p.on('request',r=>{
     const path=new URL(r.url()).pathname;
     if(r.method()==='POST'&&(path.endsWith('/verify-code')||path.endsWith('/sms-reminder')))requests.push(r);
   });
   const phone=reminder.getByLabel('本人手机号',{exact:true});
   const code=reminder.getByLabel('验证码',{exact:true});
   assert.equal(await code.isVisible(),false);
   assert.equal(await reminder.getByRole('button',{name:'开启短信提醒'}).isDisabled(),true);
   for(const width of [320,390]){
     await p.setViewportSize({width,height:844});
     const chip=await reminder.getByRole('button',{name:'获取验证码',exact:true}).boundingBox();
     assert.ok(Math.abs(chip.width-80.75)<.1);
     assert.equal(requests.length,0);
   }
   await phone.fill('123');await tap(p,'获取验证码');
   assert.equal(await phone.evaluate(n=>n.validity.patternMismatch),true);
   assert.equal(requests.length,0,'an invalid, unconfirmed phone cannot request verification');
   await phone.fill('13800138000');
   assert.equal(requests.length,0,'editing alone does not request verification or enroll');
   const help=reminder.locator('.info'), status=reminder.locator('[role="status"]');
   const before=new Map();
   for(const width of [320,390]){
     await p.setViewportSize({width,height:844});
     before.set(width,await help.evaluate(el=>el.getBoundingClientRect().y));
   }
   await tap(p,'获取验证码');await text(p,'请使用 5 分钟内收到的验证码。');assert.doesNotMatch(await reminder.innerText(),/模拟|不发送真实短信/);
   assert.equal(requests.length,1);
   const confirm=reminder.getByRole('button',{name:'开启短信提醒',exact:true});
   assert.equal(await confirm.isDisabled(),true);
   for(const v of ['1','12345','abcdef']){
     await code.fill(v);
     assert.equal(await confirm.isDisabled(),true);
     assert.equal(requests.length,1,'incomplete or non-numeric OTP never reaches the verification service');
   }
   await code.fill('123456');assert.equal(await confirm.isEnabled(),true);
   await code.fill('');assert.equal(await confirm.isDisabled(),true);
   for(const width of [320,390]){
     await p.setViewportSize({width,height:844});
     const [a,b]=await Promise.all([status.boundingBox(),help.boundingBox()]);
     assert.ok(a.y+a.height<=b.y,'visible short feedback must not overlap the help card');
     assert.ok(Math.abs(await help.evaluate(el=>el.getBoundingClientRect().y)-before.get(width))<.1);
   }
   await p.setViewportSize({width:320,height:844});
   // Use a test-only same-origin stylesheet without relaxing the app CSP.
   const zoomStyles=base+'/__local-reminder-font.css';
   await p.route(zoomStyles,r=>r.fulfill({status:200,contentType:'text/css',
     body:'.j-sms-status{font-size:32px!important}'}),{times:1});
   const enlarged=await p.addStyleTag({url:zoomStyles});
   const [large,below]=await Promise.all([status.boundingBox(),help.boundingBox()]);
   assert.ok(large.height>50&&large.y+large.height<=below.y,'large wrapped feedback must stay in flow');
   await enlarged.evaluate(el=>el.remove());
   await p.setViewportSize({width:390,height:844});
   assert.ok(new URL(requests[0].url()).pathname.endsWith('/verify-code'));
   await code.fill(fs.readFileSync(E.OTP,'utf8'));
   await tap(p,'开启短信提醒');await p.locator('[data-j-page="21"]').getByText('已开启短信提醒',{exact:true}).waitFor();
   assert.equal(requests.length,2);
   assert.ok(new URL(requests[1].url()).pathname.endsWith('/sms-reminder'));
   await tap(p,'订单');await shot(p,'25');
   const row=p.locator('.slip').filter({has:p.locator('input[value="'+E.REF+'"]')});
   await row.getByLabel('查看完整订单编号 '+E.REF,{exact:true}).press('Enter');
   assert.equal(await row.getByRole('textbox',{name:'完整订单编号'}).inputValue(),E.REF);
   assert.equal(await row.getByText('支付时间：2026.12.24 21:30（北京时间）',{exact:true}).isVisible(),true);
   assert.equal(await row.getByText('12.24　21:30',{exact:true}).isVisible(),true);
   await row.getByRole('button',{name:'查看详情'}).click();await shot(p,'26');
   await p.locator('[data-j-page="26"]:visible').getByText('实付',{exact:true}).waitFor();
   const detail=p.locator('[data-j-page="26"]:visible');
   const complaint=detail.getByRole('link',{name:'申请售后',exact:true});
   const progress=detail.getByRole('link',{name:'查看进度',exact:true});
   for(const width of [320,390]){
     await p.setViewportSize({width,height:844});
     const [a,b]=await Promise.all([complaint.boundingBox(),progress.boundingBox()]);
     assert.ok(b.y>=a.y+a.height-.1,'real support controls do not overlap');
     assert.equal(new URL(await progress.getAttribute('href'),base).searchParams.get('ref'),E.REF);
     await progress.focus();assert.equal(await progress.evaluate(el=>el===document.activeElement),true);
   }
   for(const page of [detail]){
     const exact=page.getByRole('textbox',{name:'完整订单编号'});
     assert.equal(await exact.isVisible(),false);
     await page.getByLabel('查看完整订单编号',{exact:true}).press('Enter');
     assert.equal(await exact.inputValue(),E.REF);
     assert.equal(await exact.evaluate(el=>el.readOnly),true);
     await page.getByLabel('查看完整订单编号',{exact:true}).press('Space');
   }
   await p.getByRole('link',{name:'申请售后'}).click();await shot(p,'27');
   const m=p.locator('[data-j-page="27"]:visible');
   await m.getByLabel('查看完整订单编号',{exact:true}).press('Enter');
   assert.equal(await m.getByRole('textbox',{name:'完整订单编号'}).inputValue(),E.REF);
   await m.getByLabel('查看完整订单编号',{exact:true}).press('Space');
   const description=m.getByRole('textbox',{name:'补充情况'});
   for(const width of [320,390]){
     await p.setViewportSize({width,height:844});
     const branches=m.locator('.j-case-ref .ornament i[data-icon="branch"]');
     const sizes=await branches.evaluateAll(nodes=>nodes.map(n=>n.getBoundingClientRect().width));
     assert.ok(sizes.length===2&&sizes.every(x=>Math.abs(x-Math.min(53,Math.max(33,width*.127)))<.04));
     await description.fill('短说明');const short=await description.boundingBox();
     await description.fill('请核实原单情况。'.repeat(50));
     const large=await description.boundingBox();const note=await m.getByText(/请勿填写密码/).boundingBox();
     assert.ok(large.height>short.height+80&&note.y>=large.y+large.height);
     assert.ok(await description.evaluate(e=>e.scrollHeight<=e.clientHeight+1&&e.dataset.codepointMax==='1000'));
   }
   await tap(p,'疑似重复扣款');await p.locator('#message').fill('仅用于本地验收的申诉。');
   const sent=p.waitForResponse(r=>r.ok()&&r.request().method()==='POST'&&new URL(r.url()).pathname.endsWith('/case'));
   await tap(p,'提交');const ack=await sent;
   assert.equal(new URL(ack.url()).pathname,'/api/hope/orders/'+E.REF+'/case');
   assert.equal(ack.request().postDataJSON().reason,'DUPLICATE');
   const support=await ack.json();await text(p,'仅用于本地验收的申诉。');await shot(p,'28');
   const caseRef=p.getByLabel('查看完整受理编号',{exact:true});await caseRef.press('Enter');
   assert.equal(await p.getByRole('textbox',{name:'完整受理编号',exact:true}).inputValue(),support.case_no);
   await caseRef.press('Space');
   const other=p.getByText('其他售后操作',{exact:true});await other.press('Enter');
   const refresh=p.getByRole('button',{name:'查看进度',exact:true});
   const reload=p.waitForResponse(r=>r.ok()&&r.request().method()==='GET'&&new URL(r.url()).pathname.endsWith('/case'));
   await refresh.press('Enter');await reload;
   await p.waitForFunction(()=>document.activeElement===document.getElementById('refresh'));
   await p.getByRole('button',{name:'提出申诉',exact:true}).click();
   await p.locator('[data-j-page="27"]:visible').waitFor();
   assert.equal(await p.locator('#message').inputValue(),'');
   const shop=await page('/h5','mine-j-new-vendor');
   await shop.goto(base+'/h5/activate#'+E.TOKEN);await text(shop,'合成花摊');await shot(shop,'33');
   await shop.locator('#agree').check();await shop.locator('#apply').click();await text(shop,'仅向项目方提供核对码');
 }
 if(E.PHASE==='archive-four'){
   const p=await page('/h5','j-archive-four-owner');
   const archive=p.locator('[data-j-page="21"]:visible');
   const cards=archive.locator('.slip,.fa-slip');
   await archive.getByRole('button',{name:'查看纪念票',exact:true}).waitFor();
   assert.equal(await cards.count(),4);
   assert.deepEqual(await cards.locator('.archive-row > span').allTextContents(),['待填写','可以拆了','已开封','已封存']);
   for(const [caption,action] of [['已封存','查看纪念票'],['待填写','继续写'],['可以拆了','打开'],['已开封','回看']]){
     const card=cards.filter({has:p.getByText(caption,{exact:true})});
     await card.getByRole('button',{name:action,exact:true}).waitFor();
   }
   for(const w of [320,390]){
     await p.setViewportSize({width:w,height:844});await p.evaluate(()=>document.fonts.ready);
     const heights=await cards.evaluateAll(ns=>ns.map(n=>n.getBoundingClientRect().height));
     const referenceHeight=w===320?93.390625:95;
     assert.ok(heights.every(n=>Math.abs(n-referenceHeight)<.05),'closed archive card height at '+w+': '+heights);
   }
   await shot(p,'21');
   // Test actual targets, not just painted dots. Repeat with larger text, on every card.
   const targetSizes=async()=>{
     for(const width of [320,390]){
       await p.setViewportSize({width,height:width===320?693:844});
       for(const card of await cards.all()){
         await card.scrollIntoViewIfNeeded();
         const metrics=await card.evaluate(el=>{
           const more=el.querySelector('.j-more > summary'),main=el.querySelector('.j-inline-link');
           const m=more.getBoundingClientRect(),a=main.getBoundingClientRect(),after=getComputedStyle(main,'::after');
           const x=a.x+parseFloat(after.left),y=a.y+parseFloat(after.top);
           const w=a.width-parseFloat(after.left)-parseFloat(after.right),h=a.height-parseFloat(after.top)-parseFloat(after.bottom);
           const hit=(node,x,y,w,h)=>[[.04,.04],[.96,.04],[.04,.96],[.96,.96],[.5,.5]]
             .every(([dx,dy])=>node.contains(document.elementFromPoint(x+dx*w,y+dy*h)));
           return {sizes:[m.width,m.height,w,h],separate:m.bottom<=y||y+h<=m.top||m.right<=x||x+w<=m.left,
             more:hit(more,m.x,m.y,m.width,m.height),main:hit(main,x,y,w,h),action:main.textContent};
         });
         assert.ok(metrics.sizes.every(v=>v>=44)&&metrics.separate&&metrics.more&&metrics.main,
           width+'px: touch areas '+JSON.stringify(metrics));
       }
     }
   };
   await targetSizes();
   const largeURL=base+'/__local-large-archive-controls.css';
   await p.route(largeURL,r=>r.fulfill({status:200,contentType:'text/css',
     body:'.archive .slip :is(.j-more > summary,.j-inline-link,.archive-row){font-size:24px!important}'}),{times:1});
   const large=await p.addStyleTag({url:largeURL});
   await targetSizes();await large.evaluate(el=>el.remove());
   const sealed=cards.filter({has:p.getByText('已封存',{exact:true})});
   const more=sealed.getByLabel('更多操作',{exact:true});
   await more.focus();await p.keyboard.press('Enter');
   await sealed.getByRole('button',{name:'开封时发短信提醒我'}).waitFor();
   await sealed.getByRole('button',{name:'保存我的回访凭证'}).waitFor();
   await more.press('Space');
   const menus=archive.getByText('其他服务',{exact:true});
   await menus.focus();await p.keyboard.press('Enter');
   await archive.getByRole('button',{name:'删除我的私密愿望内容'}).waitFor();
   assert.equal(await archive.getByRole('button',{name:'我的摊位',exact:true}).count(),0);
   const delivery=p.waitForRequest(r=>new URL(r.url()).pathname.endsWith('/sent'));
   await archive.locator('footer').getByRole('button',{name:'我送出的愿望',exact:true}).click();
   assert.equal(new URL((await delivery).url()).pathname,'/api/hope/experiences/'+E.SENT_EXP+'/sent');
   const empty=await page('/h5','j-archive-four-empty');
   await empty.locator('[data-design="27"]').getByText('还没有愿望记录。',{exact:true}).waitFor();
   await tap(empty,'去许愿');
   await empty.locator('[data-j-page="01"]:visible').waitFor();
 }
 if(E.PHASE==='open'){
   const p=await page('/h5','mine-j-buyer');await tap(p,'打开');await shot(p,'23');
   assert(!await p.getByText('这是只在开封后显示的本地合成愿望',{exact:true}).count());
   await tap(p,'打开这份礼物');await text(p,'这是只在开封后显示的本地合成愿望');
   await p.getByRole('button',{name:/记录结果/}).first().click();await shot(p,'24');
   await p.setViewportSize({width:320,height:693});
   const later=p.locator('[data-j-page="24"] textarea');
   const empty=await later.evaluate(el=>el.getBoundingClientRect().height);
   const reflection='这一段本地感想用来验证真实长文可书写和回读。\n'.repeat(12);
   await later.fill(reflection);
   assert.equal(await later.inputValue(),reflection);
   assert.ok((await later.boundingBox()).height>empty);
   await later.fill('');assert.ok(Math.abs((await later.boundingBox()).height-empty)<1);
   await p.setViewportSize({width:390,height:844});
   await tap(p,'仍在努力');await later.fill('这是一条本地合成结局记录。');
   await tap(p,'保存这段后来');await text(p,'这是一条本地合成结局记录。');
 }
 if(E.PHASE==='vendor'){
   const p=await page('/vendor','test_seller_a');await text(p,'模拟花摊');await shot(p,'34');
   let resume,entered,held=false;
   const waiting=new Promise(r=>entered=r), gate=new Promise(r=>resume=r);
   const route='**/api/hope/vendor/dashboard?*';
   await p.route(route,async r=>{
     if(!held&&new URL(r.request().url()).searchParams.get('period')==='all'){
       held=true;entered();await gate;
       try{await r.continue();}catch(_){/* Superseded poll was cancelled by the real route transition. */}
     }else await r.continue();
   });
   await tap(p,'累计');await waiting;
   // User taps before the selected-period read resolves. Never drill into the old shown day.
   const next=p.waitForRequest(r=>new URL(r.url()).pathname==='/api/hope/vendor/dashboard');
   const actual=p.waitForResponse(r=>r.ok()&&new URL(r.url()).pathname==='/api/hope/vendor/dashboard');
   await tap(p,'查看推广订单');const request=await next;resume();
   assert.equal(new URL(request.url()).searchParams.get('period'),'all');
   await p.unroute(route);
   await p.locator('[data-j-page="35"]:visible').getByText(/合计到账 ¥/).waitFor();
   await shot(p,'35');
   const show=p.locator('[data-j-page="35"] .slip');
   assert.equal(await show.count(),2);
   const data=await (await actual).json();
   const expose=show.first().locator('.j-order-disclosure > summary');
   await expose.focus();await p.keyboard.press('Enter');
   const exactId=show.first().getByRole('textbox',{name:'完整查询编号'});
   assert.equal(await exactId.inputValue(),data.orders[0].order_ref);
   const feedback=show.first().getByRole('link',{name:'反馈或查看工单'});
   assert.equal(new URL(await feedback.getAttribute('href'),base).searchParams.get('ref'),data.orders[0].case_ref);
   await feedback.click();assert.equal(new URL(p.url()).searchParams.get('ref'),data.orders[0].case_ref);
   const ranged=await page('/vendor','test_seller_a');
   await ranged.getByRole('heading',{name:'模拟花摊',exact:true}).waitFor();
   let finishRange,markRange,heldRange=false;
   const rangeReady=new Promise(resolve=>{markRange=resolve;});
   const rangeGate=new Promise(resolve=>{finishRange=resolve;});
   await ranged.route(route,async r=>{
     if(!heldRange&&new URL(r.request().url()).searchParams.get('period')==='custom'){
       heldRange=true;markRange();await rangeGate;
       try{await r.continue();}catch(_){/* First custom request was superseded. */}
     }else await r.continue();
   });
   await tap(ranged,'自选时段');
   const rangeForm=ranged.getByRole('dialog');
   await rangeForm.getByLabel('开始日',{exact:true}).fill('2026-12-24');
   await rangeForm.getByLabel('结束日（含）',{exact:true}).fill('2026-12-25');
   await rangeForm.getByRole('button',{name:'查询',exact:true}).click();
   await rangeReady;
   const drill=ranged.waitForRequest(r=>new URL(r.url()).pathname==='/api/hope/vendor/dashboard');
   await tap(ranged,'查看推广订单');
   const used=new URL((await drill).url()).searchParams;finishRange();
   assert.deepEqual([used.get('period'),used.get('start'),used.get('end')],['custom','2026-12-24','2026-12-25']);
   await ranged.locator('[data-j-page="35"]:visible').waitFor();
   assert.equal(await ranged.locator('[data-j-page="35"] .j-order-disclosure').count(),2);
   const filteredResponse=()=>ranged.waitForResponse(r=>{
     const u=new URL(r.url()), q=u.searchParams;
     return r.ok()&&u.pathname==='/api/hope/vendor/dashboard'&&q.get('period')==='custom'
       &&q.get('start')==='2026-12-24'&&q.get('end')==='2026-12-25'&&q.get('payout')==='CANCELLED';
   });
   const filtered=filteredResponse();
   await ranged.getByLabel('筛选佣金状态').selectOption('CANCELLED');
   await filtered;
   const restored=filteredResponse();
   await ranged.evaluate(()=>{
     window.dispatchEvent(new PageTransitionEvent('pagehide',{persisted:true}));
     window.dispatchEvent(new PageTransitionEvent('pageshow',{persisted:true}));
   });
   await restored;
   assert.equal(await ranged.getByLabel('筛选佣金状态').inputValue(),'CANCELLED');
   assert.equal(new URL(ranged.url()).searchParams.has('start'),false);
   assert.deepEqual(await ranged.evaluate(()=>Object.keys(history.state).sort()),['hopePage','hopeView']);
   const orderList=ranged.locator('[data-j-page="35"]:visible');
   await ranged.getByLabel('筛选佣金状态').selectOption('');
   await orderList.locator('.j-order-disclosure').first().waitFor();
   assert.equal(await orderList.locator('.j-order-disclosure').count(),2);
   await tap(ranged,'自选时段');
   const invalidForm=ranged.getByRole('dialog');
   await invalidForm.getByLabel('开始日',{exact:true}).fill('2026-12-25');
   await invalidForm.getByLabel('结束日（含）',{exact:true}).fill('2026-12-24');
   const rejected=ranged.waitForResponse(r=>r.status()===422&&new URL(r.url()).pathname==='/api/hope/vendor/dashboard');
   await invalidForm.getByRole('button',{name:'查询',exact:true}).click();await rejected;
   const editRange=ranged.getByRole('button',{name:'修改日期',exact:true});
   await editRange.waitFor();
   const prior=orderList.locator('.j-order-disclosure > summary').first();
   assert.equal(await prior.evaluate(el=>Boolean(el.closest('[inert]'))),true);
   await prior.evaluate(el=>el.focus());
   assert.equal(await prior.evaluate(el=>el===document.activeElement),false);
   assert.equal(await ranged.getByRole('button',{name:'重试',exact:true}).count(),0);
   await editRange.click();
   const corrected=ranged.getByRole('dialog');
   assert.equal(await corrected.getByLabel('开始日',{exact:true}).inputValue(),'2026-12-25');
   assert.equal(await corrected.getByLabel('结束日（含）',{exact:true}).inputValue(),'2026-12-24');
   await corrected.getByLabel('开始日',{exact:true}).fill('2026-12-24');
   await corrected.getByLabel('结束日（含）',{exact:true}).fill('2026-12-25');
   const correctedResponse=ranged.waitForResponse(r=>r.ok()&&new URL(r.url()).pathname==='/api/hope/vendor/dashboard');
   await corrected.getByRole('button',{name:'查询',exact:true}).click();await correctedResponse;
   await editRange.waitFor({state:'hidden'});
   // A request hiding its recovery buttons does not authorize the stale
   // rows. Wait for the freshly rendered order panel and its operable controls.
   const updatedList=ranged.locator('#vendor-body > :not([inert]):not([aria-busy]) [data-j-page="35"]:visible');
   await updatedList.locator('.j-order-disclosure > summary').first().waitFor();
   assert.equal(await prior.evaluate(el=>Boolean(el.closest('[inert]'))),false);
   assert.equal(await updatedList.locator('.j-order-disclosure').count(),2);
   const q=await page('/vendor','test_seller_b');await tap(q,'查看推广订单');await tap(q,'查看待核实佣金');await shot(q,'36');
   assert(!await q.getByText('模拟花摊',{exact:true}).count());
   const expected=(await (await q.request.get(base+'/api/hope/vendor/dashboard?period=today')).json()).orders[0];
   const showReference=q.locator('[data-j-page="36"] .j-issue-ref summary');await showReference.focus();await q.keyboard.press('Enter');
   const full=q.getByRole('textbox',{name:'完整查询编号'});assert.equal(await full.inputValue(),expected.order_ref);
   await full.focus();assert.equal(await full.evaluate(el=>el.readOnly&&el.selectionStart===0&&el.selectionEnd===el.value.length),true);
   const pendingFeedback=q.getByRole('link',{name:'反馈或查看工单'});
   assert.equal(new URL(await pendingFeedback.getAttribute('href'),base).searchParams.get('ref'),expected.case_ref);
   await pendingFeedback.click();await tap(q,'新建反馈');
   const message=q.locator('#message'),feedbackBoundary='🔎'+'反馈'.repeat(497)+'待办137';assert.equal([...feedbackBoundary].length,1000);
   await message.focus();await q.keyboard.insertText(feedbackBoundary);assert.equal(await message.inputValue(),feedbackBoundary);
   await message.fill(feedbackBoundary+'另');assert.equal(await message.evaluate(e=>e.validity.valid),false);await tap(q,'提交反馈');assert.equal(await message.inputValue(),feedbackBoundary+'另');
   await message.fill(feedbackBoundary);const filed=q.waitForResponse(r=>r.ok()&&r.request().method()==='POST'&&r.url().endsWith('/case'));await tap(q,'提交反馈');assert.equal((await filed).request().postDataJSON().message,feedbackBoundary);await text(q,feedbackBoundary);
 }
 assert.deepEqual(errors,[]);
}finally{await b.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});

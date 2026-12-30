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
 // The POST receipt and the refreshed case use two different page-28 nodes.
 // Only the authenticated read adds the reply form to this open case.
 if(id==='28')await target.locator('.j-case-follow').waitFor();
 await p.evaluate(()=>document.fonts.ready);
 for(const w of [320,375,390,430]){
  await p.setViewportSize({width:w,height:844});assert(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'overflow '+id+' '+w);
  if(['25','26','27','28'].includes(id)){
    // Wait for the viewport, never for the expected control dimensions.
    await p.waitForFunction(width=>innerWidth===width,w);
    await p.evaluate(()=>new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(done))));
    const back=await target.locator('.ui-back').evaluate(el=>{
      const style=getComputedStyle(el),r=el.getBoundingClientRect();
      return {connected:el.isConnected,viewport:innerWidth,width:r.width,height:r.height,
        borderWidth:style.borderWidth,outlineStyle:style.outlineStyle,boxShadow:style.boxShadow,
        backgroundImage:style.backgroundImage,backgroundColor:style.backgroundColor};
    });
    assert(back.connected&&back.viewport===w&&back.borderWidth==='0px'&&back.outlineStyle==='none'&&
      back.boxShadow==='none'&&back.backgroundImage==='none'&&back.backgroundColor==='rgba(0, 0, 0, 0)'&&
      back.width>=44&&back.height>=44,'frameless back target '+id+' '+w+' '+JSON.stringify(back));
  }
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
   const records=p.locator('.wish-pages');
   const verify=async(total,gifts)=>{
     await records.locator('.wish-leaf').first().waitFor();
     assert.equal(await p.locator('.fa-tabs,#hope-tabs').count(),0);
     assert.equal(await records.locator('.wish-leaf').count(),total);
     assert.equal(await records.getByText('朋友送给你的礼物',{exact:true}).count(),gifts);
     assert.equal(await records.getByRole('button',{name:'继续写',exact:true}).count(),total);
     assert.equal(await records.getByRole('button',{name:'送礼物给朋友',exact:true}).count(),total-gifts);
   };
   const turn=async(next)=>{
     await tap(p,next?'下一页':'上一页');
     await records.getByRole('button',{name:next?'上一页':'下一页',exact:true}).waitFor();
   };
   await verify(40,1);
   assert.equal(await records.locator('.wish-index,.wish-privacy').count(),0);
   await turn(true);await verify(2,E.OLDER==='no-gift'?0:1);
   await turn(false);await verify(40,1);
   await p.reload();await verify(40,1);
 }
 if(E.PHASE==='mixed-privacy'){
   const p=await page('/h5','mixed-browser');
   await p.locator('.wish-book').waitFor();
   assert.equal(await p.locator('.wish-book .j-scoped-privacy,.wish-book .fa-tabs').count(),0);
   assert.equal(await p.locator('.wish-book [href="/h5/privacy"],.wish-index').count(),0);
   await p.goto(base+'/h5/privacy');
   assert.equal(await p.getByRole('link',{name:'管理提醒与个人信息',exact:true}).count(),0);
   // Direct internal route coverage is independent of the public notice.
   await p.goto(base+'/h5/app?view=privacy');
   const archive=p.locator('#view-privacy'),requests=[];
   await archive.locator('.privacy-item').first().waitFor();
   p.on('request',r=>{if(r.url().endsWith('/privacy/delete-mine'))requests.push(r.postDataJSON());});
   const verifyNoGlobal=async()=>{
     assert.equal(await archive.getByRole('button',{name:'删除我的私密愿望内容'}).count(),0);
     assert.equal(await p.locator('#btn-delete-mine').count(),0);
   };
   const next=async()=>{
     await tap(p,'下一页');
     await archive.getByRole('button',{name:'上一页'}).waitFor();
     assert.equal(await archive.locator('.privacy-item').count(),1);
     await verifyNoGlobal();
   };
   await verifyNoGlobal();
   assert.equal(await archive.locator('.privacy-item').count(),40);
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
     assert.equal(await stage.getByText('其他售后操作',{exact:true}).count(),0);
     assert.equal(await stage.locator('.actions:visible,#refresh:visible').count(),0);
     assert((await stage.getByRole('button',{name:'发送',exact:true}).boundingBox()).height>=44);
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
   await tap(p,'订单');await shot(p,'25');
   const row=p.locator('.slip').filter({hasText:E.REF});
   await row.locator('.j-order-number').waitFor();
   assert.equal(await row.locator('.j-order-number').innerText(),E.REF);
   assert.equal(await row.locator('.j-order-date').innerText(),'2026.12.24');
   assert.equal(await row.locator('details,input').count(),0);
   assert.doesNotMatch(await row.innerText(),/人/);
   await row.getByRole('button',{name:'查看详情'}).click();await shot(p,'26');
   await p.locator('[data-j-page="26"]:visible').getByText('实付',{exact:true}).waitFor();
   const detail=p.locator('[data-j-page="26"]:visible');
   assert.equal(await detail.locator('.legal-row,[data-legal]').count(),0);
   const complaint=detail.getByRole('link',{name:'申请售后',exact:true});
   assert.equal(await detail.locator('.j-open-progress').count(),0);
   await detail.getByRole('button',{name:'赠送给好友'}).waitFor();
   for(const width of [320,360,375,390,414,430]){
     await p.setViewportSize({width,height:740});
     const id=detail.locator('.j-order-number');
     assert.equal(await id.innerText(),E.REF);
     assert(await id.evaluate(el=>el.scrollWidth<=el.clientWidth+1&&el.clientHeight<parseFloat(getComputedStyle(el).lineHeight)*1.5));
     assert.equal(new URL(await complaint.getAttribute('href'),base).searchParams.get('ref'),E.REF);
     await complaint.focus();assert(await complaint.evaluate(el=>el===document.activeElement));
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
     await description.fill('请核实原单情况。'.repeat(34));
     const large=await description.boundingBox();const note=await m.getByText(/请勿填写密码/).boundingBox();
     assert.ok(large.height>short.height+80&&note.y>=large.y+large.height);
     assert.ok(await description.evaluate(e=>e.scrollHeight<=e.clientHeight+1&&e.dataset.codepointMax==='300'));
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
   assert.equal(await p.getByText('其他售后操作',{exact:true}).count(),0);
   assert.equal(await p.getByRole('button',{name:/^(查看进度|刷新)$/}).count(),0);
   assert.equal(await p.locator('[data-j-page="28"] .actions:visible').count(),0);
   await p.getByRole('button',{name:'返回原单'}).click();
   await detail.getByRole('link',{name:'售后进度',exact:true}).waitFor();
   assert.equal(await complaint.count(),0);
   const reload=p.waitForResponse(r=>r.ok()&&r.request().method()==='GET'&&new URL(r.url()).pathname.endsWith('/case'));
   await detail.getByRole('link',{name:'售后进度',exact:true}).click();await reload;
   await text(p,'仅用于本地验收的申诉。');
   const shop=await page('/h5','mine-j-new-vendor');
   await shop.goto(base+'/h5/activate#'+E.TOKEN);await text(shop,'合成花摊');await shot(shop,'33');
   await shop.locator('#agree').check();await shop.locator('#apply').click();await text(shop,'仅向项目方提供核对码');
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

'use strict';
const assert=require('node:assert/strict'),{chromium}=require('playwright');
const base=process.env.HOPE_BROWSER_ORIGIN,mode=process.env.HOPE_IDENTITY_MODE,exp=Number(process.env.HOPE_EXP);
assert.match(base,/^http:\/\/127\.0\.0\.1:\d+$/);
(async()=>{
 const browser=await chromium.launch({headless:true,executablePath:process.env.HOPE_CHROMIUM_EXECUTABLE,args:['--mute-audio']});
 try{
  const c=await browser.newContext({viewport:{width:390,height:693},isMobile:true,hasTouch:true,timezoneId:'Asia/Shanghai',reducedMotion:'reduce'});
  const p=await c.newPage();p.setDefaultTimeout(8000);await p.clock.setFixedTime(new Date(process.env.HOPE_BROWSER_NOW));
  let swapped=false;const errors=[],requests=[];p.on('pageerror',e=>errors.push(e.message));p.on('request',r=>requests.push({method:r.method(),path:new URL(r.url()).pathname,query:new URL(r.url()).search}));
  await c.route('**/*',async r=>{
   const url=new URL(r.request().url());if(url.origin!==base)return r.abort();
   if(mode==='identity-switch'&&!swapped&&url.pathname==='/api/hope/wishes/mine'&&url.searchParams.get('experience_id')===String(exp)){
    // Real same-browser concurrent identity switch after the original invite
    // preview has succeeded. The old page must fail its own identity recheck.
    swapped=true;const oldReceipt=await r.fetch(),other=await c.newPage();
    await other.goto(base+'/h5?mock_openid=identity-stranger');
    await other.locator('[data-design="27"]:visible').waitFor();await other.close();
    return r.fulfill({response:oldReceipt});
   }
   if(mode==='mismatch'&&url.pathname==='/api/hope/wishes/mine'&&url.searchParams.get('experience_id')===String(exp)){
    // Controlled negative: a mismatched receipt from an intermediary must
    // never surface a different seat's authorized-looking record. Keep all
    // other HTTP unchanged; this fixture is not production or another user.
    const response=await r.fetch(),data=await response.json();
    return r.fulfill({response,json:{...data,items:data.items.map(x=>({...x,my_seat_id:x.my_seat_id+100000,unlock_date:'2099-01-01'}))}});
   }
   return r.continue();
  });
  const st=id=>p.locator('[data-design="'+id+'"]:visible').first(),btn=(root,name)=>root.getByRole('button',{name,exact:true});
  const text=async(root,pattern)=>root.getByText(pattern).first().waitFor();
  const writes=()=>requests.filter(r=>r.method==='POST');
  const opens=()=>writes().filter(r=>/\/open$|\/letters\/\d+\/read$/.test(r.path));
  const inBounds=async()=>{for(const width of [320,390]){await p.setViewportSize({width,height:693});assert(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));}};
  if(mode==='manage'){
   await p.goto(base+'/h5?mock_openid=identity-buyer');const a=st('27');await a.waitFor();
   let nav=a.getByRole('button',{name:/^(我的邀请|历史邀请|送礼物给朋友)$/}).first();if(!await nav.isVisible())await a.getByText('更多操作',{exact:true}).click();await nav.click();await st('26').waitFor();
   const sent=async()=>{const r=await p.request.get(base+'/api/hope/experiences/'+exp+'/sent');assert(r.ok());return (await r.json()).seats};
   const rows=await sent(),same=rows.filter(x=>x.display_label==='小李'),unique=rows.find(x=>x.display_label==='独名');
   assert.equal(same.length,2);assert.notEqual(same[0].invite_id,same[1].invite_id);
   const cards=st('26').locator('.ff-record').filter({hasText:'小李'});
   assert.equal(await cards.count(),2);
   for(const row of same){
    const ref='邀请 #'+row.invite_id,card=cards.filter({hasText:ref});
    assert.equal(await card.count(),1);assert.match(await card.locator('.hg-who small').innerText(),new RegExp('^邀请 #'+row.invite_id+'$'));
    await card.locator('.ui-record-menu summary').click();
    assert.equal(await btn(card,'撤回邀请 · 小李 · '+ref).count(),1);
    await btn(card,'撤回邀请 · 小李 · '+ref).click();
    const dialog=st('40');await dialog.waitFor();assert.match(await dialog.innerText(),new RegExp('邀请 #'+row.invite_id+'(?:\\s|$)'));
    const other=same.find(x=>x!==row);assert.doesNotMatch(await dialog.innerText(),new RegExp('邀请 #'+other.invite_id+'(?:\\s|$)'));
    await btn(dialog,'保留邀请').click();
   }
   const only=st('26').locator('.ff-record').filter({hasText:unique.display_label});
   assert.doesNotMatch(await only.innerText(),/邀请 #/);await only.locator('.ui-record-menu summary').click();assert.equal(await btn(only,'撤回邀请').count(),1);
   const chosen=same[1],ref='邀请 #'+chosen.invite_id,card=cards.filter({hasText:ref});
   await btn(card,'查看邀请卡 · 小李 · '+ref).click();const share=st('21');await share.waitFor();
   assert.match(await share.locator('.hg-print').getAttribute('aria-label'),new RegExp('邀请 '+chosen.invite_id+'，小李'));
   assert(requests.some(r=>r.method==='GET'&&r.path==='/api/hope/cards/invite/'+chosen.invite_id+'/qr.png'&&r.query==='?compact=1'));
   await p.locator('#btn-close-card').click();await inBounds();
   await card.locator('.ui-record-menu summary').click();await btn(card,'撤回邀请 · 小李 · '+ref).click();await st('40').waitFor();
   const result=p.waitForResponse(r=>r.request().method()==='POST'&&r.url().includes('/invite/revoke'));
   await btn(st('40'),'确认撤回').click();const res=await result;assert.equal(res.status(),200);
   assert.match(new URL(res.url()).pathname,new RegExp('/seats/'+chosen.seat_id+'/invite/revoke$'));
   await p.waitForFunction(()=>[...document.querySelectorAll('#sent-seats-list .ff-record:not([data-available=true])')].filter(x=>x.innerText.includes('小李')).length===1);
   const fresh=await sent();assert.equal(fresh.find(x=>x.seat_id===chosen.seat_id).available,true);
   const keep=fresh.find(x=>x.seat_id===same[0].seat_id);assert.equal(keep.invite_id,same[0].invite_id);
   assert.doesNotMatch(await cards.filter({hasText:'小李'}).filter({visible:true}).first().innerText(),/邀请 #/);
  }else if(mode==='letters'){
   await p.goto(base+'/h5?mock_openid=identity-buyer');await btn(st('27'),'打开').click();await btn(st('28'),'打开我的愿望').click();
   // The mock direct-plan wish has no outstanding revisit question.
   await st('30').getByRole('button',{name:/份未拆/}).click();const list=st('31');await list.waitFor();
   const receipt=await (await p.request.get(base+'/api/hope/experiences/'+exp+'/open-items')).json(),notes=receipt.received_notes;
   assert.equal(notes.length,3);const same=notes.filter(n=>n.sender_display_name==='小李');assert.equal(same.length,2);
   for(const note of same){
    const card=btn(list,'拆开 小李（邀请 #'+note.invite_id+'） 的礼物');
    assert.equal(await card.count(),1);assert.match(await card.innerText(),new RegExp('邀请 #'+note.invite_id+'(?:\\s|$)'));
    assert.equal(await card.locator('strong').textContent(),'小李');
    assert.notEqual(note.invite_id,note.note_id);
   }
   const unique=btn(list,'拆开 独名 的礼物');assert.equal(await unique.count(),1);assert.doesNotMatch(await unique.innerText(),/邀请 #/);
   await inBounds();assert.equal(opens().filter(x=>x.path.includes('/letters/')).length,0);
   // Select the second same-name record by the real invitation number.
   const second=same[1],first=same[0];await btn(list,'拆开 小李（邀请 #'+second.invite_id+'） 的礼物').click();
   const letter=st('32');await letter.getByText('合成回赠邀请 '+second.invite_id,{exact:true}).waitFor();
   assert.equal(await letter.locator('.fa-letter-page strong').innerText(),'小李');
   assert.match(await letter.locator('.fa-letter-page small').innerText(),new RegExp('邀请 #'+second.invite_id+'$'));
   assert.doesNotMatch(await letter.innerText(),/01 已拆开/);
   const selected=opens().filter(x=>x.path.includes('/letters/'));assert.equal(selected.length,1);assert.match(selected[0].path,new RegExp('/letters/'+second.note_id+'/read$'));
   // Return to the list to verify only the selected note has changed.
   await btn(letter,'返回全部礼物').first().click();await list.waitFor();
   assert.equal(await btn(list,'重读 小李（邀请 #'+second.invite_id+'） 的礼物').count(),1);
   assert.equal(await btn(list,'拆开 小李（邀请 #'+first.invite_id+'） 的礼物').count(),1);
   // Reopen the second and follow the "next unread" button. Find the next
   // by the original authoritative ordering, not by synthetic sequence.
   await btn(list,'重读 小李（邀请 #'+second.invite_id+'） 的礼物').click();await letter.getByText('合成回赠邀请 '+second.invite_id,{exact:true}).waitFor();
   const next=notes.find(n=>n.note_id!==second.note_id);
   if(next.invite_id===first.invite_id){
    await btn(letter,'拆开小李（邀请 #'+first.invite_id+'）的礼物').click();
   }else{
    await btn(letter,'返回全部礼物').first().click();await list.waitFor();await btn(list,'拆开 小李（邀请 #'+first.invite_id+'） 的礼物').click();
   }
   await letter.getByText('合成回赠邀请 '+first.invite_id,{exact:true}).waitFor();
   assert.match(opens().filter(x=>x.path.includes('/letters/')).at(-1).path,new RegExp('/letters/'+first.note_id+'/read$'));
  }else{
   const inv=process.env.HOPE_INV,seat=Number(process.env.HOPE_SEAT);
   await p.goto(base+'/h5/c/'+encodeURIComponent(inv)+'?mock_openid='+(mode==='unauthorized'?'identity-stranger':'resume-friend'));
   if(mode==='claim'){
    await st('22').waitFor();assert.equal(writes().filter(r=>r.path.endsWith('/claim')).length,0);
    await btn(st('22'),'立即领取').click();await st('23').waitFor();
    assert.equal(writes().filter(r=>r.path.endsWith('/claim')).length,0);
    await p.locator('#sheet-submit').click();await p.locator('#j-idea').waitFor();
    assert.equal(writes().filter(r=>r.path.endsWith('/claim')).length,1);
   }else if(mode==='unauthorized'){
    await p.locator('#btn-unbox-skip').click();
    await p.getByText(/邀请目前无法领取/).waitFor();
    assert.equal(requests.filter(r=>r.path.endsWith('/wishes/mine')).length,0);
    const body=await p.locator('body').innerText();assert.doesNotMatch(body,/合成赠礼人|合成收礼人|这是私密合成祝愿/);
    assert.equal(opens().length,0);
   }else if(mode==='identity-switch'){
    await p.locator('#session-stop:visible').waitFor();assert(swapped);
    assert.equal(await p.locator('.fa-slip:visible').count(),0);
    assert.doesNotMatch(await p.locator('body').innerText(),/合成赠礼人|合成收礼人|这是私密合成祝愿/);
    assert.equal(opens().length,0);
   }else if(mode==='mismatch'){
    await p.getByText(/暂时无法核实这份礼物的本人记录/).waitFor();
    assert.equal(await p.locator('.fa-slip:visible').count(),0);
    assert(!((await p.locator('body').innerText()).includes('2099')));
    assert.equal(opens().length,0);
   }else{
    const archive=st('27');await archive.waitFor();
    assert.equal(await archive.locator('h2').first().innerText(),'这份礼物的记录');
    assert.equal(await archive.locator('.fa-slip').count(),1);
    assert.equal(await archive.locator('.fa-slip').getAttribute('data-purchase'),'gift');
    assert.equal(await archive.locator('.fa-tabs').count(),0);
    assert.equal(await btn(archive,'全部历史记录').count(),1);
    assert(requests.some(r=>r.path.endsWith('/wishes/mine')&&r.query==='?experience_id='+exp));
    assert(!requests.some(r=>r.path.endsWith('/wishes/mine')&&!r.query));
    assert.equal(opens().length,0);
    const receipt=await (await p.request.get(base+'/api/hope/wishes/mine?experience_id='+exp)).json();const item=receipt.items[0];
    assert.equal(item.my_seat_id,seat);assert.equal(item.is_buyer,false);
    assert(!p.url().includes(inv));assert(!JSON.stringify(await p.evaluate(()=>history.state)).includes(inv));
    if(mode==='editing'){
     assert.equal(item.my_wish_status,'EDITING');
     await archive.getByText('更多操作',{exact:true}).click();
     await btn(archive,'举报邀请卡').click();await p.locator('#sheet-fields textarea').fill('本地合成举报');
     const report=p.waitForResponse(r=>r.request().method()==='POST'&&r.url().endsWith('/reports'));
     await p.locator('#sheet-submit').click();const res=await report;assert.equal(res.status(),200);
     assert.equal(res.request().postDataJSON().target_id,Number(process.env.HOPE_INV_ID));
     await btn(archive,'继续写').click();await p.locator('#j-wish').waitFor();
     assert.match(await p.locator('#j-wish').inputValue(),/记日记/);
     assert(requests.some(r=>r.path.endsWith('/seats/'+seat+'/draft')));
     await p.goBack();await archive.waitFor();assert.equal(await archive.locator('.fa-slip').count(),1);
     assert.equal(await p.locator('#view-invite:visible').count(),0);
     assert.equal(await p.locator('#mobile-back:visible').count(),0);
     await btn(archive,'全部历史记录').click();await p.waitForFunction(()=>document.querySelector('.fa-tabs button[aria-pressed=true]')?.textContent==='全部');
     assert.equal(await p.locator('.fa-slip[data-purchase=own]').count(),1);
    }else if(mode==='waiting'){
     assert.equal(item.my_wish_status,'SEALED');await text(archive,'我的愿望已锁好');
     assert.equal(await btn(archive,'继续写').count(),0);assert.equal(await btn(archive,'打开').count(),0);
     await archive.getByText('更多操作',{exact:true}).click();await btn(archive,'查看纪念票').click();await st('15').waitFor();assert.match(await st('15').innerText(),/2027/);
     await p.goBack();await archive.waitFor();
    }else if(mode==='expired'){
     assert.equal(item.my_wish_status,'EXPIRED');assert.equal(item.has_unlockable_content,false);
     await text(archive,/填写已截止/);
     for(const name of ['继续写','打开','回看','设置提醒','查看纪念票'])assert.equal(await btn(archive,name).count(),0);
    }else{
     assert.equal(item.my_wish_status,'SEALED');assert.equal(item.is_unlocked,true);
     if(mode==='open-first'){
      await btn(archive,'打开').click();await st('28').waitFor();assert.equal(opens().length,0);
      await btn(st('28'),'打开我的愿望').click();
     }else await btn(archive,'回看').click();
     await st('30').waitFor();assert.match(await st('30').innerText(),/记日记/);
     assert(opens().some(r=>r.path.endsWith('/wishes/'+item.sealed_wish_id+'/open')));
     await st('30').getByRole('button',{name:/拆朋友的礼物|再读朋友的礼物/}).click();
     await st('31').locator('.fa-letter').first().click();await st('32').getByText('这是私密合成祝愿',{exact:true}).waitFor();
    }
   }
  }
  assert.deepEqual(errors,[]);
 }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1});

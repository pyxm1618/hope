'use strict';
const assert=require('node:assert/strict'),{chromium}=require('playwright');
const base=process.env.HOPE_BROWSER_ORIGIN,mode=process.env.HOPE_REMINDER_ARCHIVE_MODE;
const id=Number(process.env.HOPE_EXP),wxPath='/api/hope/experiences/'+id+'/wechat-reminder';
assert.match(base,/^http:\/\/127\.0\.0\.1:\d+$/);
(async()=>{
 const browser=await chromium.launch({headless:true,executablePath:process.env.HOPE_CHROMIUM_EXECUTABLE,args:['--mute-audio']});
 try{
  const ctx=await browser.newContext({viewport:{width:390,height:693},deviceScaleFactor:mode==='once-enable'?3:1,isMobile:true,hasTouch:true,timezoneId:'Asia/Shanghai',reducedMotion:'reduce'});
  const p=await ctx.newPage();p.setDefaultTimeout(8500);await p.clock.install({time:new Date(process.env.HOPE_BROWSER_NOW)});
  const errors=[],reads=[],mutations=[];let cb=0,dropStatus=false;
  p.on('pageerror',err=>errors.push(err.message));
  p.on('request',r=>{if(r.method()==='POST'&&r.url().endsWith('/read'))reads.push(r.url());if(['POST','DELETE'].includes(r.method())&&r.url().endsWith(wxPath))mutations.push(r.method());});
  await ctx.route('**/*',async route=>{
   const url=new URL(route.request().url());
   if(url.origin===base){
    if(dropStatus&&url.pathname===wxPath&&route.request().method()==='GET')return route.fulfill({status:503,contentType:'application/json',body:'{"detail":"合成暂不可用"}'});
    return route.continue();
   }
   if(mode==='once-enable'&&url.origin==='https://mp.weixin.qq.com'&&url.pathname==='/mp/subscribemsg'){
    cb++;const callback=new URL('/h5/wechat-reminder/callback',base);
    for(const k of ['scene','reserved','template_id'])callback.searchParams.set(k,url.searchParams.get(k));
    callback.searchParams.set('action','confirm');callback.searchParams.set('openid','fixture-owner');
    return route.fulfill({status:302,headers:{location:callback.href}});
   }
   return route.abort();
  });
  const stage=n=>p.locator('[data-design="'+n+'"]:visible').first(),btn=(host,name)=>host.getByRole('button',{name,exact:true});
  const mine=async()=>{const r=await p.request.get(base+'/api/hope/wishes/mine?experience_id='+id);assert(r.ok());
    const {items}=await r.json();assert.equal(items.length,1);assert.equal(items[0].experience_id,id);return items[0];};
  if(mode.startsWith('ordinary-')||mode.startsWith('once-')){
   await p.goto(base+'/h5?mock_openid=fixture-owner');
   const open=async()=>{await p.goto(base+'/h5/app?view=privacy');await btn(p.locator('#view-privacy'),'设置提醒').first().click();await stage('16').waitFor();};
   await open();const dialog=stage('16'),wx=dialog.locator('.ff-remind-wx'),sm=dialog.locator('.ff-remind-sms');
   const receipt=async()=>{const r=await p.request.get(base+wxPath);assert(r.ok());return r.json();};
   const data=await receipt(),txt=()=>wx.innerText();
   if(mode==='once-enable'){
    const original=p.viewportSize(),issues=[];
    for(const [width,height,scale] of [[360,800,1],[360,800,1.25],[390,844,1],[320,568,1.35],[375,620,1.25],[414,896,1.5]]){
     await p.setViewportSize({width,height});
     await dialog.locator('.return-scene img').evaluate(img=>img.decode());
     const metrics=await dialog.evaluate(async(d,factor)=>{
      const title=d.querySelector('#ff-remind-title'),date=d.querySelector('.ff-remind-date');
      for(const el of [title,date]){
       el.style.removeProperty('font-size');
       if(factor!==1)el.style.setProperty('font-size',parseFloat(getComputedStyle(el).fontSize)*factor+'px','important');
      }
      d.scrollTop=0;
      await document.fonts.ready;
      await new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(done)));
      const heading=d.querySelector('.ff-remind-heading'),art=getComputedStyle(heading,'::before');
      const box=heading.getBoundingClientRect();
      const giftLeft=box.right-parseFloat(art.right)-parseFloat(art.width);
      const details=[title,date].map(el=>{
       const text=document.createRange();text.selectNodeContents(el);
       const r=text.getBoundingClientRect();
       return {text:el.textContent,left:r.left,right:r.right,top:r.top,bottom:r.bottom};
      });
      const targets=[...d.querySelectorAll('section>button,.return-scene img')].map(el=>{
       const r=el.getBoundingClientRect();
       return {left:r.left,right:r.right,height:r.height,bottom:r.bottom};
      });
      return {details,giftLeft,targets,width:d.clientWidth,height:d.clientHeight,overflow:d.scrollWidth>d.clientWidth};
     },scale);
     if(process.env.HOPE_VISUAL_DIR)await p.screenshot({path:process.env.HOPE_VISUAL_DIR+'/reminder-'+width+'x'+height+'-'+scale+'.png'});
     const [title,date]=metrics.details;
     if(metrics.overflow||title.bottom>date.top||metrics.details.some(t=>!t.text||t.left<0||t.right>metrics.giftLeft)||
        metrics.targets.length!==3||metrics.targets.some(t=>t.left<0||t.right>width||t.height<44||t.bottom>metrics.height+1))
      issues.push({width,height,scale,...metrics});
    }
    await p.setViewportSize(original);
    await dialog.locator('#ff-remind-title,.ff-remind-date').evaluateAll(nodes=>nodes.forEach(el=>el.style.removeProperty('font-size')));
    assert.deepEqual(issues,[],'Reminder title and date must clear the gift, with both actions and return code reachable');
   }
   if(mode==='ordinary-healthy'||mode==='ordinary-refresh-failure'){
    assert.deepEqual([data.status,data.available,data.following],['ACTIVE',true,true]);assert.match(await txt(),/已开启/);assert.match(await txt(),/开封当天，服务号会提醒你一次/);
   }else if(mode==='ordinary-unfollow'||mode==='ordinary-disabled'||mode==='once-active-disabled'){
    assert.equal(data.status,'ACTIVE');assert.equal(data.available,mode==='ordinary-unfollow');assert.equal(data.following,mode==='ordinary-unfollow'?false:null);
    if(mode==='once-active-disabled')assert.equal(data.mode,'one_time');
    assert.doesNotMatch(await txt(),/已开启|开封当天，服务号会提醒你一次/);
    assert.match(await txt(),/已记录|已同意/);assert.match(await txt(),/无法确认能否发送/);
    assert.match(await txt(),/保存下方二维码/);
   }else if(mode==='once-unavailable'){
    assert.deepEqual([data.mode,data.status,data.available,data.following],['one_time','OFF',false,null]);assert.match(await txt(),/暂未开放|暂不可用/);
    assert.doesNotMatch(await txt(),/确认一次即可/);assert.equal(await wx.getByRole('button').count(),0);
   }else{
    assert.deepEqual([data.mode,data.status,data.available,data.following],['one_time','OFF',true,null]);assert.match(await txt(),/无需关注.*开封当天.*服务号/);
    await btn(wx,'开启微信提醒').click();const result=p.locator('#input-sheet[open]');
    await result.getByText(/已记录你的同意/).waitFor();assert.doesNotMatch(await result.innerText(),/开封当天提醒一次/);
    await result.locator('#sheet-submit').click();assert.equal(cb,1);await open();const confirmed=await receipt();
    assert.deepEqual([confirmed.mode,confirmed.status,confirmed.available,confirmed.following],['one_time','ACTIVE',true,null]);
    assert.match(await txt(),/已开启/);assert.match(await txt(),/开封当天，服务号会提醒你一次/);
   }
   assert.equal(await btn(sm,'开启短信提醒').count(),1);
   if(['ordinary-unfollow','ordinary-disabled','once-active-disabled'].includes(mode)){
    // SMS is deliberately independent. Its expanded form must not conceal
    // the warning about the earlier but currently unverified WeChat choice.
    await btn(sm,'开启短信提醒').click();await sm.locator('[type=tel]').waitFor();
    assert.equal(await wx.locator('p').isVisible(),true);
    assert.match(await txt(),/无法确认能否发送/);
    await btn(dialog,'暂不开启短信').click();
   }
   if(data.status==='ACTIVE'){
    await btn(wx,'取消微信提醒').click();const detail=p.locator('#input-sheet[open]');await detail.waitFor();
    if(mode==='ordinary-refresh-failure'){
     await detail.locator('#sheet-submit').click();await detail.getByText('已取消微信提醒',{exact:true}).waitFor();
     dropStatus=true;await detail.locator('#sheet-submit').click();
     await wx.getByText(/暂时未能核实微信提醒|微信提醒未核实/).waitFor();assert.doesNotMatch(await txt(),/已开启/);
     assert.equal(await wx.getByRole('button').count(),0);dropStatus=false;assert.equal((await receipt()).status,'CANCELLED');
    }else{
     if(mode!=='ordinary-healthy')assert.match(await detail.locator('#sheet-note').innerText(),/无法确认能否发送/);
     await detail.locator('#sheet-cancel').click();
    }
   }
   assert.equal((await mine()).sms_reminder_status,'NOT_SUBSCRIBED');assert.deepEqual(mutations,mode==='once-enable'?['POST']:mode==='ordinary-refresh-failure'?['DELETE']:[]);
  }else{
   await p.goto(base+'/h5?mock_openid=identity-buyer');await stage('27').waitFor();
   const row=()=>stage('27').locator('.wish-leaf');
   if(mode==='before-date'){
    const item=await mine();assert(!item.is_unlocked);assert.equal(item.unread_letters,0);assert.equal(item.received_notes_count,2);
    assert.doesNotMatch(await row().innerText(),/已开封|已拆|可以拆/);
    for(const label of ['打开','继续拆','回看'])assert.equal(await btn(stage('27'),label).count(),0);
    assert.equal(await btn(stage('27'),'设置提醒').count(),0);assert.equal(await stage('27').getByRole('link',{name:'隐私政策'}).count(),0);assert.equal(reads.length,0);return;
   }
   const own=mode==='own-wish';
   for(let i=0;i<=2;i++){
    const item=await mine();assert(item.is_unlocked);assert.equal(item.unread_letters,2-i);assert.equal(item.received_notes_count,2);assert.equal(Boolean(item.sealed_wish_id),own);
    const label=i===1&&!own?'继续拆':'打开';
    assert.match(await row().innerText(),i===0?/可以拆礼物了/:own||i===2?/那年的愿望/:/还有 1 封信等你拆开/);
    await btn(stage('27'),label).click();
    if(i===0){
     await stage('28').waitFor();assert.match(await stage('28').locator('.fa-arrival-note').innerText(),/还有\s*2\s*份写给你的祝福/);
     await btn(stage('28'),own?'打开我的愿望':'拆开收到的礼物').click();
    }
    if(own){
     await stage('30').waitFor();
     if(i===0){
      // A freshly opened wish also supersedes arrival, even before reading any letter.
      const reopened=p.waitForResponse(r=>r.url().endsWith('/open')&&r.request().method()==='POST');
      await p.goBack();assert.equal((await (await reopened).json()).first_open,false);
      await stage('30').waitFor();assert.equal(await stage('28').count(),0);
     }
     await stage('30').getByRole('button',{name:i===2?'再读朋友的礼物':/份未拆/}).click();
    }
    await stage('31').waitFor();assert.equal(await stage('28').count(),0);assert.equal(reads.length,i);
    const names=await stage('31').locator('.fa-letter').evaluateAll(nodes=>nodes.map(n=>n.getAttribute('aria-label')));
    assert.equal(names.filter(x=>x.startsWith('重读')).length,i);assert.equal(names.filter(x=>x.startsWith('拆开')).length,2-i);
    // At list entry neither the former read nor the next unread body is exposed.
    assert.doesNotMatch(await stage('31').innerText(),/合成回赠邀请/);
    if(!own&&i===2){assert.match(await stage('31').locator('h2').innerText(),/再读/);}
    if(i===2){
     await stage('31').getByRole('button',{name:/重读 合成落款甲/}).click();await stage('32').waitFor();assert.equal(reads.length,3);
     assert.equal((await mine()).unread_letters,0);assert.match(await stage('32').locator('.fa-letter-page strong').innerText(),/合成落款甲/);break;
    }
    await stage('31').getByRole('button',{name:i===0?/拆开 合成落款甲/:/拆开 合成落款乙/}).click();
    await stage('32').waitFor();assert.equal(reads.length,i+1);assert.equal((await mine()).unread_letters,1-i);
    assert.equal(await stage('32').locator('.fa-letter-page strong').innerText(),i===0?'合成落款甲':'合成落款乙');
    if(!own&&i===0){
     // Native Back returns to the old arrival history entry; its fresh
     // receipt now has a read letter, so it must become a list, not the
     // obsolete two-gifts first-open page. Back again must escape the list.
     await p.goBack();await stage('31').waitFor();assert.equal(await stage('28').count(),0);
     assert.match(await stage('31').locator('h2').innerText(),/还有 1 份礼物未拆/);
     assert.equal(reads.length,1);await p.goBack();await stage('27').waitFor();
    }else{await stage('32').locator('.ui-back').click();await stage('31').locator('.ui-back').click();if(own)await stage('30').locator('.ui-back').click();await stage('27').waitFor();}
    // Also exercise a fresh page read, not just optimistic in-memory labels.
    await p.reload();await stage('27').waitFor();
   }
  }
  assert.deepEqual(errors,[]);
 }finally{await browser.close();}
})().catch(err=>{console.error(err);process.exitCode=1;});

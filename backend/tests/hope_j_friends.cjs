// Real local app, synthetic database facts only; distinct Chromium contexts act as each authenticated viewer.
const assert=require('node:assert/strict');
const {chromium}=require('playwright');
const path=require('node:path');
const env=process.env, base=env.HOPE_BROWSER_ORIGIN;
assert.match(base,/^http:\/\/127\.0\.0\.1:\d+$/);
(async()=>{
const b=await chromium.launch({headless:true,executablePath:env.HOPE_CHROMIUM_EXECUTABLE,args:['--disable-dev-shm-usage']});
const errors=[];
const identity=(u)=>'friends-j-'+u;
async function page(path,u){
 const ctx=await b.newContext({viewport:{width:390,height:844},hasTouch:true,isMobile:true,locale:'zh-CN'});
 await ctx.route('**/*',r=>new URL(r.request().url()).origin===base?r.continue():(errors.push('network escaped'),r.abort()));
 const p=await ctx.newPage(); p.setDefaultTimeout(6500);p.on('pageerror',e=>errors.push(e.message));
 await p.clock.setFixedTime(new Date(env.HOPE_BROWSER_NOW));
 const url=new URL(path,base);url.searchParams.set('mock_openid',identity(u));await p.goto(url.href);return p;
}
async function shot(p,id){
 const node=p.locator('[data-j-page="'+id+'"]:visible');
 await node.first().waitFor();
 await p.evaluate(()=>document.fonts.ready);
 for(const w of [320,375,390,430]){
  await p.setViewportSize({width:w,height:844});
  assert(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),id+' '+w+' horizontal overflow');
  if(id==='09') {
    const header=node.first().locator('.salute');
    const title=await header.locator('h3').boundingBox(), gift=await header.locator('.package').boundingBox();
    assert.ok(title.x+title.width+8<=gift.x,'seat counts must clear the gift');
  }
  if(id==='11'||id==='20'){
    const card=node.first();
    const paper=await card.locator('.paper').boundingBox();
    const notice=await card.locator(id==='11'?'.velvet-invite-fresh':'.j-bls-consent').boundingBox();
    if(id==='20'||notice){
      assert.ok(paper.y+paper.height+9<=notice.y,'notice clears the raised paper');
      if(id==='20')assert.ok(notice.height>=44);
    }
  }
  if(id==='32'&&await p.locator('#toast').isVisible()){
    const msg=await p.locator('#toast').boundingBox();
    const primary=await node.first().locator('.actions .primary').boundingBox();
    assert.ok(msg.y+msg.height<=primary.y,'confirmation must not mask the main action');
  }
  // The full-page dialogs can scroll independently of the document.
  assert(await node.first().evaluate(x=>x.scrollWidth<=x.clientWidth+1),id+' '+w+' internal overflow');
 }
 await p.setViewportSize({width:390,height:844});
 if(['11','19'].includes(id)){
   const square=node.first().locator('.j-qr-square'),img=square.locator('img');
   await img.evaluate(e=>e.decode());
   assert(await img.evaluate((e,i)=>i==='11'?e.naturalWidth===640&&e.naturalHeight>=620:e.naturalWidth>=82&&e.naturalHeight===e.naturalWidth,id));
   const [frame,png]=await Promise.all([square.boundingBox(),img.boundingBox()]);
   assert(frame.width>=81 && Math.abs(png.width/frame.width-(id==='11'?2:1))<.01);
   if(id==='11'){
     for(const width of [320,390]){
       await p.setViewportSize({width,height:844});
       const [crop,picture]=await Promise.all([square.boundingBox(),img.boundingBox()]);
       const [w,h]=await img.evaluate(e=>[e.naturalWidth,e.naturalHeight]);
       const scale=picture.width/w;
       // The PNG's 320 px symbol (including its quiet margin) starts at x=160
       // and sits 90 px from the bottom regardless of the sender's text height.
       assert(Math.abs(picture.height-scale*h)<1 && Math.abs(crop.width-scale*320)<1);
       assert(Math.abs(picture.x+scale*160-crop.x)<1 && Math.abs(picture.y+scale*(h-410)-crop.y)<1);
       if(env.HOPE_VISUAL_DIR)await square.screenshot({path:path.join(env.HOPE_VISUAL_DIR,'code-11-'+width+'.png')});
     }
   }
   // Tap still opens the full card, keeping its exact endpoint and token.
   const href=await square.getAttribute('href');
   const preview=new URL(await img.evaluate(e=>e.src));
   if(id==='19')assert.equal(preview.searchParams.get('compact'),'1');
   preview.searchParams.delete('compact');
   assert.equal(href,preview.href);
   const more=node.first().getByText('查看转发链接',{exact:true});await more.press('Enter');
   const full=node.first().getByRole('link',{name:'打开完整原图',exact:true});
   assert.equal(await full.getAttribute('href'),href);
   await more.press('Space');
   if(id==='11')assert.match(await node.first().locator('.actions').innerText(),/尚未发送/);
   if(env.HOPE_VISUAL_DIR)await square.screenshot({path:path.join(env.HOPE_VISUAL_DIR,'code-'+id+'.png')});
 }
 if(env.HOPE_VISUAL_DIR)await node.first().screenshot({path:path.join(env.HOPE_VISUAL_DIR,'j-friends-'+id+'.png'),animations:'disabled'});
}
async function tap(p,t){
  const b=p.getByRole('button',{name:t,exact:true}).first();
  const extra=p.locator('details.j-seat-more:not([open])').filter({hasText:t}).first();
  if(!await b.count()&&await extra.count())await extra.locator('summary').click();
  await b.click();
}
async function selectCompanion(p,index=0){
 const d=p.locator('#input-sheet');await d.waitFor();
 assert.equal(await d.locator('input:checked').count(),0,'no recipient selected by default');
 assert.equal(await d.getByText('不应展示的未领人',{exact:false}).count(),0);
 const options=d.getByRole('radio');
 await options.nth(index).check();
 assert.ok((await options.nth(index).locator('..').boundingBox()).height>=44);
 await d.locator('#sheet-submit').click();
}
async function sheet(p,values,yes=true){
 const d=p.locator('#input-sheet');await d.waitFor();
 for(const [i,v] of values.entries()){
      const ctl=d.locator('input,textarea').nth(i);
      if(!await ctl.isVisible())await d.locator('.j-private-memo summary').click();
      await ctl.fill(v);
    }
 await d.locator(yes?'#sheet-submit':'#sheet-cancel').click();
}
try{
 if(env.PHASE==='write'){
  const buyer=await page('/h5','buyer');
  await tap(buyer,'我送出的愿望'); await shot(buyer,'09');
  for(const width of [320,390]){
    await buyer.setViewportSize({width,height:width===320?693:844});
    const controls=buyer.locator('#sent-seats-list .slip:has(.j-seat-more)');
    assert.ok(await controls.count()>=2);
    const links=buyer.locator('#sent-seats-list .j-seat-link');
    assert.ok((await links.evaluateAll(nodes=>nodes.every(el=>{
      const s=getComputedStyle(el);return s.gap==='6px'&&s.letterSpacing===getComputedStyle(el.parentElement).letterSpacing;
    }))));
    for(const card of await controls.all()){
      const manage=card.getByLabel('此名额的其他操作');
      await manage.scrollIntoViewIfNeeded();
      assert.ok(await manage.evaluate(el=>{
        const r=el.getBoundingClientRect(), link=el.closest('.slip').querySelector('.j-seat-link').getBoundingClientRect();
        return (r.bottom<=link.top-7||link.bottom+7<=r.top||r.right<=link.left||link.right<=r.left)
          &&el.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2));
      }),'the full primary hit target and actual management stamp must remain separate');
      await manage.press('Enter');assert.equal(await card.locator('details[open]').count(),1);
      await manage.press('Space');
    }
  }
  await tap(buyer,'请你写（发邀请+夹便笺）');await shot(buyer,'10');
  assert.match(await buyer.locator('#sheet-fields > label').first().innerText(),/收件人备注/);
  const switchDraft=buyer.locator('[data-j-page="10"] #sheet-fields');
  await switchDraft.getByLabel('收件人备注').fill('小禾');
  await switchDraft.getByLabel('我的署名').fill('小林');
  const attached=switchDraft.locator('textarea');
  for(const width of [320,390]){
    await buyer.setViewportSize({width,height:844});
    const empty=await attached.evaluate(n=>n.getBoundingClientRect().height);
    const long='这只是验证真实邀请便笺可正常编辑。\n'.repeat(10);
    await attached.fill(long);
    assert.equal(await attached.inputValue(),long);
    assert.ok(await attached.evaluate((n,h)=>n.getBoundingClientRect().height>h,empty));
    await attached.fill('');
    assert.ok(Math.abs((await attached.boundingBox()).height-empty)<.1);
  }
  await attached.fill('未提交的邀请便笺');
  let changed=0;
  buyer.on('request',r=>{if(r.method()==='POST'&&/\/(invite|gift)$/.test(new URL(r.url()).pathname))changed++;});
  const invPage=buyer.locator('[data-j-page="10"]:visible');
  const lowerMode=invPage.getByRole('button',{name:'我替对方许愿',exact:true});
  for(const width of [320,390]){
    await buyer.setViewportSize({width,height:width===320?693:844});
    const [box,action,more]=await Promise.all([invPage.boundingBox(),lowerMode.boundingBox(),
      invPage.getByLabel('仅自己可见的备注（可选）',{exact:true}).boundingBox()]);
    assert.ok(Math.abs(action.x+action.width/2-box.x-box.width/2)<.1);
    assert.ok(action.height>=44&&more.height>=44&&more.x>=action.x+action.width);
    assert.equal(await invPage.locator('.j-private-memo summary').evaluate(x=>getComputedStyle(x).fontSize),'14px');
  }
  await lowerMode.press('Enter');
  const footerGift=buyer.locator('[data-j-page="12"]:visible');await footerGift.waitFor();
  assert.equal(await footerGift.getByLabel('收礼人称呼（可选）').inputValue(),'小禾');
  assert.equal(await footerGift.locator('textarea').inputValue(),'');
  await footerGift.getByRole('button',{name:'取消',exact:true}).press('Enter');
  await tap(buyer,'请你写（发邀请+夹便笺）');
  assert.equal(await attached.inputValue(),'未提交的邀请便笺');
  await invPage.getByRole('button',{name:'返回',exact:true}).press('Enter');
  await invPage.waitFor({state:'hidden'});assert.equal(changed,0);
  await tap(buyer,'请你写（发邀请+夹便笺）');
  await tap(buyer,'换方式');
  const alternative=buyer.locator('[data-j-page="12"]');
  await alternative.waitFor();
  assert.equal(await alternative.getByLabel('收礼人称呼（可选）').inputValue(),'小禾');
  assert.equal(await alternative.getByLabel('署名',{exact:true}).inputValue(),'小林');
  const letter=alternative.locator('textarea');
  const to=alternative.getByLabel('收礼人称呼（可选）');
  const branches=alternative.locator('.ornament [data-icon="branch"] svg');
  assert.equal(await letter.inputValue(),'');
  await branches.first().waitFor();
  for(const width of [320,390]){
    await buyer.setViewportSize({width,height:844});
    await to.fill('');
    assert.equal(await alternative.locator('.ornament').innerText(),'一份代写礼物');
    await to.fill('阿川');
    assert.equal(await alternative.locator('.ornament').innerText(),'写给阿川');
    assert.equal(await branches.count(),2);
    const empty=await letter.evaluate(n=>n.getBoundingClientRect().height);
    const long='这只是验证信纸是否能容纳多行文字。\n'.repeat(10);
    await letter.fill(long);
    assert.equal(await letter.inputValue(),long);
    assert.ok(await letter.evaluate((n,h)=>n.getBoundingClientRect().height>h,empty));
    await letter.fill('');
    assert.equal(await letter.evaluate(n=>n.getBoundingClientRect().height),empty);
    const [frame,cancel,memo]=await Promise.all([alternative.boundingBox(),
      alternative.getByRole('button',{name:'取消',exact:true}).boundingBox(),
      alternative.getByLabel('仅自己可见的备注（可选）',{exact:true}).boundingBox()]);
    assert.ok(cancel.x>=frame.x && cancel.x+cancel.width<=frame.x+frame.width/2 && cancel.y<frame.y+80);
    assert.ok(memo.x>=cancel.x+cancel.width&&memo.height>=44&&cancel.height>=44);
  }
  assert.equal(await alternative.getByRole('button',{name:'取消',exact:true}).locator('[data-icon]').count(),0);
  const privateMemo=alternative.getByLabel('仅自己可见的备注（可选）',{exact:true});
  assert.equal(await privateMemo.evaluate(x=>getComputedStyle(x).fontSize),'14px');
  await privateMemo.press('Enter');
  const memo=alternative.getByLabel('仅我可见的备注（可选，最多80字）',{exact:true});
  await memo.fill('可改、未提交的私人备注');
  assert.equal(await memo.inputValue(),'可改、未提交的私人备注');
  assert.equal(changed,0);
  await sheet(buyer,[],false);
  await tap(buyer,'请你写（发邀请+夹便笺）');
  assert.equal(await switchDraft.locator('textarea').inputValue(),'未提交的邀请便笺');
  const created=buyer.waitForResponse(r=>r.ok()&&r.request().method()==='POST'&&new URL(r.url()).pathname.endsWith('/invite'));
  await sheet(buyer,['小禾','小林','仅到期能读','私有备注']);
  const invite=await (await created).json();
  await shot(buyer,'11');
  const card=buyer.locator('[data-j-page="11"]:visible');
  const shareUrl=await card.locator('#share-card-url').textContent();
  assert.equal(new URL(shareUrl).origin,base);assert.equal(shareUrl,invite.share_url);
  assert.equal(await card.locator('time').getAttribute('datetime'),invite.write_deadline_at);
  const more=card.getByText('查看转发链接',{exact:true});await more.press('Enter');
  assert.match(await card.locator('.j-share-deadline').innerText(),/领取和填写截止 · \d{4}\.\d{2}\.\d{2} \d{2}:\d{2}（北京时间）/);
  await more.press('Space');
  await buyer.context().grantPermissions(['clipboard-read','clipboard-write'],{origin:base});
  const copy=card.getByRole('button',{name:'复制链接',exact:true});
  assert.equal(await copy.locator('[data-icon="arrow"]').getAttribute('aria-hidden'),'true');
  await copy.press('Enter');
  const done=card.getByRole('button',{name:'已复制链接',exact:true});await done.waitFor();
  assert.equal(await buyer.evaluate(()=>navigator.clipboard.readText()),shareUrl);
  assert.equal(await done.locator('[data-icon="arrow"]').count(),1);
  await buyer.evaluate(()=>Object.defineProperty(navigator.clipboard,'writeText',{
    configurable:true,value:()=>Promise.reject(new DOMException('Synthetic no clipboard', 'NotAllowedError'))}));
  await done.press('Enter');await card.getByRole('button',{name:'请长按已选中的链接复制',exact:true}).waitFor();
  assert.equal(await buyer.evaluate(()=>getSelection().toString()),shareUrl);
  await buyer.evaluate(()=>delete navigator.clipboard.writeText);
  await tap(buyer,'关闭卡片');
  const existing=buyer.locator('[data-j-page="09"] #sent-seats-list .slip')
    .filter({has:buyer.getByText('小禾',{exact:true})});
  const reopen=existing.getByRole('button',{name:'查看邀请二维码',exact:true});
  // An ordinary user may close and reopen the same invitation while the
  // clipboard permission dialog/result is still pending. Neither outcome
  // may write feedback into the newly opened modal.
  for(const outcome of ['allowed','denied']){
    await reopen.click();await card.waitFor();
    assert.equal(await card.locator('#share-card-url').textContent(),shareUrl);
    await buyer.evaluate((outcome)=>{
      window.__completeClipboard=null;
      Object.defineProperty(navigator.clipboard,'writeText',{configurable:true,value:()=>
        new Promise((resolve,reject)=>{
          window.__completeClipboard=()=>outcome==='allowed'?resolve():
            reject(new DOMException('Synthetic no clipboard','NotAllowedError'));
        })});
    },outcome);
    await card.getByRole('button',{name:'复制链接',exact:true}).press('Enter');
    await buyer.waitForFunction(()=>Boolean(window.__completeClipboard));
    await card.getByRole('button',{name:'关闭卡片',exact:true}).click();await card.waitFor({state:'hidden'});
    await reopen.click();await card.waitFor();
    assert.equal(await card.locator('#share-card-url').textContent(),shareUrl);
    await buyer.evaluate(async()=>{
      window.__completeClipboard();
      await new Promise(r=>requestAnimationFrame(r));
      delete navigator.clipboard.writeText;delete window.__completeClipboard;
    });
    assert.equal(await card.getByRole('button',{name:'复制链接',exact:true}).count(),1);
    assert.equal(await card.locator('.j-share-details').evaluate(el=>el.open),false);
    assert.notEqual(await buyer.evaluate(()=>getSelection().toString()),shareUrl);
    await card.getByRole('button',{name:'关闭卡片',exact:true}).click();
  }
  await tap(buyer,'我替你许愿（代写封存）');await shot(buyer,'12');
  assert.equal(await buyer.locator('#sheet-fields > label').first().locator('textarea').count(),1);
  await sheet(buyer,[],false);
  const guest=await page('/h5/c/'+env.INV,'guest');
  await guest.locator('#btn-unbox-skip').click();await shot(guest,'13');
  assert(!await guest.getByText('朋友不能提前看到的便笺').count());
  await tap(guest,'确认领取，开始写'); await sheet(guest,['阿宁']);
  await guest.locator('[data-j-act=hand]:visible').click();await guest.locator('#j-wish').fill('想把这句话给同伴读');
  await guest.locator('[data-j-act=audience]:visible').click();await selectCompanion(guest);
  await shot(guest,'17');
  const disclosure=await guest.locator('[data-j-page="17"] .paper').innerText();
  assert.ok(disclosure.indexOf('只有你选中的人')<disclosure.indexOf('已选择'));
  assert.ok(disclosure.indexOf('已选择')<disclosure.indexOf('改稿后'));
  let release,seen;
  const shareGate=new Promise(resolve=>{release=resolve;});
  const shareStarted=new Promise(resolve=>{seen=resolve;});
  await guest.route('**/api/hope/seats/*/share',async r=>{seen();await shareGate;await r.continue();},{times:1});
  const ack=guest.waitForResponse(r=>r.ok()&&r.request().method()==='POST'&&new URL(r.url()).pathname.endsWith('/share'));
  await sheet(guest,[]);
  await shareStarted;
  const share=guest.locator('#input-sheet');
  assert.equal(await share.isVisible(),true);
  assert.equal(await share.locator('#sheet-submit').isDisabled(),true);
  await guest.keyboard.press('Escape');
  assert.equal(await share.isVisible(),true);
  release();await ack;
  await share.waitFor({state:'hidden'});
  await guest.goto(base+'/h5?mock_openid='+identity('guest'));await guest.locator('[data-j-page="21"] details.j-more summary').first().click();
  await tap(guest,'给同伴寄密封便笺');await shot(guest,'14');await sheet(guest,['回寄的真实便笺','阿宁']);
  const gift=await page('/h5/g/'+env.GIFT,'gift');
  await shot(gift,'15');assert(!await gift.getByText('希望你去看海').count());
  await tap(gift,'申请收下这份礼物（生成核对短码）');
  const proof=gift.waitForResponse(r=>r.ok()&&r.request().method()==='POST'&&new URL(r.url()).pathname.endsWith('/apply'));
  await sheet(gift,['阿川']);const application=await (await proof).json();
  const code=(await gift.locator('.shortcode strong').textContent()).replaceAll(' ','');
  assert.match(code,/^\d{6}$/);assert.equal(code,application.verify_code);
  const expiry=gift.getByText('短码有效期',{exact:true});
  const waitPage=gift.locator('[data-j-page="15"]:visible');
  for(const width of [320,390]){
    await gift.setViewportSize({width,height:844});
    const digits=waitPage.locator('.shortcode strong');
    for(const scale of [1,2]){
      const rendered=await digits.evaluate((n,scale)=>{
        const original=parseFloat(getComputedStyle(n).fontSize);
        if(scale!==1)n.style.fontSize=(original*scale)+'px';
        try{
          const card=n.closest('.shortcode').getBoundingClientRect();
          // Proportional numeral widths vary by the actual issued code.
          // A naturally fitting string should not be forced to two rows.
          const region=n.getBoundingClientRect().width;
          n.style.width='max-content';
          const natural=n.getBoundingClientRect().width;
          n.style.removeProperty('width');
          const positions=[];
          for(const span of n.querySelectorAll('span')){
            const text=span.firstChild;
            for(let i=0;i<text.length;i+=2){
              const range=document.createRange();range.setStart(text,i);range.setEnd(text,i+1);
              const box=range.getBoundingClientRect();
              positions.push({digit:text.data[i],left:box.left,right:box.right,y:box.top});
            }
          }
          return {positions,left:card.left,right:card.right,width:document.documentElement.scrollWidth,wrap:natural>region+.01};
        }finally{n.style.removeProperty('font-size');}
      },scale);
      assert.equal(rendered.width,width);
      assert.equal(rendered.positions.map(x=>x.digit).join(''),application.verify_code);
      assert.ok(rendered.positions.every(x=>x.left>=rendered.left&&x.right<=rendered.right&&x.right>x.left));
      const ys=rendered.positions.map(x=>x.y);
      assert.equal(new Set(ys.slice(0,3)).size,1);assert.equal(new Set(ys.slice(3)).size,1);
      if(scale===1)assert.equal(rendered.wrap,false);
      assert.equal(new Set(ys).size,rendered.wrap?2:1);
    }
    const [frame,back,date]=await Promise.all([waitPage.boundingBox(),
      waitPage.getByRole('button',{name:'回到我的存折',exact:true}).boundingBox(),expiry.boundingBox()]);
    assert.ok(Math.abs(back.x+back.width/2-frame.x-frame.width/2)<.1);
    assert.ok(date.x>=back.x+back.width&&date.height>=44&&back.height>=44);
    const deadline=gift.locator('.j-gift-tools time');
    assert.equal(await expiry.getAttribute('aria-expanded'),'false');
    assert.equal(await expiry.getAttribute('aria-controls'),await deadline.getAttribute('id'));
    assert.equal(await deadline.isVisible(),false);
    await expiry.press('Enter');
    assert.equal(await expiry.getAttribute('aria-expanded'),'true');await deadline.waitFor();
    assert.equal(await deadline.getAttribute('datetime'),application.expires_at);
    assert.match(await deadline.innerText(),/北京时间/);
    const [dateOpen,backOpen,when]=await Promise.all([expiry.boundingBox(),
      waitPage.getByRole('button',{name:'回到我的存折',exact:true}).boundingBox(),deadline.boundingBox()]);
    assert.ok(Math.abs(backOpen.x-back.x)<.1&&Math.abs(dateOpen.x-date.x)<.1);
    assert.ok(Math.abs(backOpen.y-dateOpen.y)<.1&&when.y>=dateOpen.y+dateOpen.height-.1);
    assert.ok(when.width>frame.width*.82&&when.x>=0&&when.x+when.width<=width);
    await expiry.press('Space');
    assert.equal(await deadline.isVisible(),false);
  }
  assert.equal(await gift.getByText('希望你去看海').count(),0);
  await shot(gift,'15');
  await buyer.locator('#view-sent .ui-back:visible').click();
  await buyer.locator('[data-j-page="21"] details.j-more summary').first().click();
  await tap(buyer,'查看同伴分享');await tap(buyer,'回应 阿宁');await shot(buyer,'18');await sheet(buyer,['给你留第一排']);
  await tap(buyer,'我送出的愿望');
  await tap(buyer,'确认 阿川 的收礼申请');await sheet(buyer,[code]);
  await buyer.locator('#view-sent .ui-back:visible').click();await tap(buyer,'查看纪念票');
  await buyer.locator('[data-j-page="06"]:visible button').filter({hasText:'祝福'}).first().click();
  await shot(buyer,'19');
  const shareLink=buyer.locator('[data-j-page="19"] .j-share-details > summary');
  await shareLink.focus();await buyer.keyboard.press('Enter');
  await buyer.locator('#share-card-url').waitFor();
  assert.match(new URL(await buyer.locator('#share-card-url').innerText()).pathname,/^\/h5\/b\//);
  await tap(buyer,'查看封存纪念票');
  await buyer.locator('[data-j-page="06"]:visible').waitFor();
  const pal=await page('/h5/b/'+env.BLESS,'pal');await shot(pal,'20');
  const blessing=pal.locator('#bls-body');
  await pal.setViewportSize({width:320,height:693});
  const empty=await blessing.evaluate(el=>el.getBoundingClientRect().height);
  const long='这段祝福可以输入，也可以在封存前清空。\n'.repeat(12);
  await blessing.fill(long);
  assert.equal(await blessing.inputValue(),long);
  assert.ok(await blessing.evaluate((el,h)=>el.getBoundingClientRect().height>h&&el.scrollHeight>=el.clientHeight,empty));
  await blessing.fill('');
  assert.equal(await blessing.evaluate(el=>el.getBoundingClientRect().height),empty);
  await pal.setViewportSize({width:390,height:844});
  const largeBlessing='愿'.repeat(499)+'𠮷',largeName='阿'.repeat(39)+'𠮷';
  await blessing.focus();await pal.keyboard.insertText(largeBlessing);assert.equal(await blessing.inputValue(),largeBlessing);
  const signature=pal.locator('#bls-name');await signature.focus();await pal.keyboard.insertText(largeName);assert.equal(await signature.inputValue(),largeName);
  await blessing.fill('来自朋友的生日祝福');await pal.locator('#bls-name').fill('小禾');
  await pal.locator('#bls-ok').check();await pal.locator('#bls-submit').click();await shot(pal,'32');
 }
 if(env.PHASE==='blessing-calendar'){
  const p=await page('/h5/b/'+env.BLESS,'calendar-'+env.CALENDAR);
  const form=p.locator('[data-j-page="20"]:visible'), send=form.locator('#bls-submit');
  const text=form.locator('#bls-body'), body='这是只在真实提交时才保存的合成祝福。';
  await text.fill(body);await form.locator('#bls-name').fill('青禾');
  const endpoint=base+'/api/hope/blessings/'+encodeURIComponent(env.BLESS);
  const writes=[];p.on('request',r=>{if(r.url()===endpoint&&r.method()==='POST')writes.push(r);});
  await send.click();
  assert.equal(writes.length,0,'consent and non-empty text are required');
  await form.locator('#bls-ok').check();
  if(env.CALENDAR==='next'){
    await p.route(endpoint,r=>r.fulfill({status:503,json:{detail:'暂时不能提交祝福，请稍后重试。'}}),{times:1});
    await send.click();
    await p.locator('#page-error').getByText('暂时不能提交祝福，请稍后重试。',{exact:true}).waitFor();
    assert.equal(await text.inputValue(),body);
    assert.equal(await form.locator('#bls-ok').isChecked(),true);
    assert.equal(await send.isEnabled(),true);
    assert.equal(writes.length,1);
  }
  if(env.LEGACY==='1')await p.route(endpoint,async r=>{
    const response=await r.fetch(), json=await response.json();
    delete json.remaining_days;
    await r.fulfill({response,json});
  },{times:1});
  const prior=writes.length;
  const result=p.waitForResponse(r=>r.url()===endpoint&&r.ok()&&r.request().method()==='POST');
  await send.evaluate(b=>{b.click();b.click();});
  const ack=await (await result).json();
  assert.equal(ack.unlock_date,env.WHEN);
  assert.equal(ack.remaining_days,env.LEGACY==='1'?undefined:Number(env.DAYS));
  const receipt=p.locator('[data-j-page="32"]:visible');
  await receipt.getByRole('heading',{name:env.TITLE,exact:true}).waitFor();
  assert.equal(writes.length,prior+1,'double activation sends only the current confirmed blessing');
  assert.equal(writes.at(-1).postDataJSON().confirmed_recipient,true);
 }
 if(env.PHASE==='duplicate-name'){
  const p=await page('/h5','share-list-buyer');
  await tap(p,'继续写');
  await p.locator('[data-j-act=hand]:visible').click();
  await p.locator('#j-wish').fill('只和第三席分享。');
  const changes=[];
  p.on('request',r=>{if(r.method()==='POST'&&new URL(r.url()).pathname.endsWith('/share'))changes.push(r);});
  const open=p.locator('[data-j-act=audience]:visible');
  await open.click();
  const radios=p.getByRole('radio');
  await radios.first().waitFor();
  assert.deepEqual(await radios.evaluateAll(list=>list.map(r=>r.parentElement.textContent)),
    ['给 第2席 · 阿宁 看这一句','给 第3席 · 阿宁 看这一句']);
  await selectCompanion(p,0);
  await p.getByRole('button',{name:'暂不分享',exact:true}).click();
  await open.click();await selectCompanion(p,1);
  const send=p.getByRole('button',{name:'仅分享给第3席 · 阿宁',exact:true});
  await send.waitFor();
  assert.equal(changes.length,0);
  await send.click();
  await open.filter({hasText:'第3席 · 阿宁'}).waitFor();
  assert.equal(changes.length,1);
  assert.equal(changes[0].postDataJSON().target_user_id,Number(env.TARGET));
  await p.reload();await tap(p,'继续写');
  await open.filter({hasText:'第3席 · 阿宁'}).waitFor();
  await p.locator('[data-j-act=seal]:visible').click();
  await p.locator('#sheet-note').filter({hasText:'第3席 · 阿宁'}).waitFor();
  await p.locator('#sheet-cancel').click();
 }
 if(env.PHASE==='share-list'){
  const p=await page('/h5','share-list-buyer');
  await tap(p,'继续写');
  const wish='毕业前，我想在台上\n唱完自己写的那首歌。';
  const confirmation=p.locator('[data-j-page="17"]:visible'), changes=[];
  p.on('request',r=>{if(r.method()==='POST'&&new URL(r.url()).pathname.endsWith('/share'))changes.push(r);});
  const prepare=async value=>{
    if(!await p.locator('#j-wish').isVisible())await p.locator('[data-j-act=hand]:visible').click();
    await p.locator('#j-wish').fill(value);
    await p.locator('[data-j-act=audience]:visible').click();
    await selectCompanion(p);
    await confirmation.getByText('阿宁 · 已领取',{exact:true}).waitFor();
    assert.equal(await confirmation.locator('h3').innerText(),value);
  };
  const single=env.ELIGIBLE==='1';
  await prepare(wish);
  assert.equal(await confirmation.locator('.fieldline').count(),single?1:2);
  assert.equal(await confirmation.getByText('小满',{exact:false}).count(),single?0:1);
  assert.equal(await confirmation.getByText('不应展示的未领人',{exact:false}).count(),0);
  await shot(p,'17');
  const cancel=confirmation.getByRole('button',{name:'暂不分享',exact:true});
  if(single){
    await cancel.press('Enter');await confirmation.waitFor({state:'hidden'});
    assert.equal(changes.length,0);
    const long='这是一句较长而仍应按我指定权限保密的真实合成愿望。'.repeat(13);
    await p.setViewportSize({width:320,height:693});
    await prepare(long);
    assert.equal(await confirmation.getByText('小满',{exact:false}).count(),0);
    assert.equal(await confirmation.locator('.fieldline').count(),1);
    const [title,notice,person]=await Promise.all([confirmation.locator('h3').boundingBox(),
      confirmation.locator('.paper .explain').first().boundingBox(),confirmation.locator('.fieldline').boundingBox()]);
    assert.ok(title.height>100&&title.y+title.height<=notice.y&&notice.y+notice.height<=person.y);
    await cancel.press('Enter');await confirmation.waitFor({state:'hidden'});
    assert.equal(changes.length,0);
    await p.setViewportSize({width:390,height:844});
    await prepare(wish);
  }
  const req=p.waitForRequest(r=>r.method()==='POST'&&new URL(r.url()).pathname.endsWith('/share'));
  await confirmation.getByRole('button',{name:'仅分享给阿宁',exact:true}).press('Enter');
  assert.equal((await req).postDataJSON().target_user_id,Number(env.TARGET));
  assert.equal(changes.length,1);
  await confirmation.waitFor({state:'hidden'});
 }
 if(env.PHASE==='seat-note'){
  const p=await page('/h5','stamp-buyer');await tap(p,'我送出的愿望');
  const cards=p.locator('#sent-seats-list .slip');
  const link=cards.nth(1).getByRole('button',{name:'写张便笺'});
  for(const width of [320,390]){
    await p.setViewportSize({width,height:844});
    await link.scrollIntoViewIfNeeded();
    const hit=await link.evaluate(el=>{
      const r=el.getBoundingClientRect(),s=getComputedStyle(el);
      return [s.backgroundColor,s.gap,[-6,r.height+6].every(dy=>
        el.contains(document.elementFromPoint(r.x+r.width/2,r.y+dy)))];
    });
    assert.deepEqual(hit,['rgba(0, 0, 0, 0)','6px',true]);
  }
  await link.press('Enter');
  await p.locator('[data-j-page="14"]').waitFor();
  const req=p.waitForRequest(r=>r.method()==='POST'&&new URL(r.url()).pathname.endsWith('/notes'));
  await sheet(p,['只给选中的这一席','同伴']);
  assert.equal((await req).postDataJSON().recipient_user_id,Number(env.TARGET));
  await cards.nth(1).getByText('已寄一张密封便笺').waitFor();assert(await cards.first().getByRole('button',{name:'写张便笺'}).isVisible());
 }
 if(env.PHASE==='reply-picker'){
  const p=await page('/h5?mock_openid=j-live-picker-viewer','picker-viewer');
  await p.goto(base+'/h5?mock_openid=j-live-picker-viewer');
  const d=p.locator('#input-sheet'), card=p.locator('[data-j-page="21"] .slip');
  const changes=[];p.on('request',r=>{
    if(r.method()==='POST'&&/\/(notes|respond)$/.test(new URL(r.url()).pathname))changes.push(r);
  });
  await card.getByLabel('更多操作').press('Enter');
  const read=card.getByRole('button',{name:'查看同伴分享',exact:true});
  await read.click();
  const reply=card.getByRole('button',{name:'回应 小林',exact:true});
  assert.equal(await reply.evaluate(btn=>{
    const css=getComputedStyle(btn);
    return parseFloat(css.borderTopWidth)>=1&&parseFloat(css.paddingLeft)>=8&&
      css.backgroundColor!=='rgba(0, 0, 0, 0)'&&btn.getBoundingClientRect().height>=44;
  }),true);
  await reply.click();
  const response=p.locator('[data-j-page="18"]:visible'),body=response.locator('textarea');
  assert.equal(await response.locator('h3').innerText(),'毕业前，我想在台上\n唱完自己写的那首歌。');
  await p.setViewportSize({width:320,height:693});
  const empty=await body.evaluate(n=>n.getBoundingClientRect().height);
  const long='这是一段可以编辑、阅读和清空的模拟回应。\n'.repeat(12);
  await body.fill(long);
  assert.equal(await body.inputValue(),long);
  assert.ok(await body.evaluate((el,height)=>el.getBoundingClientRect().height>height&&el.scrollHeight>=el.clientHeight,empty));
  await body.fill('');assert.ok(Math.abs((await body.boundingBox()).height-empty)<1);
  await p.setViewportSize({width:390,height:844});
  await body.fill('演出那天，\n记得给我留个位置。');
  await shot(p,'18');
  await response.getByRole('button',{name:'寄一张密封便笺',exact:true}).press('Enter');
  const chooser=d.getByRole('combobox',{name:'选择同伴',exact:true});await chooser.waitFor();
  assert.equal(await chooser.inputValue(),'');
  assert.equal(await chooser.getByRole('option',{name:/^小林（第/}).count(),2);
  assert.equal(changes.length,0);
  await chooser.selectOption(env.INDEX);
  await d.getByRole('button',{name:'确认收件人',exact:true}).click();
  const note=p.locator('[data-j-page="14"]:visible');
  assert.equal(await note.locator('textarea').inputValue(),'');
  const unsent='这一段只到开封日送给我选择的同伴。';
  await note.locator('textarea').fill(unsent);
  await note.getByRole('button',{name:'先写自己的愿望',exact:true}).press('Enter');
  await d.getByText('这张便笺尚未寄出，切换将舍弃当前尚未发送的内容。',{exact:true}).waitFor();
  assert.equal(changes.length,0);
  await d.getByRole('button',{name:'取消',exact:true}).click();
  await note.waitFor();
  assert.equal(await note.locator('textarea').inputValue(),unsent);
  assert.equal(changes.length,0);
  const a=p.waitForResponse(r=>r.ok()&&r.request().method()==='POST'&&new URL(r.url()).pathname.endsWith('/notes'));
  await note.locator('#sheet-submit').click();
  assert.equal((await a).request().postDataJSON().recipient_user_id,Number(env.TARGET));
  await note.waitFor({state:'hidden'});
  await reply.click();
  assert.equal(await body.inputValue(),'演出那天，\n记得给我留个位置。');
  const ack=p.waitForResponse(r=>r.ok()&&r.request().method()==='POST'&&new URL(r.url()).pathname.endsWith('/respond'));
  await response.getByRole('button',{name:'把回应交给小林',exact:true}).click();
  await ack;await response.waitFor({state:'hidden'});
  assert.equal(changes.length,2);
  const ownDraft=base+'/api/hope/seats/'+env.OWN_SEAT+'/draft';
  async function leaveForOwnDraft(){
    await reply.click();
    await response.getByRole('button',{name:'寄一张密封便笺',exact:true}).click();
    await chooser.selectOption(env.INDEX);
    await d.getByRole('button',{name:'确认收件人',exact:true}).click();
    await note.locator('textarea').fill('不会寄出的草稿');
    await note.getByRole('button',{name:'先写自己的愿望',exact:true}).click();
    await d.locator('#sheet-submit').click();
  }
  // A failed GET must display the ordinary error without sending the note
  // or accidentally opening either of the two same-name recipients' drafts.
  const unavailable='草稿暂时没有加载，请稍后重试。';
  await p.route(ownDraft,r=>r.fulfill({status:503,json:{detail:unavailable}}),{times:1});
  await leaveForOwnDraft();
  await p.locator('#page-error').getByText(unavailable,{exact:true}).waitFor();
  assert.equal(changes.length,2);
  await p.goBack();await card.waitFor();
  await card.getByLabel('更多操作').press('Enter');
  await read.click();await reply.waitFor();
  const draft=p.waitForResponse(r=>r.ok()&&r.request().method()==='GET'&&r.url()===ownDraft);
  await leaveForOwnDraft();
  await draft;await p.locator('#view-studio').waitFor();
  assert.equal(changes.length,2);
 }
 if(env.PHASE==='invite-first-note'){
   const p=await page('/h5/c/'+env.INV,'invite-note-guest'), nav=p.locator('[data-j-page="13"]:visible');
   const actions=[];p.on('request',r=>{
     if(r.method()==='POST'&&/\/(claim|notes)$/.test(new URL(r.url()).pathname))actions.push(r);
   });
   await p.locator('#btn-unbox-skip').click();await nav.waitFor();
   await shot(p,'13');
   const leave=nav.getByRole('button',{name:'确认领取，先留张便笺',exact:true});
   await leave.click();
   const modal=p.locator('#input-sheet');await modal.waitFor();
   assert.match(await modal.innerText(),/不会收款/);
   assert.equal(actions.length,0);
   await modal.locator('#sheet-cancel').click();await nav.waitFor();
   assert.equal(actions.length,0);
   await leave.click();
   await sheet(p,['阿宁']);
   const note=p.locator('[data-j-page="14"]:visible');await note.waitFor();
   assert.equal(actions.length,1);
   assert.match(new URL(actions[0].url()).pathname,/\/claim$/);
   assert.notEqual(await note.locator('h3').innerText(),'这只是邀请署名');
   const sent=p.waitForResponse(r=>r.ok()&&r.request().method()==='POST'&&new URL(r.url()).pathname.endsWith('/notes'));
   await sheet(p,['这张便笺用实际领取后的权限寄出。','阿宁']);
   assert.equal((await sent).request().postDataJSON().recipient_user_id,Number(env.TARGET));
   assert.equal(actions.length,2);
 }
 if(env.PHASE==='opened-gift-scope'){
   const p=await page('/h5','scope-'+env.VIEWER);
   const publicDocument=new URL(p.url());
   const received=env.VIEWER==='recipient',bound=env.BOUND==='1';
   await tap(p,'打开');await tap(p,'打开这份礼物');
   const read=p.getByRole('button',{name:'读 小林 的礼物',exact:true});
   await read.press('Enter');
   const letter=p.locator('[data-j-page="16"]:visible');
   await letter.getByText('这是一封合成礼物。',{exact:true}).waitFor();
   assert.equal(await letter.evaluate(el=>Boolean(el.closest('dialog'))),false);
   await p.waitForFunction(()=>document.activeElement===document.querySelector('[data-j-page="16"] .bar h2'));
   // PR9 keeps the originally signed public document URL unchanged. Only
   // the in-memory entry index and its generic restore view enter history.
   assert.equal(publicDocument.pathname,'/h5/app');
   assert(!publicDocument.search || publicDocument.search==='?view=home');
   assert.equal(p.url(),publicDocument.href);
   assert.deepEqual(await p.evaluate(()=>[Object.keys(history.state).sort(),history.state.hopeView]),
     [['hopePage','hopeView'],'home']);
   const scope=bound?'仅双方可见':'仅赠送人可见';
   const note=received?'只有你和小林能读到这份礼物。':
     bound?'只有你和已绑定的收件人能读到这份礼物。':'现在只有你能读到；绑定收件人后，对方也可以打开。';
   assert.equal(await letter.locator('.locked').innerText(),scope);
   assert.equal(await letter.locator('.hint').innerText(),note);
   for(const width of [320,390]){
     await p.setViewportSize({width,height:width===320?693:844});
     await p.evaluate(()=>document.fonts.ready);
     const [title,scopeBox]=await Promise.all([letter.locator('.bar h2').boundingBox(),letter.locator('.locked').boundingBox()]);
     assert.ok(title.x+title.width<=scopeBox.x+1&&scopeBox.x+scopeBox.width<=width);
     assert.ok(await letter.evaluate(el=>el.scrollWidth<=el.clientWidth+1));
     if(env.HOPE_VISUAL_DIR)await letter.screenshot({path:path.join(env.HOPE_VISUAL_DIR,
       'j16-'+env.VIEWER+'-'+(bound?'bound':'unbound')+'-'+width+'.png'),animations:'disabled'});
   }
   if(received){
     await p.goBack();await read.waitFor();
     await p.waitForFunction(()=>document.activeElement?.textContent==='读 小林 的礼物');
     assert.equal(await p.locator('#gift-letter-content').evaluate(el=>el.childElementCount),0);
     const rechecked=p.waitForResponse(resp=>resp.ok()&&resp.request().method()==='GET'&&
       new URL(resp.url()).pathname.endsWith('/open-items'));
     await p.goForward();await rechecked;await letter.waitFor();
     await letter.getByRole('button',{name:'返回',exact:true}).press('Enter');await read.waitFor();
     // Select the home action as soon as the reopened letter mounts. Route
     // announcements must not steal that focus on the next animation frame.
     const watch=await p.evaluateHandle(()=>({settled:new Promise(resolve=>{
       const host=document.getElementById('view-giftletter');
       const observer=new MutationObserver(()=>{
         const button=host.querySelector('.actions .primary');
         if(!button||host.hidden||host.hasAttribute('aria-busy'))return;
         observer.disconnect();
         button.focus();
         const selected=document.activeElement===button;
         requestAnimationFrame(()=>resolve([selected,document.activeElement===button]));
       });
       observer.observe(host,{childList:true,subtree:true,attributes:true,attributeFilter:['aria-busy','hidden']});
     })}));
     await read.press('Enter');await letter.waitFor();
     assert.deepEqual(await watch.evaluate(w=>w.settled),[true,true],'home action must keep focus across the first frame');
     await watch.dispose();
     await p.keyboard.press('Enter'); // Do not silently refocus the button.
   }else{
     await letter.getByRole('button',{name:'回到我的存折',exact:true}).press('Enter');
   }
   await p.locator('[data-j-page="21"]:visible').waitFor();
   assert.equal(await p.locator('#gift-letter-content').evaluate(el=>el.childElementCount),0);
 }
 if(env.PHASE==='late'){
  // A minimally disclosed EXPIRED response goes directly to the approved
  // unavailable screen. Do not require the old decorative envelope click
  // before explaining that this invitation cannot be claimed.
  const guest=await page('/h5/c/'+env.OLD,'late');
  const expired=guest.locator('[data-design="41"]:visible');await expired.waitFor();
  assert(await guest.locator('#invite-unbox').isHidden());
  assert(await expired.getByText('这份邀请已过期',{exact:true}).isVisible());
  assert.equal(await expired.getByRole('button',{name:/领(?:取|下)|确认免费/}).count(),0);
  assert.equal(await expired.getByText('朋友不能提前看到的便笺',{exact:true}).count(),0);
  await shot(guest,'31');
 }
 if(env.PHASE==='open'){
  const gift=await page('/h5','gift');
  await tap(gift,'打开');await tap(gift,'打开这份礼物');await tap(gift,'读 小林 的礼物');await shot(gift,'16');
  assert(await gift.getByText('希望你去看海').isVisible());
  assert(await gift.getByText('只有你和小林能读到这份礼物。',{exact:true}).isVisible());
 }
 assert.deepEqual(errors,[]);
} finally{await b.close();}
})().catch(e=>{console.error(e);process.exitCode=1});

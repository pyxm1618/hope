'use strict';
const assert=require('node:assert/strict');
const {chromium}=require('playwright');
const {HOPE_BROWSER_ORIGIN:base,HOPE_VISUAL_DIR:proof,PHASE}=process.env;
assert.match(base,/^http:\/\/127\.0\.0\.1:\d+$/);
(async()=>{
 const browser=await chromium.launch({headless:true,executablePath:process.env.HOPE_CHROMIUM_EXECUTABLE,args:['--mute-audio']});
 try{
  const p=await browser.newPage({viewport:{width:390,height:693},isMobile:true,hasTouch:true,reducedMotion:'reduce'});
  p.setDefaultTimeout(8000);
  const errors=[],reads=[];
  p.on('pageerror',e=>errors.push(e.message));
  await p.route('**/*',r=>{
    const u=new URL(r.request().url());
    if(u.origin!==base)return r.abort();
    if(r.request().method()==='POST')reads.push(u.pathname);
    return r.continue();
  });
  const btn=(root,name)=>root.getByRole('button',{name,exact:true});
  const home=p.locator('.wish-book');
  const cards=home.locator('.wish-leaf').filter({hasText:'送出的礼物'});
  const shot=async name=>{
    await p.evaluate(()=>document.fonts.ready);
    assert(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
    if(proof)await p.screenshot({path:proof+'/gift-archive-'+name+'.png'});
  };
  await p.goto(base+'/h5?mock_openid=gift-archive-sender');
  await btn(home,'再送礼').waitFor();
  if(PHASE==='combined'){
    assert.equal(await home.getByText(/还有 4 份礼物可以送/).count(),2);
    await cards.scrollIntoViewIfNeeded();
    await shot('four');
    await btn(cards,'送礼物给朋友').tap();
    const heading=p.locator('#sent-heading');
    await heading.locator('.ff-main').waitFor();
    assert.match(await heading.innerText(),/4\s*份/);
    await shot('manage-four');
    await heading.locator('.ff-main').tap();
    await p.locator('#sheet-fields textarea').fill('希望你一直有好心情。');
    await p.locator('#sheet-submit').tap();
    await p.locator('.hg-who input').fill('小星');
    await p.locator('.hg-from textarea').fill('小林');
    await p.locator('#sheet-submit').tap();
    await p.locator('#input-sheet[data-design="20"] #sheet-submit').tap();
    await p.locator('#share-card-modal[open] #btn-close-card').tap();
    assert.match(await heading.innerText(),/3\s*份/);
    await shot('manage-three');
    await heading.locator('.ui-back').tap();
    await home.waitFor();
    assert.equal(await home.getByText(/还有 3 份礼物可以送/).count(),2);
    const original=home.locator('.wish-leaf[data-state=writing]');
    await original.scrollIntoViewIfNeeded();
    await shot('three');
    await btn(original,'送礼物给朋友').tap();
    await heading.locator('.ff-main').waitFor();
    assert.match(await heading.innerText(),/3\s*份/);
    assert.equal(await p.locator('#sent-seats-list .invite-row-link').count(),1);
    assert.equal(reads.filter(path=>path.endsWith('/invite')).length,1);
    assert.deepEqual(errors,[]);
    return;
  }
  assert.equal(await cards.count(),2);
  assert.equal(await btn(cards,'继续写').count(),0);
  if(PHASE==='sent'){
    assert.equal(await btn(home,'继续写').count(),1);
    assert.equal(await home.getByText(/501\s*份礼物可以送/).count(),3);
    const unsent=cards.filter({hasNotText:/收到 1 封回信/});
    await unsent.scrollIntoViewIfNeeded();
    await shot('501');
    await btn(unsent,'送礼物给朋友').tap();
    await p.locator('#sent-heading .ff-main').waitFor();
    assert.match(await p.locator('#sent-heading').innerText(),/501\s*份/);
    assert.equal(await p.locator('#sent-seats-list [data-available=true]').count(),1);
    await p.locator('#sent-heading .ui-back').tap();
    const sent=cards.filter({hasText:/收到 1 封回信/});
    await sent.scrollIntoViewIfNeeded();
    assert.match(await sent.innerText(),/501\s*份礼物可以送/);
    await shot('sent');
    await btn(sent,'送礼物给朋友').tap();
    await p.locator('#sent-seats-list .ff-record[data-claimed=true]').waitFor();
    assert.match(await p.locator('#sent-heading').innerText(),/501\s*份/);
    await p.goto(base+'/h5?mock_openid=gift-archive-friend');
    await btn(home,'去许愿').waitFor();
    assert.equal(await cards.count(),0);
    assert.equal(await home.getByText('愿望已封存',{exact:true}).count(),1);
    assert.deepEqual(reads,[]);
  }else{
    assert.equal(await btn(cards,'送礼物给朋友').count(),0);
    assert.equal(await btn(cards,'查看赠送记录').count(),2);
    await btn(cards,'拆回信').tap();
    await btn(p,'拆开收到的礼物').tap();
    await p.locator('.fa-letter').tap();
    await p.getByText('愿我们明年再相聚',{exact:true}).waitFor();
    assert.equal(await p.locator('.wish-original').count(),0);
    assert.equal(reads.length,1);assert.match(reads[0],/\/letters\/\d+\/read$/);
    await shot('reply');
  }
  assert.deepEqual(errors,[]);
 }finally{await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});

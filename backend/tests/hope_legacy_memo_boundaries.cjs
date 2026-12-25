'use strict';
const {chromium}=require('playwright'),assert=require('node:assert/strict');
const origin=process.env.HOPE_BROWSER_ORIGIN,mode=process.env.HOPE_LEGACY_MEMO_MODE;
assert.match(origin,/^http:\/\/127\.0\.0\.1:\d+$/);
(async()=>{
 const browser=await chromium.launch({headless:true,executablePath:process.env.HOPE_CHROMIUM_EXECUTABLE,args:['--mute-audio']});
 try{
  const p=await browser.newPage({viewport:{width:390,height:844}}),posts=[];
  p.setDefaultTimeout(6500);
  await p.route('**/*',r=>new URL(r.request().url()).origin===origin?r.continue():r.abort());
  p.on('request',r=>{if(r.method()==='POST'&&/\/seats\/\d+\/(invite|gift)$/.test(new URL(r.url()).pathname))posts.push(r.postDataJSON());});
  await p.goto(origin+'/h5?mock_openid=legacy-memo-'+mode);
  await p.getByRole('button',{name:'我送出的愿望',exact:true}).first().click();
  const open=p.getByRole('button',{name:'请你写（发邀请+夹便笺）',exact:true}).first();
  if(!await open.count())await p.locator('details.j-seat-more').first().locator('summary').click();
  await open.click();
  const isGift=mode==='gift';
  if(isGift)await p.getByRole('button',{name:'我替对方许愿',exact:true}).click();
  const form=p.locator('#input-sheet[open]'),fields=form.locator('#sheet-fields input,#sheet-fields textarea');
  const original=isGift?['旧版代写正文','本人','老朋友']:['老朋友','本人','旧版随附便笺'];
  for(let i=0;i<original.length;i++)await fields.nth(i).fill(original[i]);
  const memo=form.locator('.j-private-memo input');
  if(!await memo.isVisible())await form.locator('.j-private-memo summary').click();
  const oversize='请'.repeat(77)+'编号128';
  assert.equal([...oversize].length,82);await memo.fill(oversize);
  assert.equal(await memo.inputValue(),oversize);
  // Do not silently truncate or write an invalid draft.
  assert.equal(await memo.evaluate(e=>e.validity.valid),false,'82 code points must not be accepted for V1 private memo');
  await form.locator('.j-private-memo summary').click();
  await form.locator('#sheet-submit').click();assert(await form.isVisible());
  assert(await form.locator('.j-private-memo').evaluate(el=>el.open),'the invalid optional memo must reopen for correction');
  assert.equal(posts.length,0);assert.equal(await memo.inputValue(),oversize);
  for(let i=0;i<original.length;i++)assert.equal(await fields.nth(i).inputValue(),original[i]);
  const valid='请'.repeat(74)+'𠮷编号128';assert.equal([...valid].length,80);
  await memo.fill('');await memo.focus();await p.keyboard.insertText(valid);assert.equal(await memo.inputValue(),valid);
  const result=p.waitForResponse(r=>r.request().method()==='POST'&&r.url().endsWith(isGift?'/gift':'/invite'));
  await form.locator('#sheet-submit').click();assert.equal((await result).status(),200);
  const receipt=await p.request.get(origin+'/api/hope/experiences/'+process.env.HOPE_LEGACY_MEMO_EXP+'/sent');
  assert(receipt.ok());const data=await receipt.json();
  const row=data.seats.find(s=>isGift?s.gift:s.display_label==='老朋友');
  assert.equal(data.product_version,1);assert(row);assert.equal(posts.length,1);assert.equal(posts[0].buyer_private_memo,valid);
  assert.equal(row.buyer_private_memo,valid);assert.equal([...row.buyer_private_memo].length,80);
  console.log(mode,'legacy memo valid 80 code points persisted exactly; invalid 82 kept in editor');
 }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});

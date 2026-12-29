const assert=require('node:assert/strict'),{chromium}=require('playwright'),base=process.env.HOPE_BROWSER_ORIGIN;
assert.match(base,/^http:\/\/127\.0\.0\.1:\d+$/);
(async()=>{const b=await chromium.launch({headless:true,executablePath:process.env.HOPE_CHROMIUM_EXECUTABLE,args:['--mute-audio']});try{
const p=await b.newPage({viewport:{width:390,height:693},hasTouch:true,isMobile:true,reducedMotion:'reduce'});p.setDefaultTimeout(6500);await p.route('**/*',r=>new URL(r.request().url()).origin===base?r.continue():r.abort());let toneUrl='',sent=[],writes=[];
p.on('request',r=>{if(r.method()==='POST'&&r.url().endsWith('/ai/tone')){sent.push(r.postDataJSON());toneUrl=r.url();}if(r.method()==='PUT'&&r.url().endsWith('/draft'))writes.push(r.postDataJSON())});
await p.goto(base+'/h5?mock_openid=folio-36-'+process.env.CHECK_ADOPT);await p.locator('#view-home').waitFor();await p.goto(base+'/h5/app?view=checkout');await p.locator('#j-confirm:enabled').click();await p.locator('#j-show-terms').click();await p.locator('#agree-terms').check();await p.locator('#btn-pay').click();await p.locator('#j-idea').waitFor();await p.locator('#j-idea').fill('我想把周末留给家人，就这么写');await p.locator('[data-j-act=ask]:visible').click();await p.getByRole('button',{name:'确认许愿',exact:true}).waitFor();await p.locator('[data-j-act=ask]:visible').click();await p.locator('#j-wish').waitFor();const original=await p.locator('#j-wish').inputValue();
const page=p.locator('#j-studio-screen'),editor=page.locator('#j-wish');
assert.equal(await page.locator('.ws-view-words,[data-j-act=tone],[data-j-act=save],[data-j-act=feedback]').count(),0);
assert(await editor.isEditable());
const changed='每个周末，一起吃顿饭。';
if(process.env.CHECK_ADOPT==='yes'){
  await p.route('**/api/hope/seats/*/draft',async r=>r.request().method()==='PUT'?r.fulfill({status:503,json:{detail:'模拟保存失败'}}):r.continue(),{times:1});
  await editor.fill(changed);
  await page.getByText('未保存',{exact:false}).waitFor();
  assert.equal(await editor.inputValue(),changed);
  await page.getByRole('button',{name:'重试',exact:true}).click();
}else{
  await editor.fill(changed);
}
await page.locator('#j-unsaved').filter({hasText:'已保存'}).waitFor();
assert.equal(writes.at(-1).wish_text,changed);
assert.equal(writes.at(-1).adopt_tone_step,undefined);
assert.equal(sent.length,0);
await p.reload();await p.getByRole('button',{name:'继续写'}).first().click();
assert.equal(await p.inputValue('#j-wish'),changed);
}finally{await b.close()}})().catch(e=>{console.error(e);process.exitCode=1});

const {chromium}=require('playwright'),assert=require('node:assert/strict');
const env=process.env,base=env.HOPE_BROWSER_ORIGIN;
assert.match(base,/^http:\/\/127\.0\.0\.1:\d+$/);
(async()=>{
 const browser=await chromium.launch({headless:true,executablePath:env.HOPE_CHROMIUM_EXECUTABLE});
 try{
  const ctx=await browser.newContext({viewport:{width:390,height:844},isMobile:true,hasTouch:true,locale:'zh-CN'});
  const errors=[],posts=[];
  await ctx.route('**/*',r=>new URL(r.request().url()).origin===base?r.continue():(errors.push('external request'),r.abort()));
  const p=await ctx.newPage();p.setDefaultTimeout(6500);p.on('pageerror',e=>errors.push(String(e)));
  await p.clock.setFixedTime(new Date(env.HOPE_BROWSER_NOW));
  await p.goto(base+'/h5/c/'+encodeURIComponent(env.INV)+'?mock_openid=mock-support-friend');
  if(env.STALE==='1'){
   await p.locator('[data-design="27"]:visible').getByRole('button',{name:'继续写',exact:true}).click();
   const editor=p.locator('#j-wish:visible'); await editor.waitFor();
   assert.equal(await editor.inputValue(),env.WISH);
   await editor.fill('只存在于旧编辑器中的测试增量');
   const admin=await browser.newContext();
   try{
    const origin={'Origin':base};
    const login=await admin.request.post(base+'/api/hope/admin/login',{data:{password:env.ADMIN_PASSWORD},headers:origin});
    assert.equal(login.status(),200);
    const csrf=(await login.json()).csrf_token;
    assert.equal((await admin.request.post(base+'/api/hope/admin/privacy-requests/'+env.RECEIPT+'/complete',
      {data:{impact_reviewed:true},headers:{...origin,'X-CSRF-Token':csrf}})).status(),200);
   }finally{await admin.close();}
   const refused=p.waitForResponse(r=>/\/api\/hope\/seats\/\d+\/draft$/.test(new URL(r.url()).pathname)&&r.request().method()==='PUT');
   await p.getByRole('button',{name:'保存草稿',exact:true}).click();
   const returned=await refused;
   assert.equal(returned.status(),409);assert.equal(returned.headers()['x-hope-error'],'PAIR_UNAVAILABLE');
  }else{
   await p.getByRole('button',{name:'本笔求助与进度',exact:true}).first().click();
   await p.locator('#input-sheet:visible').waitFor(); await p.locator('#sheet-cancel').click();
   await p.getByRole('button',{name:'查看我的草稿',exact:true}).click();
  }
  const panel=p.locator('#joint-unavailable:visible'); await panel.waitFor();
  await panel.locator('summary').click();
  assert.equal(await panel.locator('details p').innerText(),env.WISH);
  assert.equal(await p.locator('#btn-confirm-seal:visible, #btn-ai-send:visible').count(),0);
  assert.ok(!(await p.locator('body').innerText()).includes('这段不应显示'));
  p.on('request',r=>{if(r.method()==='POST')posts.push(new URL(r.url()).pathname);});
  await panel.getByRole('button',{name:'本笔求助与进度',exact:true}).click();
  await p.locator('#sheet-fields textarea').fill('请核对这份邀请。');
  const path='/api/hope/experiences/'+env.EID+'/help';
  const resp=p.waitForResponse(r=>new URL(r.url()).pathname===path&&r.request().method()==='POST');
  await p.locator('#sheet-submit').click();assert.equal((await resp).status(),200);
  assert.deepEqual(posts,[path]);assert.deepEqual(errors,[]);
 }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});

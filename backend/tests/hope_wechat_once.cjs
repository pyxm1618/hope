'use strict';
// Intercept every external navigation before network I/O. Only loopback is allowed.
const assert=require('node:assert/strict'),{chromium}=require('playwright');
const origin=process.env.HOPE_BROWSER_ORIGIN;
assert.match(origin,/^http:\/\/127\.0\.0\.1:\d+$/);
(async()=>{
 const browser=await chromium.launch({headless:true,executablePath:process.env.HOPE_CHROMIUM_EXECUTABLE});
 try{
   const context=await browser.newContext({isMobile:true,hasTouch:true,viewport:{width:390,height:844}});
   const errors=[];let action='cancel',n=0;
   await context.route('**/*',async route=>{
     const url=new URL(route.request().url());
     if(url.origin===origin)return route.continue();
     if(url.origin!=='https://mp.weixin.qq.com'||url.pathname!=='/mp/subscribemsg'){
       errors.push('outside network');return route.abort();
     }
     ++n;
     const q=url.searchParams;
     assert.equal(q.get('action'),'get_confirm');
     assert.equal(q.get('redirect_url'),'https://fixture.invalid/h5/wechat-reminder/callback');
     const cb=new URL('/h5/wechat-reminder/callback',origin);
     for(const key of ['scene','reserved','template_id'])cb.searchParams.set(key,q.get(key));
     cb.searchParams.set('action',action);
     if(action==='confirm')cb.searchParams.set('openid','fixture-owner');
     await route.fulfill({status:302,headers:{location:cb.href}});
   });
   const p=await context.newPage();p.setDefaultTimeout(6000);
   p.on('pageerror',e=>errors.push(e.name));
   await p.goto(origin+'/h5?mock_openid=fixture-owner');
   const archive=p.locator('#view-privacy'),sheet=p.locator('#input-sheet');
   const view=async()=>{
     await p.goto(origin+'/h5/app?view=privacy');
     await archive.getByRole('button',{name:'设置提醒',exact:true}).click();
     const d=p.locator('dialog[data-design="16"]');const b=d.getByRole('button',{name:/^(开启|取消)微信提醒$/});await b.click();
   };
   for(const choice of ['cancel','confirm']){
     action=choice;
     await view();
     await sheet.getByText(action==='confirm'?/已记录你的同意/:/已取消本次申请/).waitFor();
     assert.equal(p.url(),origin+'/h5/app?view=home');
     await p.locator('#sheet-submit').click();
   }
   await view();await sheet.getByRole('button',{name:'取消微信提醒'}).click();
   await sheet.getByText('已取消微信提醒',{exact:true}).waitFor();
   assert.equal(n,2);assert.deepEqual(errors,[]);
 }finally{await browser.close();}
})().catch(e=>{console.error(e.name,String(e.message).slice(0,320));process.exitCode=1;});

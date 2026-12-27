'use strict';
const assert=require('node:assert/strict'),fs=require('node:fs'),{chromium}=require('playwright');const origin=process.env.HOPE_BROWSER_ORIGIN;
assert.match(origin,/^http:\/\/127\.0\.0\.1:\d+$/);
(async()=>{const b=await chromium.launch({headless:true,executablePath:process.env.HOPE_CHROMIUM_EXECUTABLE,args:['--mute-audio']});
try{const c=await b.newContext({viewport:{width:390,height:693},deviceScaleFactor:1,hasTouch:true,isMobile:true,reducedMotion:'reduce'}), p=await c.newPage();p.setDefaultTimeout(7500);
let outside=[],errors=[],turns=[],art=[];let cbCount=0;
await c.route('**/*',async r=>{const u=new URL(r.request().url());if(u.origin===origin)return r.continue();if(u.origin==='https://mp.weixin.qq.com'&&u.pathname==='/mp/subscribemsg'){
  cbCount++; const cb=new URL('/h5/wechat-reminder/callback',origin);for(const k of ['scene','reserved','template_id'])cb.searchParams.set(k,u.searchParams.get(k));cb.searchParams.set('action','confirm');cb.searchParams.set('openid','fixture-owner');return r.fulfill({status:302,headers:{location:cb.href}});
}outside.push(u.href);return r.abort()});
p.on('pageerror',e=>errors.push(e.message));p.on('request',r=>{if(r.method()==='POST'&&r.url().endsWith('/ai/turn'))turns.push(r.postDataJSON());if(/\/assets\/(folio|visual-c)\//.test(r.url()))art.push(new URL(r.url()).pathname);});
const stage=id=>p.locator('#j-studio-screen[data-design="'+id+'"]');const act=id=>p.locator('#j-studio-screen [data-j-act="'+id+'"]:visible').click();
const cd=await c.newCDPSession(p);await cd.send('DOM.enable');await cd.send('CSS.enable');
const shot=async(id)=>{
 await require('./hope_frozen_capture.cjs')(p);
 const node=await cd.send('DOM.getDocument'); const fonts=[];
 for(const sel of ['[data-design] h2','[data-design] h3','[data-design] textarea','[data-design] .folio-echo','[data-design] .folio-kept','[data-design] .folio-primary','[data-design] .ff-main','[data-design] .ff-lock time']){
   const els=await cd.send('DOM.querySelectorAll',{nodeId:node.root.nodeId,selector:sel}); for(const nodeId of els.nodeIds){try{const f=await cd.send('CSS.getPlatformFontsForNode',{nodeId});if(f.fonts?.length)fonts.push({sel,fonts:f.fonts})}catch{}}
 }
 const fn=process.env.HOPE_VISUAL_DIR;
 if(fn){await p.screenshot({path:fn+'/'+id+'.png'});fs.appendFileSync(fn+'/platform-fonts.jsonl',JSON.stringify({state:id,fonts})+'\n');}
 else await p.screenshot(); // CI still exercises paint, never attempts a root-directory output.
 const dim=await p.evaluate(()=>({w:innerWidth,h:innerHeight,doc:document.documentElement.scrollWidth})); assert.equal(dim.w,390,JSON.stringify(dim)); assert(dim.doc<=390,JSON.stringify(dim));
};
await p.goto(origin+'/h5?mock_openid=fixture-owner');await p.locator('#view-home').waitFor();await p.goto(origin+'/h5/app?view=checkout');
await p.locator('#j-confirm:enabled').click();await p.locator('[data-scene=parents]').click();await p.locator('#j-show-terms').click();await p.locator('#agree-terms').check();await p.locator('#btn-pay').click();await stage('08').waitFor();
assert.match(await p.locator('.folio-gift-link').innerText(),/2\s*份/);await shot('08-empty');await p.locator('#j-idea').fill('我想换工作。');await shot('08-filled-unconsented');await p.locator('[data-j-act=ask]:visible').click();await p.locator('#folio-consent').check();await shot('08-filled-consented');
await p.route('**/api/hope/seats/*/ai/turn',r=>r.fulfill({status:503,contentType:'application/json',body:'{"detail":"模拟暂时不可用"}'}),{times:1});await act('ask');await stage('38').waitFor();await shot('38-retry');await act('retry');
await p.getByRole('heading',{name:'最近哪一刻，你特别想辞职？',exact:true}).waitFor();await shot('11-1-options');
await p.locator('[name=j-answer]').first().check();await act('ask');await p.getByRole('heading',{name:'如果周末不用加班，你还想换工作吗？',exact:true}).waitFor();await shot('11-2-options');
await p.locator('[name=j-answer]').first().check();await act('ask');await p.getByRole('heading',{name:'如果周末能自己安排，你最想做什么？',exact:true}).waitFor();await p.locator('#j-followup').fill('我答应带妈妈去看海，可每次都要加班，已经推了好几次了。');await shot('11-3-free');
await act('ask');await stage('13').waitFor();await p.locator('#j-wish').fill('');await shot('13-empty');assert(await p.locator('[data-j-act=seal]').isDisabled());
const wish='我想留出一个周末，\n陪妈妈去看海。';await p.locator('#j-wish').fill(wish);await shot('13-filled');await Promise.all([p.waitForResponse(r=>r.request().method()==='PUT'&&r.url().endsWith('/draft')),act('save')]);
await p.locator('#toast').waitFor({state:'hidden'});await p.evaluate(()=>{document.scrollingElement.scrollTo(0,0)});await act('tone');await p.locator('#input-sheet[data-design="36"]').waitFor();assert(await p.locator('#sheet-submit').isDisabled());assert.equal(await p.locator('#sheet-submit').evaluate(e=>getComputedStyle(e).backgroundColor),'rgb(184, 151, 144)');await shot('36-unselected');await p.locator('#sheet-fields input[value=gentle]').check();await shot('36-selected');await p.locator('#sheet-cancel').click();
await act('seal');await p.locator('#sheet-submit').click();await p.locator('#input-sheet[data-design="17"]').waitFor();assert.match(await p.locator('#input-sheet').innerText(),/2\s*份礼物可以送/);await p.locator('#toast').waitFor({state:'hidden'});await shot('17-gift-reminder');await p.locator('#sheet-cancel').click();if(await p.locator('#input-sheet').isVisible())await p.locator('#sheet-cancel').click();await stage('15').waitFor();await stage('15').locator('.ff-lock-complete img').evaluate(im=>im.decode());assert.equal(await stage('15').locator('.ff-opening-date').innerText(),'2027 年 12 月 25 日');assert.equal(await stage('15').locator('.ff-lock-complete time').innerText(),'2027.12.25');assert(art.some(u=>/\/v\/[a-f0-9]{24}\/j\/assets\/visual-c\/gift-closed\.webp$/.test(u)));assert(!art.some(u=>/\/lock-(top|bottom|left|right)\.webp$/.test(u)));await shot('15-sealed-2');
const d=p.locator('dialog[data-design="16"]');await p.getByRole('button',{name:'设置提醒',exact:true}).click();await d.getByRole('button',{name:'开启微信提醒',exact:true}).waitFor();await shot('16-1-available');
// Actual confirm through existing history on another tab of the same synthetic identity.
// This leaves the original sealed screen alive, to compare the three reminder states over the correct reference background.
await d.getByRole('button',{name:'暂不设置',exact:true}).click();const q=await c.newPage();q.setDefaultTimeout(8000);q.on('pageerror',e=>errors.push(e.message));await q.goto(origin+'/h5/app?view=home');const archive=q.locator('[data-j-page="21"]');await archive.getByRole('button',{name:'设置提醒',exact:true}).click();await q.locator('dialog[data-design="16"]').getByRole('button',{name:'开启微信提醒',exact:true}).click();await q.locator('#input-sheet').getByText(/已记录你的同意/).waitFor();await q.locator('#sheet-submit').click();assert.equal(cbCount,1);await q.close();
await p.getByRole('button',{name:'设置提醒',exact:true}).click();await d.getByRole('button',{name:'取消微信提醒',exact:true}).waitFor();await shot('16-2-enabled');await d.getByRole('button',{name:'开启短信提醒',exact:true}).click();await d.locator('[type=tel]').waitFor();await shot('16-3-sms');
assert.deepEqual(outside,[]);assert.deepEqual(errors,[]);
}finally{await b.close()}})().catch(e=>{console.error(e);process.exitCode=1;});

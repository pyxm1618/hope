'use strict';
const {chromium}=require('playwright'),assert=require('node:assert/strict');
const base=process.env.HOPE_BROWSER_ORIGIN;
assert.match(base,/^http:\/\/127\.0\.0\.1:\d+$/);
const lines=[
 '写给明年的自己：',
 '今年，我把外婆的食谱带回了家。妈妈说，包饺子最要紧的是大家都在。上周日我试着和面，水加多了，只好一把一把往里添面粉，最后包了足足三百个。',
 '我想把每个月的第一个星期天留给家里人。哪怕只够做一顿早饭，也想让他们坐在桌边，喝杯热茶，等我把最后一碟饺子端上来。',
 '春天去河边放风筝。把去年的断线接好，把搁在阳台上的长尾巴找出来。爸爸要是愿意，就让他牵着线，我在前面举着风筝跑。',
 '夏天找个不太晒的傍晚，带妈妈坐一回渡船。上次她站在甲板上，指给我看她小时候读书的学校。我想把那段路再走一遍，听她多讲一点。',
 '秋天院子里的橘子熟了，挑最甜的两个给外婆，剩下的留着做果酱。去年的玻璃瓶还在柜子里，盖子上有她亲手写的小字。',
 '冬天我们围着茶几，把翻拍好的旧照片按年份排好。把那些我认不出的人和地方，都请他们讲给我听。',
 '想多记住他们说话的声音，还有每次笑起来的样子。每个月有一天，能放下电话，好好看一看围坐在桌旁的这些人。'
];
const start=lines.join('\n\n');
const ending='\n\n  每周日，回家吃饭。';
const long=start+'\n\n要是你打开这封信的时候，恰好也是个星期天，就替我给家里打一个电话吧。问问妈妈，面和好了没有。跟爸爸说一声，留着门，我这就回来。我带了两瓶果酱。'+ending;
const short='每个周日，\n  一起吃顿晚饭。\n\n愿你平安。';
assert.equal(long.length,500);
(async()=>{
 const browser=await chromium.launch({headless:true,executablePath:process.env.HOPE_CHROMIUM_EXECUTABLE});
 try{
  for(const [name,value] of [['long',long],['lines',short]]){
   const p=await browser.newPage({viewport:{width:390,height:720},isMobile:true,hasTouch:true,reducedMotion:'reduce'});
   p.setDefaultTimeout(9000);
   await p.clock.setFixedTime(new Date(process.env.HOPE_BROWSER_NOW));
   await p.route('**/*',r=>new URL(r.request().url()).origin===base?r.continue():r.abort());
   const errors=[],calls=[];
   p.on('pageerror',e=>errors.push(e.name));
   p.on('request',r=>{if(r.method()==='POST')calls.push(new URL(r.url()).pathname)});
   const url=base+'/h5?mock_openid=sealed-text-'+name;
   const click=s=>p.locator(s).first().click();
   const button=label=>p.getByRole('button',{name:label,exact:true}).click();
   const shot=async id=>{
     await p.evaluate(()=>document.fonts.ready);
     await p.waitForTimeout(240);
     if(process.env.HOPE_VISUAL_DIR)await p.screenshot({path:process.env.HOPE_VISUAL_DIR+'/'+id+'.png'});
   };
   await p.goto(url);
   if(process.env.HOPE_SEAL_PHASE==='write'){
     await click('#j-confirm:enabled');await click('#j-show-terms');await p.locator('#agree-terms').check();await click('#btn-pay');
     await p.fill('#j-idea','我想多回家，就这么写');await click('[data-j-act=ask]');await click('[data-j-act=hand]');await p.fill('#j-wish',value);
     await click('[data-j-act=seal]');await click('#sheet-submit');
     await p.locator('#input-sheet[data-design="17"]').waitFor();await click('#sheet-cancel');
     await p.goto(url);await p.locator('.wish-leaf[data-state=sealed]').waitFor();
     assert(!((await p.locator('body').innerText()).includes('回家吃饭')));
   }else{
     for(const first of [true,false]){
       await button('打开');if(first)await button('打开我的愿望');
       const text=p.locator('.wish-original');await text.waitFor();assert.equal(await text.textContent(),value);
       assert.equal(await p.locator('#j-unlock-screen :is(textarea,.fa-compare,input,[role=radio])').count(),0);
       assert.equal(await p.locator('#j-unlock-screen button:visible').count(),1);
       if(first)await shot(name==='long'?'longLetter':'lines');
       if(name==='long')for(const [width,height] of [[320,568],[390,720],[430,932]]){
         await p.setViewportSize({width,height});
         const end=await text.evaluate(el=>{
           const scroller=el.closest('.wish-scroll');scroller.scrollTop=scroller.scrollHeight;
           const r=document.createRange();r.setStart(el.firstChild,el.textContent.length-1);r.setEnd(el.firstChild,el.textContent.length);
           const bounds=r.getBoundingClientRect(),area=scroller.getBoundingClientRect();
           return bounds.top>=area.top-1&&bounds.bottom<=area.bottom+1&&scroller.scrollWidth<=scroller.clientWidth+1;
         });assert(end,'last character must be reachable at '+width);
         if(width===390&&first)await shot('longEnd');
       }
       await p.goto(url);
     }
     assert.equal(calls.filter(x=>x.endsWith('/open')).length,2);
     assert.equal(calls.filter(x=>x.endsWith('/outcome')).length,0);
   }
   assert.deepEqual(errors,[]);await p.context().close();
  }
 }finally{await browser.close()}
})().catch(e=>{console.error(e.message.slice(0,240),e.stack.split('\n').filter(l=>l.includes('.cjs:')).slice(-2));process.exitCode=1});

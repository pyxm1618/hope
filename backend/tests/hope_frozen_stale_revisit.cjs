'use strict';
const assert=require('node:assert/strict'),{chromium}=require('playwright'),base=process.env.HOPE_BROWSER_ORIGIN;assert.match(base,/^http:\/\/127\.0\.0\.1:\d+$/);
(async()=>{const b=await chromium.launch({headless:true,executablePath:process.env.HOPE_CHROMIUM_EXECUTABLE,args:['--mute-audio']});
try{const p=await b.newPage({viewport:{width:390,height:693},hasTouch:true,isMobile:true,reducedMotion:'reduce'});p.setDefaultTimeout(6500);await p.route('**/*',r=>new URL(r.request().url()).origin===base?r.continue():r.abort());
await p.goto(base+'/h5?mock_openid=folio-stale-revisit');await p.locator('[data-design="27"]').getByRole('button',{name:'打开',exact:true}).click();await p.locator('[data-design="28"]').getByRole('button',{name:'打开我的愿望'}).click();
const view=p.locator('[data-design="30"]');await view.waitFor();assert.equal(await p.locator('[data-design="29"]').count(),0);assert.match(await view.innerText(),/我想学会古典吉他/);
assert.equal(await view.locator('.fa-compare').count(),0);assert(!(await view.innerText()).includes('当时的简析'));
await view.getByText('展开当时的对话',{exact:true}).click();assert(!(await view.innerText()).includes('当时的简析'));assert((await view.innerText()).includes('守住陪家人的时间'));
}finally{await b.close()}})().catch(e=>{console.error(e);process.exitCode=1});

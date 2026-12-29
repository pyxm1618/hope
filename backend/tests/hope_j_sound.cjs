'use strict';
// Use real Chromium decoding and Web Audio playback, with a silent test output.
// The recorder observes start offsets, never invitation text or user data.
const {chromium}=require('playwright');
const assert=require('node:assert/strict');
const origin=process.env.HOPE_BROWSER_ORIGIN;
assert.match(origin,/^http:\/\/127\.0\.0\.1:\d+$/);
(async()=>{
  const browser=await chromium.launch({executablePath:process.env.HOPE_CHROMIUM_EXECUTABLE,headless:true,
    args:['--disable-dev-shm-usage','--mute-audio']});
  try{
    const page=await browser.newPage({isMobile:true,hasTouch:true,viewport:{width:320,height:740}});
    page.setDefaultTimeout(7000);
    const errors=[],assets=[],payments=[];
    await page.route('**/*',r=>{
      const u=new URL(r.request().url());
      if(u.origin!==origin){errors.push(u.origin);return r.abort();}
      return r.continue();
    });
    page.on('pageerror',e=>errors.push(e.message));
    page.on('request',r=>{
      if(r.url().endsWith('/hope.mp3'))assets.push(r);
      if(r.method()==='POST'&&r.url().endsWith('/orders'))payments.push(r);
    });
    await page.addInitScript(()=>{
      window.sounds=[];
      const begin=AudioBufferSourceNode.prototype.start;
      AudioBufferSourceNode.prototype.start=function(when,offset,duration){
        const data=this.buffer.getChannelData(0);
        const first=Math.round(offset*this.buffer.sampleRate),end=first+Math.round(duration*this.buffer.sampleRate);
        let peak=0;
        for(let i=first;i<end;i++)peak=Math.max(peak,Math.abs(data[i]));
        window.sounds.push([Math.round(offset*44100),peak,end<=data.length]);
        return begin.apply(this,arguments);
      };
    });
    await page.goto(origin+'/h5?mock_openid=sound-fixture');
    await page.locator('#view-home').waitFor();
    const checkout=async()=>{
      await page.goto(origin+'/h5/app?view=checkout');
      await page.locator('#j-confirm:enabled').waitFor();
    };
    await checkout();
    const menu=page.locator('#j-navigation');const toggle=menu.locator('.j-sound');const openMenu=async()=>{if(!await menu.evaluate(e=>e.open))await menu.locator(':scope > summary').tap();};const shutMenu=async()=>{if(await menu.evaluate(e=>e.open))await menu.locator(':scope > summary').tap();};
    await openMenu();
    const offsets=()=>page.evaluate(()=>sounds.map(x=>x[0]));
    assert.equal(await toggle.getAttribute('data-sound'),'off');
    await toggle.waitFor({state:'visible'});await shutMenu();await page.locator('#j-confirm').tap();
    await page.locator('[data-party="1"]').tap();
    assert.equal(assets.length,0);assert.deepEqual(await offsets(),[]);await page.locator('#j-edit-order').tap();await openMenu();
    await toggle.tap();
    await menu.locator('[data-sound=on]').waitFor();
    assert.equal(assets.length,1);
    assert.match(assets[0].url(),/\/h5\/static\/v\/[0-9a-f]+\/j\/assets\/hope\.mp3$/);
    assert.equal((await assets[0].allHeaders()).cookie,undefined);
    assert.equal((await assets[0].allHeaders()).referer,undefined);
    assert.match((await assets[0].response()).headers()['content-type'],/^audio\/mpeg/);
    await shutMenu();await page.locator('#j-confirm').tap();await page.locator('[data-scene=parents]').tap();await page.locator('[data-scene=choose]').tap();
    const picks=await offsets();
    assert.equal(picks.at(-1),57551);
    await page.locator('#j-show-terms').click();await page.locator('#agree-terms').check();
    assert.deepEqual(await offsets(),picks);
    assert.equal(payments.length,0);
    await page.locator('#j-edit-order').tap();await page.locator('#j-edit-order').tap();
    await page.evaluate(async()=>{
      await HopeJAssets('unlock');
      const result=HopeJMine.outcome({w:{},unlockDate:'2027-12-31',back:()=>{},save:()=>{}});
      document.getElementById('view-checkout').prepend(result);
    });
    const outcome=page.locator('[data-outcome=ACHIEVED]');
    await outcome.tap();
    assert.equal((await offsets()).at(-1),57551,'the mobile click guard must not swallow outcome feedback');
    await outcome.tap();
    assert.equal((await offsets()).length,picks.length+1,'no cue on repeat selection');
    await page.evaluate(()=>document.querySelector('.j-outcome-form').remove());await openMenu();
    await page.emulateMedia({reducedMotion:'reduce'});
    const played=await page.evaluate(()=>{
      const host=document.createElement('div');host.innerHTML='<div class="gift-stage"></div>';document.body.append(host);
      window.sounds.length=0;
      HopeVelvetMotion.openJ(host,false);
      HopeJMotion.parcel(host,'seal');
      HopeJMotion.parcel(host,'invitation');
      HopeJMotion.parcel(host,'arrival');
      HopeVelvetMotion.openJ(host,true);
      HopeJSound.cue('stamp');HopeJSound.cue('ribbon');
      host.remove();return sounds;
    });
    assert.deepEqual(played.map(x=>x[0]),[120836,196909,279597,352583,100770,82909]);
    assert(played.every(([,peak,inside])=>inside&&peak>.03&&peak<.9));
    await toggle.tap();
    await page.evaluate(()=>HopeJSound.cue('seal'));
    assert.equal((await offsets()).length,played.length);
    await toggle.tap();
    await menu.locator('[data-sound=on]').waitFor();
    assert.equal(assets.length,1,'reuse the decoded audio, not a new download');
    await page.evaluate(()=>HopeJMotion.route('vendor'));
    assert.equal(await page.locator('.j-sound:visible').count(),0);
    assert.equal(await toggle.getAttribute('data-sound'),'off');
    await checkout();await openMenu();
    await page.route('**/hope.mp3',r=>r.fulfill({contentType:'audio/mpeg',body:'not audio'}));
    await toggle.tap();
    await menu.locator('[data-sound=error]').waitFor();await shutMenu();
    await page.locator('#j-confirm').tap();await page.locator('#j-order').waitFor();
    assert.deepEqual(await offsets(),[]);
    assert.deepEqual(errors,[]);
  }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});

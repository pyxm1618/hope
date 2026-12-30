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
    await page.locator('#j-confirm:enabled').waitFor();
    const checkout=async()=>{
      await page.goto(origin+'/h5/app?view=checkout');
      await page.locator('#j-confirm:enabled').waitFor();
    };
    await checkout();
    // The archived audio sprite remains independently testable. Never add
    // a real customer preference or require the retired home-page control.
    const isolatedButton=async()=>{
      assert.equal(await page.locator('#front-sound,.j-sound').count(),0);
      await page.evaluate(()=>document.body.append(HopeJSound.button()));
      return page.locator('body > .j-sound');
    };
    assert.equal(await page.locator('#j-navigation').count(),0);
    const offsets=()=>page.evaluate(()=>sounds.map(x=>x[0]));
    assert.equal(await page.locator('#front-sound,.j-sound').count(),0);
    await page.locator('#j-confirm').tap();
    await page.locator('[data-party="1"]').tap();
    assert.equal(assets.length,0);assert.deepEqual(await offsets(),[]);await page.locator('#j-edit-order').tap();
    const toggle=await isolatedButton();
    await toggle.tap();
    await page.locator('body > [data-sound=on]').waitFor();
    assert.equal(assets.length,1);
    assert.match(assets[0].url(),/\/h5\/static\/v\/[0-9a-f]+\/j\/assets\/hope\.mp3$/);
    assert.equal((await assets[0].allHeaders()).cookie,undefined);
    assert.equal((await assets[0].allHeaders()).referer,undefined);
    assert.match((await assets[0].response()).headers()['content-type'],/^audio\/mpeg/);
    await page.locator('#j-confirm').tap();await page.locator('[data-scene=parents]').tap();await page.locator('[data-scene=friends]').tap();
    const picks=await offsets();
    assert.equal(picks.at(-1),57551);
    await page.locator('#j-show-terms').click();await page.locator('#agree-terms').check();
    assert.deepEqual(await offsets(),picks);
    assert.equal(payments.length,0);
    await page.locator('#entry-back').tap();await page.locator('#j-edit-order').tap();
    assert.equal(await page.locator('#j-front .j-sound,#view-home .j-sound').count(),0);
    await page.emulateMedia({reducedMotion:'reduce'});
    const played=await page.evaluate(()=>{
      window.sounds.length=0;
      for(const cue of ['seal','invite','arrival','read','stamp','ribbon'])HopeJSound.cue(cue);
      return sounds;
    });
    assert.deepEqual(played.map(x=>x[0]),[120836,196909,279597,352583,100770,82909]);
    assert(played.every(([,peak,inside])=>inside&&peak>.03&&peak<.9));
    await toggle.tap();
    await page.evaluate(()=>HopeJSound.cue('seal'));
    assert.equal((await offsets()).length,played.length);
    await toggle.tap();
    await page.locator('body > [data-sound=on]').waitFor();
    assert.equal(assets.length,1,'reuse the decoded audio, not a new download');
    await page.evaluate(()=>HopeJMotion.route('vendor'));
    assert.equal(await page.locator('.j-sound:visible').count(),0);
    assert.equal(await toggle.getAttribute('data-sound'),'off');
    await checkout();
    await isolatedButton();
    await page.route('**/hope.mp3',r=>r.fulfill({contentType:'audio/mpeg',body:'not audio'}));
    await toggle.tap();
    await page.locator('body > [data-sound=error]').waitFor();
    await page.locator('#j-confirm').tap();await page.locator('#j-order').waitFor();
    assert.deepEqual(await offsets(),[]);
    assert.deepEqual(errors,[]);
  }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});

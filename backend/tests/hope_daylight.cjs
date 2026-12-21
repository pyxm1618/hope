'use strict';
// Real OAuth mock, quote, CSP, HTTP byte ranges and Chromium media pipeline.
// Only the autoplay denial / failed network are simulated.
const {chromium}=require('playwright');
const assert=require('node:assert/strict');
const origin=process.env.HOPE_BROWSER_ORIGIN;
assert.match(origin,/^http:\/\/127\.0\.0\.1:\d+$/);
(async()=>{
  const browser=await chromium.launch({executablePath:process.env.HOPE_CHROMIUM_EXECUTABLE,headless:true,
    args:['--disable-dev-shm-usage','--autoplay-policy=no-user-gesture-required']});
  try{
    const page=await browser.newPage({viewport:{width:390,height:844},hasTouch:true,isMobile:true});
    const errors=[],media=[],orders=[];
    const clip=page.locator('#daylight video'),cta=page.locator('#j-confirm:enabled');
    const toggle=page.locator('#daylight-toggle'),skip=page.locator('#daylight-skip');
    const scan=user=>page.goto(origin+'/q/FILM01?mock_openid='+user);
    const playing=()=>page.waitForFunction(()=>{
      const v=document.querySelector('#daylight video');
      return v&&!v.paused&&!v.muted&&!v.defaultMuted&&v.volume>0&&v.currentTime>.18;
    });
    const still=async()=>{
      await cta.waitFor();
      assert.equal(await clip.count(),0);
      assert.equal(await page.locator('.shell').evaluate(s=>s.inert),false);
      assert.equal(await page.locator('#checkout-total').textContent(),'¥10.00');
    };
    page.setDefaultTimeout(7500);
    page.on('pageerror',e=>errors.push(e.message));
    page.on('request',r=>{
      if(new URL(r.url()).origin!==origin)errors.push('unexpected external request');
      if(/daylight\.(jpg|mp4)$/.test(r.url()))media.push(r.url());
      if(r.method()==='POST'&&r.url().endsWith('/orders'))orders.push(r.url());
    });

    for(const route of ['/h5/share','/h5/renew']){
      await page.goto(origin+route+'?mock_openid=film-web');await still();
    }
    await page.goto(origin+'/h5?mock_openid=film-web');
    await page.locator('#view-home').waitFor();
    await page.goto(origin+'/h5/app?view=checkout#daylight');await still();
    await scan('film-vendor');await still();
    assert.deepEqual(media,[]);

    await scan('film-fresh');await playing();
    assert.equal(page.url(),origin+'/h5/app?view=checkout');
    assert.equal(await cta.isVisible(),false);
    assert.equal(await page.locator('.shell').evaluate(s=>s.inert),true);
    assert(await clip.evaluate(v=>v.playsInline&&Math.abs(v.duration-19.2)<.05));
    assert(await clip.evaluate(v=>v.webkitAudioDecodedByteCount>0||v.audioTracks?.length>0));
    assert(media.some(url=>url.endsWith('/daylight.mp4')));
    await toggle.tap();
    await toggle.getByText('继续播放').waitFor();
    assert(await clip.evaluate(v=>v.paused));
    await toggle.tap();await playing();
    // A background switch pauses the soundtrack. Returning must never start it again.
    await page.evaluate(()=>{
      Object.defineProperty(document,'hidden',{configurable:true,value:true});
      document.dispatchEvent(new Event('visibilitychange'));
      delete document.hidden;document.dispatchEvent(new Event('visibilitychange'));
    });
    await toggle.getByText('继续播放').waitFor();
    assert(await clip.evaluate(v=>v.paused));
    await toggle.tap();await playing();
    if(!process.env.HOPE_FULL_DAYLIGHT)await clip.evaluate(v=>{v.currentTime=v.duration-.32;});
    else await cta.waitFor({timeout:24000});
    await still();
    await cta.tap();
    await page.locator('#j-order').waitFor();
    assert(!await page.locator('#agree-terms').isChecked());
    assert.equal(orders.length,0);
    const count=media.length;
    await page.reload();await still();
    assert.equal(media.length,count);

    await page.addInitScript(()=>{
      const play=HTMLMediaElement.prototype.play;
      window.attempts=[];
      HTMLMediaElement.prototype.play=function(){
        window.attempts.push([this.muted,this.volume,this.currentTime]);
        if(window.attempts.length===1||!navigator.userActivation.isActive)
          return Promise.reject(new DOMException('Need a tap','NotAllowedError'));
        return play.apply(this,arguments);
      };
    });
    await scan('film-tap');
    await toggle.getByText('有声播放').waitFor();
    assert.deepEqual(await page.evaluate(()=>window.attempts),[[false,1,0]]);
    assert(await clip.evaluate(v=>v.paused&&v.currentTime===0&&!v.muted));
    if(process.env.HOPE_VISUAL_DIR){
      require("node:fs").mkdirSync(process.env.HOPE_VISUAL_DIR,{recursive:true});
      await page.evaluate(async()=>{const i=new Image();i.src=document.querySelector('#daylight video').poster;await i.decode();});
      await page.screenshot({path:process.env.HOPE_VISUAL_DIR+'/daylight.png'});
    }
    await toggle.tap();await playing();
    assert.deepEqual(await page.evaluate(()=>window.attempts),[[false,1,0],[false,1,0]]);
    await clip.evaluate(v=>{v.muted=true;});
    await toggle.getByText('继续播放').waitFor();
    assert(await clip.evaluate(v=>v.paused));
    await toggle.tap();await playing();
    await page.evaluate(()=>{window.previousMovie=document.querySelector('#daylight video');});
    await skip.tap();await still();
    assert(await page.evaluate(()=>previousMovie.paused&&!previousMovie.hasAttribute('src')));
    const afterSkip=media.length;
    await page.reload();await still();
    assert.equal(media.length,afterSkip);
    await page.evaluate(async()=>{
      const s=await (await fetch('/api/hope/session')).json();
      sessionStorage.setItem('hope_v1_checkout_'+s.appid+':'+s.user_id,JSON.stringify({intent:'ci_'+'1'.repeat(24)}));
    });
    await scan('film-tap');await still();
    await page.locator('#pay-result').getByText('核对上次订单（不会付款）').waitFor();
    assert.equal(media.length,afterSkip);

    await page.route('**/daylight.mp4',r=>r.abort());
    await scan('film-offline');await toggle.getByText('有声播放').waitFor();
    await toggle.tap();await still();
    assert.equal(orders.length,0);assert.deepEqual(errors,[]);
  }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});

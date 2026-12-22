const assert = require('node:assert/strict');
const { chromium } = require('playwright');

(async () => {
  const origin=process.env.HOPE_BROWSER_ORIGIN;
  assert.match(origin,/^http:\/\/127\.0\.0\.1:\d+$/);
  const browser=await chromium.launch({executablePath:process.env.HOPE_CHROMIUM_EXECUTABLE,headless:true,args:['--no-sandbox']});
  try{
    for(const width of [320,390,430]){
      const page=await browser.newPage({viewport:{width,height:820},isMobile:true});
      await page.route('**/*',r=>new URL(r.request().url()).origin===origin?r.continue():r.abort());
      await page.goto(origin+'/h5?mock_openid=offline_layout');
      await page.locator('#view-home').waitFor();
      await page.evaluate(()=>window.HopeJAssets('unlock'));
      const evidence=await page.evaluate(()=>{
        const rect=el=>el.getBoundingClientRect();
        const design=el=>{const s=getComputedStyle(el);return {border:parseFloat(s.borderTopWidth),bg:s.backgroundColor,pad:parseFloat(s.paddingLeft)}};
        const controls=['sheet-cancel','sheet-submit','btn-copy-card','btn-close-card','page-retry'].map(id=>design(document.getElementById(id)));
        document.getElementById('view-home').hidden=true;
        document.getElementById('view-unlock').hidden=false;
        const notes={received_notes:[{body:'长便笺。'.repeat(100),sender_display_name:'甲',confirmed_at:'2026-12-24T12:00:00+08:00'},
                                     {body:'第二张',sender_display_name:'乙',confirmed_at:'2026-12-24T12:00:00+08:00'}]};
        const render=w=>window.HopeJJourney.reveal(w,notes,{back(){},restart(){},outcome(){}});
        const el=render(null), bar=el.querySelector('.bar'), ns=el.querySelectorAll('.note');
        const headClear=rect(ns[0]).top>=rect(bar).bottom;
        const stack=parseFloat(getComputedStyle(ns[1]).marginTop);
        const fallback=document.createElement('button'); fallback.className='btn';el.querySelector('.j-unlock-extra').append(fallback);
        controls.push(design(fallback));
        const extraButton=document.createElement('button');extraButton.className='btn small';
        const archive=window.HopeJMine.archiveCard({my_wish_status:'SEALED',unlock_date:'2027-12-24'},null,[extraButton]);
        el.append(archive);archive.querySelector('details').open=true;controls.push(design(extraButton));
        const untouched=getComputedStyle(bar.querySelector('button')).backgroundColor;
        const mix=render({final_wish:'一个愿望',unlock_date:'2027-12-24'}), note=mix.querySelector('.note');
        return {controls,headClear,stack,untouched,mixed:note.previousElementSibling.matches('.memory')&&parseFloat(getComputedStyle(note).marginTop)<0};
      });
      for(const c of evidence.controls){
        assert.ok(c.border>=1 && c.pad>=5 && c.bg!=='rgba(0, 0, 0, 0)',JSON.stringify({width,c,evidence}));
      }
      assert.ok(evidence.headClear&&evidence.stack>0&&evidence.mixed,JSON.stringify(evidence));
      assert.equal(evidence.untouched,'rgba(0, 0, 0, 0)');
      await page.close();
    }
  }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exit(1)});

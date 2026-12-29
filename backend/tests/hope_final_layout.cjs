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
        const untouched=getComputedStyle(el.querySelector('.ui-bar .ui-back')).backgroundColor;
        window.hopeAuditLayoutTaps=[];
        const combined=[false,true].map(history=>{
          const mix=window.HopeJJourney.reveal({final_wish:'手写愿望会换行，最后一行也应该读得到。'.repeat(23),unlock_date:'2027-12-24',
              qa_history:history?[{role:'AI_ASK',content:'以后想记住什么？'},{role:'USER_ANSWER',content:'一段历史。'}]:[]},notes,
              {back(){},restart(){},outcome(){window.hopeAuditLayoutTaps.push('outcome');},...(history?{history(){window.hopeAuditLayoutTaps.push('history');}}:{})});
          const letter=mix.querySelector('.memory.personal'), note=mix.querySelector('.note');
          const text=letter.querySelector('h3');const range=document.createRange();range.selectNodeContents(text);
          const lines=[...range.getClientRects()];
          return {mixed:note.previousElementSibling===letter&&parseFloat(getComputedStyle(note).marginTop)<0,
                  clear:rect(note).top>=Math.max(lines.at(-1).bottom,letter.querySelector('.insight')?.getBoundingClientRect().bottom||0),lines:lines.length,history};
        });
        document.documentElement.style.setProperty('--hope-safe-top','28px');
        document.documentElement.style.setProperty('--hope-safe-bottom','19px');
        const safeScreen=parseFloat(getComputedStyle(el).paddingTop);
        const safeFooter=Number.parseFloat(getComputedStyle(el.querySelector('.actions')).paddingBottom);
        const safeNav=parseFloat(getComputedStyle(document.querySelector('.j-navigation')).paddingBottom);
        const safeWait=parseFloat(getComputedStyle(document.getElementById('page-wait')).top);
        const card=document.getElementById('share-card-modal');
        const tip=document.getElementById('share-card-wechat-tip');tip.hidden=false;
        const undo=window.HopeJFriends.decorateCard({id:'11',title:'邀请卡',scope:'私密',heading:'假日小愿望',codeLabel:'扫码加入',unlockDate:'2027-12-24',text:'离线检验'});
        const tipInPaper=Boolean(tip.closest('[data-j-page="11"] .paper'));
        undo();const tipRestored=tip.parentElement===card&&!tip.classList.contains('explain');
        return {controls,headClear,stack,untouched,combined,safeScreen,safeFooter,safeNav,safeWait,tipInPaper,tipRestored};
      });
      for(const c of evidence.controls){
        assert.ok(c.border>=1 && c.pad>=5 && c.bg!=='rgba(0, 0, 0, 0)',JSON.stringify({width,c,evidence}));
      }
      assert.ok(evidence.headClear&&evidence.stack>0&&evidence.combined.every(x=>x.mixed&&x.clear&&x.lines>5),JSON.stringify(evidence));
      assert.equal(evidence.untouched,'rgba(0, 0, 0, 0)');
      assert.deepEqual([evidence.safeScreen,evidence.safeFooter,evidence.safeNav,evidence.safeWait],[28,0,19,40]);
      assert.ok(evidence.tipInPaper&&evidence.tipRestored);
      await page.getByRole('button',{name:'查看当年的想法',exact:true}).last().click();
      await page.getByRole('button',{name:'记录结果',exact:false}).last().click();
      assert.deepEqual(await page.evaluate(()=>window.hopeAuditLayoutTaps),['history','outcome']);
      await page.goto(origin+'/h5/activate');
      const activation=await page.locator('.j-stall-activation').evaluate(el=>{
        el.style.setProperty('--hope-safe-top','28px'); el.style.setProperty('--hope-safe-bottom','19px');
        return [parseFloat(getComputedStyle(el).paddingTop),parseFloat(getComputedStyle(el.querySelector('.actions')).paddingBottom)];
      });
      assert.deepEqual(activation,[28,19]);
      await page.close();
    }
  }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exit(1)});

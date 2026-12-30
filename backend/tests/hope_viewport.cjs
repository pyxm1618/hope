'use strict';
const assert = require('node:assert/strict');

// Playwright's click scrolls targets into view. Check the original viewport first.
module.exports = async function checkViewport(page, design) {
  const original = page.viewportSize();
  try {
    for (const [index,size] of [original, {width:375,height:620}, {width:320,height:568}, original].entries()) {
      if(index)await page.setViewportSize(size);
      // Measure the initial layout and each resize only after mobile.js has
      // applied the new visual viewport. Never wait for the bounds check to pass.
      await page.waitForFunction(({width,height})=>{
        const view=window.visualViewport;
        if(!view)return innerWidth===width&&innerHeight===height;
        const applied=parseFloat(getComputedStyle(document.documentElement).getPropertyValue('--visible-height'));
        return Math.abs(view.width-width)<=1 && Math.abs(view.height-height)<=1 &&
          Math.abs(applied-view.height)<=1;
      },size,{polling:'raf',timeout:2000});
      const problems = await page.evaluate(async id => {
        await new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(done)));
        const host = [...document.querySelectorAll('[data-design="'+id+'"]')]
          .find(el=>el.getBoundingClientRect().width);
        if (!host) return ['missing surface'];
        const issues = [];
        const doc = document.scrollingElement;
        if (doc.scrollHeight>innerHeight+1 || doc.scrollWidth>innerWidth+1) issues.push('document overflow');
        const bar = host.querySelector('.ui-bar');
        if(bar){
          const brand=bar.querySelector('.ui-brand').getBoundingClientRect();
          if(Math.abs(brand.x+brand.width/2-innerWidth/2)>1)issues.push(['off-center brand',brand.x,brand.width]);
          if(bar.querySelectorAll('.ui-back').length>1)issues.push('duplicate back');
          const back=bar.querySelector('.ui-back');
          if(back){
            const r=back.getBoundingClientRect();
            const style=getComputedStyle(back);
            if(style.borderWidth!=='0px'||style.boxShadow!=='none'||style.outlineStyle!=='none'||style.backgroundImage!=='none'||
               style.backgroundColor!=='rgba(0, 0, 0, 0)')issues.push(['back frame',back.className,style.outline,style.border,style.boxShadow,style.background]);
            if(back.matches(':focus-visible')&&style.textDecorationLine!=='underline')issues.push('missing keyboard focus indication');
            if(r.right>brand.left||r.width<44||r.height<44||!back.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2)))
              issues.push(['back position or hit area',r.x,r.y,r.width,r.height]);
          }
        }
        const actions = host.querySelectorAll('#sheet-submit,.ff-actions button,.fc-page-actions button,.hg-links button,.hg-share,.hg-mast button,.ff-bar button,footer button');
        for (const el of actions) {
          const box = el.getBoundingClientRect();
          if (!el.checkVisibility() || !box.width || !box.height) continue;
          const center = document.elementFromPoint(box.x+box.width/2,box.y+box.height/2);
          if (box.top < -1 || box.bottom > innerHeight+1 || !el.contains(center)) {
            issues.push([el.id||el.className,box.top,box.bottom]);
          }
        }
        return issues;
      }, design);
      assert.deepEqual(problems, [], 'H5 '+design+' at '+size.width+'×'+size.height);
    }
  } finally {
    await page.setViewportSize(original);
  }
};

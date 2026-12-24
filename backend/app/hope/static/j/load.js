'use strict';
// Only the active experience loads its view modules. All entries are local shipped code.
window.HopeJAssets=(()=>{
  const base=new URL('../',document.currentScript.src),seen=new Map();
  const groups={
    checkout:['j/checkout.js'],home:['j-mine','j-friends'],
    studio:['j/folio-studio.js','j-journey','j-friends','j-mine'],unlock:['j-journey','j-friends','j-mine'],
    sent:['j-friends'],invite:['j-friends'],gift:['j-friends'],giftletter:['j-friends'],blessing:['j-friends'],
    orders:['j-mine'],vendor:['j-mine','reports.js','vendor-live.js'],
  };
  function get(name){
    if(!seen.has(name)){
      const css=name.endsWith('.css'),n=document.createElement(css?'link':'script');
      const url=new URL(name,base).href;
      if(css){n.rel='stylesheet';n.href=url;}else{n.src=url;n.defer=true;}
      const pending=new Promise((res,rej)=>{n.onload=res;n.onerror=()=>{seen.delete(name);n.remove();rej(Error('页面资源未加载，请刷新当前页。'));};});
      seen.set(name,pending);document.head.append(n);
    }
    return seen.get(name);
  }
  return name=>Promise.all((groups[name]||[]).flatMap(x=>x.endsWith('.js')?[get(x)]:[get(x+'.css'),get(x+'.js')]));
})();

'use strict';
// Only public, shipped imagery lives here. Neither an invite nor a QR is cached.
window.HopeGiftFolio=(()=>{
 const root=new URL('assets/',document.currentScript.src), ready=new Map(), decoded=new Map();
 const files={
  17:['folio/family'],18:['quill','write-frame','sprig'],19:['ribbon-edge','giving/silk'],
  20:['ribbon-edge','mini-lock','folio/gift-single','visual-c/wax'],21:['quill','folio/gift-single'],
  22:['arrival','arrival-silk'],24:['write-frame','sprig','arrival-silk','velvet/pen'],
  25:['folio/small-box','arrival-silk'],26:['envelopes'],
  41:['expired'],42:['intro','corner-fold']
 };
 const ink={
  20:'待生成邀请卡预览一起许个愿吧这份我已经付好了各自许个愿再给对方留一句祝福前锁上礼盒拆礼物',
  21:'返回只发给这位朋友邀请卡已做好一起许个愿吧这份我已经付好了各自许个愿再给对方留一句祝福前锁上礼盒拆礼物长按识别免费收下请只私发给对方不要发到群里第一个符合条件并确认收下的人会收到这份礼物怎么私发邀请卡复制邀请链接打开完整原图',
  22:'有一句祝福明年才能读到送给来自这份礼物已经为你付好了前锁上礼盒拆礼物立即领取暂不领取',
  26:'还有份礼物可以送想起谁就送给谁邀请记录历史记录朋友需在前领取并锁上礼盒写祝福送礼物邀请记录查看邀请卡写祝愿邀请朋友我的备注待领取已领取已使用可送出填写期已结束前领取并写完',
  41:'这份邀请已过期无法再使用没有留下彼此的祝福查看历史记录重新购买',
  42:'明年的你还想要同一件事吗和 AI 聊清真正想要的锁上礼盒一年后拆开看看今天的自己扫码了解朋友自行购买不占你的赠送名额分享复制链接关闭卡片'
 };
 const src=name=>window.HopePublicAsset(new URL((name.includes('/')?'':'folio-b/')+name+'.webp',root).href);
 function warm(name){
   if(!ready.has(name)){
     const img=new Image();
     img.src=src(name);
     const job=(img.decode?img.decode():new Promise((resolve,reject)=>{
       img.onload=resolve;img.onerror=reject;
       if(img.complete&&img.naturalWidth)resolve();
     })).then(()=>decoded.set(name,img),()=>ready.delete(name));
     ready.set(name,job);
   }
   return ready.get(name);
 }
 const frameNames=Array.from({length:21},(_,i)=>'giving/tie'+String(i+1).padStart(2,'0'));
 const frames=()=>frameNames.map(name=>decoded.get(name));
 function prepareRibbon(){
   if(!matchMedia('(prefers-reduced-motion:reduce)').matches)frameNames.forEach(warm);
   warm('giving/silk');
 }
 function readyArt(id,rows=[],labels='',extraJobs=[]){
   const jobs=['paper','velvet','floret','folio/mark',...files[id]].map(warm);
   if(document.fonts?.load){
     const rowInk=rows.map(s=>(s.display_label??'')+(s.usage_status??'')).join('');
     const words='时光存折年月日0123456789：:，。？·—— '+(ink[id]||'')+(typeof labels==='string'?labels:'')+rowInk;
     const faces=['400 20px XiSong','600 20px XiSong'];
     if(['18','19','20','21','24','25','26'].includes(id))faces.push('400 24px XiHand');
     if(window.HopeType && (id==='20'||id==='21')){
       if(labels.recipient)jobs.push(window.HopeType.loadFamily('XiSong',labels.recipient,600));
       if(labels.sender)jobs.push(window.HopeType.loadFamily('LongCang','—  '+labels.sender,400));
     }
     for(const font of faces)jobs.push(document.fonts.load(font,words));
   }
   let expiry;
   return Promise.race([Promise.allSettled([...jobs,...extraJobs]),new Promise(done=>{expiry=setTimeout(done,4500)})])
     .finally(()=>clearTimeout(expiry));
 }
 function due(iso){if(!iso)return '';const d=new Date(iso);if(!Number.isFinite(+d))return '';
  const parts=Object.fromEntries(new Intl.DateTimeFormat('en-GB',{timeZone:'Asia/Shanghai',month:'numeric',day:'numeric',hour:'2-digit',minute:'2-digit',hourCycle:'h23'}).formatToParts(d).map(x=>[x.type,x.value]));
  return Number(parts.month)+' 月 '+Number(parts.day)+' 日 '+parts.hour+':'+parts.minute;
 }
 function date(s){const m=/^(\d{4})-(\d{2})-(\d{2})/.exec(s??'');return m?m[1]+' 年 '+Number(m[2])+' 月 '+Number(m[3])+' 日':''}
 function dates(t,o,claimDays){const e=window.HopeFolio.e,dt=due(t),opened=date(o),lines=[];
  if(dt)lines.push('<time datetime="'+e(t)+'">'+e(dt)+'</time>'+(claimDays?' 前领取，领取后 7 天内写完':' 前锁上礼盒'));
  if(opened)lines.push('<time datetime="'+e(o)+'">'+e(opened)+'</time> 拆礼物');
  return lines.length?'<p class="ff-dates">'+lines.join('<br>')+'</p>':'';
 }

// Older WebViews expose Path2D and arcTo without the roundRect shortcut.
function roundedFrame(x,y,w,h,r) {
  const path=new Path2D();
  if(typeof path.roundRect==='function')path.roundRect(x,y,w,h,r);
  else {
    path.moveTo(x+r,y);
    path.arcTo(x+w,y,x+w,y+h,r);
    path.arcTo(x+w,y+h,x,y+h,r);
    path.arcTo(x,y+h,x,y,r);
    path.arcTo(x,y,x+w,y,r);
    path.closePath();
  }
  return path;
}

// The invitation preview and the saved PNG share one 3x print master.
function drawInvite(canvas, {recipient, sender, number, deadline, opening, claimDays}, giftImage, qr) {
  canvas.width=1050; canvas.height=1380;
  const c=canvas.getContext('2d'), tau=Math.PI*2;
  c.scale(3,3); c.lineCap='round'; c.lineJoin='round'; c.imageSmoothingQuality='high';
  const paint=(gradient,colors)=>{
    colors.forEach((col,i)=>gradient.addColorStop(i/(colors.length-1),col));
    return gradient;
  };
  const linear=(x,y,X,Y,...colors)=>paint(c.createLinearGradient(x,y,X,Y),colors);
  const disc=(x,y,r,color)=>{c.fillStyle=color;c.beginPath();c.arc(x,y,r,0,tau);c.fill()};
  const line=(d,color,width)=>{c.strokeStyle=color;c.lineWidth=width;c.stroke(new Path2D(d))};
  const fill=(d,color)=>{c.fillStyle=color;c.fill(new Path2D(d))};
  const frame=(p,r)=>roundedFrame(p,p,350-2*p,460-2*p,r);
  const foil=['#a36632','#f5d69b','#b77e42','#f8dfa8','#a66631','#eab974','#f9e5b8','#ae753f'];
  const gold=linear(0,0,360,390,...foil);
  const burgundy='#810e1c',ink='#502718';
  const type=(text,x,y,size,maxWidth,color,weight=600,face='XiSong',anchor='center')=>{
    face=window.HopeType?.readyFamily(face,text,weight) || 'system-ui';
    c.font=weight+' '+size+'px '+face+', "Songti SC", serif';
    const measured=c.measureText(text).width;
    if (measured>maxWidth) c.font=weight+' '+(size*maxWidth/measured)+'px '+face+', "Songti SC", serif';
    c.textBaseline='middle'; c.textAlign=anchor;
    c.fillStyle=color; c.fillText(text,x,y,maxWidth);
  };
  const edge=frame(0,19);
  c.save(); c.clip(edge);
  c.fillStyle=linear(0,0,334,473,'#efd4ae','#fff6e8','#fbe9d9','#fff5e8','#eed1af');
  c.fillRect(0,0,350,460);
  c.fillStyle=paint(c.createRadialGradient(173,174,61,171,225,290),['#fbeade','#fdf0e2ed','#ffecd46e','#b2672422']);
  c.fillRect(0,0,350,460);
  // Deckled fibers with a deterministic seed, identical on reopen.
  let seed=23871;
  const random=()=>((seed=Math.imul(1664525,seed)+1013904223>>>0)/4294967296);
  const tile=document.createElement('canvas');tile.width=tile.height=343;
  const tx=tile.getContext('2d'), grain=tx.createImageData(343,343);
  for(let i=0;i<grain.data.length;i+=4){
    const light=random()>.5;
    grain.data[i]=light?255:107;grain.data[i+1]=light?253:65;grain.data[i+2]=light?243:30;
    grain.data[i+3]=random()*(light?67:10);
  }
  tx.putImageData(grain,0,0);
  for(let n=0;n<4300;n++){
    const x=random()*343,y=random()*343,v=(random()-.5)*6;
    tx.beginPath();tx.moveTo(x,y);tx.quadraticCurveTo(x+2,y+v*.8,x+3+random()*7,y+v);
    tx.lineWidth=.28+random()*.88;tx.strokeStyle=n%2?'#8a5c3213':'#fffefa9c';tx.stroke();
  }
  c.save();c.scale(1/3,1/3);c.globalAlpha=.43;
  c.fillStyle=c.createPattern(tile,'repeat');c.fillRect(0,0,1050,1380);c.restore();
  // Ease the opaque paper around the photographed box into the card.
  const gift=document.createElement('canvas');
  gift.width=giftImage.naturalWidth||giftImage.width;gift.height=giftImage.naturalHeight||giftImage.height;
  const g=gift.getContext('2d'),w=gift.width,h=gift.height;
  g.drawImage(giftImage,0,0);
  // Preserve both tails and the original contact shadow with a soft shaped mask.
  const matte=document.createElement('canvas');matte.width=w;matte.height=h;
  const maskContext=matte.getContext('2d');
  maskContext.scale(w/492,h/236);
  maskContext.shadowColor='#000';maskContext.shadowBlur=22;
  maskContext.fill(new Path2D('M89 110 L116 46 L119 1 L355 0 L392 100 L380 151 Q428 145 493 190 L490 217 L370 225 L293 242 L122 239 L18 222 L-8 196 L37 152 L103 146 Z'));
  g.globalCompositeOperation='destination-in';
  g.drawImage(matte,0,0);
  for(const [dx,dy,fade] of [[w,0,.042],[0,h,.038]]){
    const mask=g.createLinearGradient(0,0,dx,dy);
    mask.addColorStop(0,'transparent');mask.addColorStop(fade,'#000');
    mask.addColorStop(1-fade,'#000');mask.addColorStop(1,'transparent');
    g.fillStyle=mask;g.fillRect(0,0,w,h);
  }
  const giftW=245,giftH=giftW*h/w;
  c.drawImage(gift,175-giftW/2,166-giftH/2,giftW,giftH);
  c.save();c.scale(1/3,1/3);c.globalAlpha=.06;
  c.fillStyle=c.createPattern(tile,'repeat');c.fillRect(0,0,1050,1380);c.restore();
  for(const [inset,radius,width,color] of [
    [1.2,18,2.4,linear(0,0,7,460,'#fffef4','#fae5cb','#ddb27b','#995f36')],
    [2.7,16.7,1.1,'#fffef5'],[4,15.2,.67,gold],[5.3,14,.74,'#fffaf0'],
    [8,12,1.12,gold],[9,11,.75,'#fffdf4'],[10.6,9.4,.47,'#cb9b61']
  ]){
    c.strokeStyle=color;c.lineWidth=width;c.stroke(frame(inset,radius));
  }
  // Folded ribbon ends meet in each corner.
  function corner(x,y,sx,sy){
    c.save();c.translate(x,y);c.scale(sx,sy);
    const ribbon=linear(3,-1,16,13,...foil);
    const curl='M 1 0 C 5 -8 21 -9 17 -2 Q 14 3 1 0 Q 15 1 15 -4 Q 14 -7 1 0 Z';
    const stem='M 10 1 C 20 10 23 -7 33 0 Q 27 -2 22 3 Q 17 7 10 1 Z';
    for(let n=0;n<2;n++){
      c.save();if(n)c.transform(0,1,1,0,0,0);
      c.translate(.4,.7);fill(curl,'#fffdf5');fill(stem,'#fffdf6');c.translate(-.4,-.7);
      fill(stem,ribbon);fill(curl,ribbon);
      line('M 1 0 C 6 -7 20 -9 17 -2 Q 14 3 1 0', '#a771354d',.48);
      line('M 17 0 Q 22 -5 26 -3',ribbon,.65);
      disc(29,-3,.93,'#cf9656');disc(36,1,.65,'#bd8247');
      c.restore();
    }
    disc(.4,.8,3,'#f7d89c');
    disc(0,0,2.8,paint(c.createRadialGradient(-1,-1,.1,0,0,3),['#fff3bd','#d0944c','#8c4d24']));
    c.restore();
  }
  for(const sx of [1,-1])for(const sy of [1,-1])corner(sx===1?20:330,sy===1?20:440,sx,sy);
  function ruling(y,gap,outer){
    for(const s of [-1,1]){
      c.save();c.translate(175,y);c.scale(s,1);
      const metal=linear(gap,0,outer,0,'#a96b32','#dcaf75','#c69158','#dcb57600');
      line('M '+(gap+6)+' .8 H '+outer,'#fffaf1',.8);
      line('M '+(gap+6)+' 0 H '+outer,metal,.63);
      fill('M '+gap+' 0 l3 -1.5 3 1.5 -3 1.5 Z',metal);c.restore();
    }
    if(gap<10){
      c.save();c.translate(175,y);
      for(let j=0;j<4;j++){c.rotate(Math.PI/2);fill('M 0 -.6 Q -3 -3 0 -5 Q 3 -3 0 -.6',linear(-1,0,1,0,'#a96728','#efd592','#b88144'))}
      c.restore();
    }
  }
  ruling(35,number?64:48,137);type(number?'邀请 '+number:'邀请卡预览',175,35,14.4,118,ink);
  type(recipient,175,66,24.5,279,burgundy);
  type('一起许个愿吧。',184,94,22.5,275,burgundy);
  type('这份我已经付好了。',183,244,18.5,280,burgundy);
  type('—  '+sender,288,265,19.6,262,ink,400,'LongCang','right');
  ruling(280,8,147);
  type(claimDays?'领取后 7 天内，写下愿望和回赠。':'各自许个愿，再给对方留一句祝福。',181,297,14.3,288,ink);
  ruling(313,8,147);
  type(deadline+(claimDays?' 前领取':' 前锁上礼盒'),175,330,14.2,286,ink);
  type(opening+' 拆礼物',175,352,14.2,286,ink);
  if(qr){
    // Respect the server-provided quiet zone. One source raster for display and download.
    c.fillStyle='#fff'; c.fillRect(78,361,86,86);
    c.imageSmoothingEnabled=false;
    c.drawImage(qr,80,363,82,82);
    type('长按识别',218,392,16.5,109,burgundy);
    type('免费收下',218,417,16.5,109,burgundy);
  }else{
    // Before confirmation there is neither a number nor a claim code.
    ruling(381,8,119);
    type('待生成邀请卡',175,409,16,190,burgundy);
  }
  c.restore();
}

// Print at 3× from decoded local artwork, the loaded XiSong face and a public QR.
function drawIntro(canvas, art, qr) {
  for (const key of ['intro', 'mark', 'fold']) {
    if (!art[key]?.naturalWidth) throw new Error('Missing intro artwork: '+key);
  }
  if (!qr?.naturalWidth || qr.naturalWidth !== qr.naturalHeight) {
    throw new Error('A decoded square public QR is required.');
  }
  canvas.width=1062; canvas.height=1560;
  const c=canvas.getContext('2d');
  c.scale(3,3); c.imageSmoothingQuality='high';
  const gradient=(x,y,u,v,...colors)=>{
    const g=c.createLinearGradient(x,y,u,v);
    colors.forEach((color,i)=>g.addColorStop(i/(colors.length-1),color));
    return g;
  };
  const stroke=(path,color,width)=>{
    c.strokeStyle=color; c.lineWidth=width;
    c.stroke(typeof path==='string'?new Path2D(path):path);
  };
  const type=(str,x,y,sz,track,color,weight=600)=>{
    const face=window.HopeType?.readyFamily('XiSong',str,weight) || 'system-ui';
    c.font=weight+' '+sz+'px '+face+', serif';
    c.textBaseline='middle'; c.textAlign='left';
    c.fillStyle=color;
    for (const ch of str) {
      c.fillText(ch,x,y);
      x+=c.measureText(ch).width+track;
    }
  };
  c.save();
  c.clip(roundedFrame(0,0,354,520,8.6));
  c.fillStyle=gradient(0,0,354,0,'#efdbca','#fcebdc','#ffefe2','#fdeadd','#f5e1d1','#ecd5c1');
  c.fillRect(0,0,354,520);
  c.fillStyle=gradient(0,0,0,520,'#fff6ee13','#ffebde74','#fff3e700','#ffece180','#fff6e71c');
  c.fillRect(0,0,354,520);

  // Fine ivory fibres, deterministic across previews and exports.
  const tile=document.createElement('canvas');
  tile.width=tile.height=347;
  const t=tile.getContext('2d');
  let seed=4317;
  const rand=()=>((seed=Math.imul(1664525,seed)+1013904223>>>0)/4294967296);
  for (let i=0;i<10800;i++) {
    const x=rand()*347,y=rand()*347;
    const dx=rand()*8+2, dy=rand()*7-6;
    t.beginPath(); t.moveTo(x,y);
    t.quadraticCurveTo(x+dx*.46,y+dy*.48+rand()*4-2,x+dx,y+dy);
    t.strokeStyle=i%2?'#a5673421':'#fffdf2a3';t.lineWidth=.45+rand()*.97;t.stroke();
  }
  c.save(); c.scale(1/3,1/3);
  c.globalAlpha=.19; c.fillStyle=c.createPattern(tile,'repeat'); c.fillRect(0,0,1062,1560);
  c.restore();
  // Extend the contact shadow into the paper below the original crop.
  const image=art.intro, iw=image.naturalWidth, ih=image.naturalHeight-5;
  const top=193, bottom=top+354*ih/iw;
  const shadow=document.createElement('canvas');
  shadow.width=90; shadow.height=108;
  const s=shadow.getContext('2d');
  s.imageSmoothingQuality='high';
  s.drawImage(image,0,ih-4,iw,3,0,0,90,108);
  const fade=s.createLinearGradient(0,0,0,108);
  fade.addColorStop(0,'#000');fade.addColorStop(.15,'#000');fade.addColorStop(.52,'#0005');fade.addColorStop(1,'#0000');
  s.globalCompositeOperation='destination-in';s.fillStyle=fade;s.fillRect(0,0,90,108);
  c.drawImage(shadow,0,bottom-5,354,36);
  const still=document.createElement('canvas');
  still.width=iw;still.height=ih;
  const g=still.getContext('2d');
  g.drawImage(image,0,0);
  const matte=g.createLinearGradient(0,ih-12,0,ih);
  matte.addColorStop(0,'#000');matte.addColorStop(1,'#0000');
  g.globalCompositeOperation='destination-in';g.fillStyle=matte;g.fillRect(0,0,iw,ih);
  c.drawImage(still,0,top,354,bottom-top);
  stroke(roundedFrame(.74,.74,352.52,518.52,7.9),gradient(0,0,0,520,'#fff7eb','#f9e6d1','#f5dfc8','#f0cdaa','#ab774f'),1.5);
  stroke(roundedFrame(1.75,1.75,350.5,516.5,7.2),'#fff9e9bd',.8);
  stroke(roundedFrame(2.55,2.55,348.9,514.9,6.3),gradient(0,0,320,510,'#cf98525c','#e3af5950','#fff8e6a1','#b0773b65'),.5);

  // Folded velvet and the burnished edge of its silk binding.
  const lip='M 100 -11 C 137 1 151 -8 199 16 C 236 34 276 67 318 65 C 337 64 352 60 355 72';
  const drape=new Path2D(lip+' L 360 -44 H 100 Z');
  c.save();
  c.shadowColor='#51230988'; c.shadowBlur=52; c.shadowOffsetY=28;
  c.fillStyle='#5b020e'; c.fill(drape);
  c.shadowBlur=10; c.shadowOffsetY=5;c.shadowColor='#6e300a88';c.fill(drape);
  c.restore();
  c.save();c.clip(drape);
  c.drawImage(art.fold,80,-17.5,287.7,103.08);
  c.restore();
  const piping=new Path2D(lip+' C 353 58 337 63 319 63 C 267 63 227 18 193 7 C 147 -10 134 0 100 -11 Z');
  c.fillStyle=gradient(104,12,348,43,'#ba723c','#ffd492','#8f532d','#f8bd71','#fff2d5','#d89a56','#8a4c1c','#ca8944','#ffedc5','#c68140','#9c642c','#ffe2a6');
  c.fill(piping);
  stroke(lip,gradient(101,0,350,46,'#733312','#ffe9b7','#7d3e14','#ffe3aa','#9a5628'),.63);
  stroke('M 355 72 C 353 58 337 63 319 63 C 267 63 227 18 193 7 C 147 -10 134 0 100 -11','#fff5cdba',.5);

  const red='#710917';
  c.drawImage(art.mark,19,16.1,39.5,32.59);
  type('时光存折',59,32,14.6,2.1,red);
  type('明年的你，',29.5,86.7,34.8,1.6,red);
  type('还想要同一件事吗？',29.5,130,33.8,1.25,red);
  type('和 AI 聊清真正想要的，锁上礼盒。',32,164,15.3,1.45,'#63311c',400);
  type('一年后，拆开看看今天的自己。',32,183.7,15.3,1.45,'#63311c',400);

  const sweep=new Path2D('M 182 513 C 237 484 257 503 292 490 C 312 483 335 475 356 471 C 331 478 310 488 291 491 C 246 503 239 486 182 513 Z');
  c.fillStyle=gradient(180,506,354,475,'#bb742d','#e6a958','#ffe4a8','#b77530','#ebbb76','#bd8035','#f4c98a');c.fill(sweep);
  const plate=roundedFrame(51,406,97,97,4.5);
  c.save();
  c.shadowColor='#79452838'; c.shadowBlur=11; c.shadowOffsetY=3;
  c.fillStyle='#fff'; c.fill(plate);c.restore();
  stroke(plate,'#d1a6779a',.54);
  c.save(); c.imageSmoothingEnabled=false;
  c.drawImage(qr,56,411,87,87); c.restore();
  for (const dx of [-1,1]) for (const dy of [-1,1]) {
    c.save(); c.translate(99.5,454.5);c.scale(dx,dy);
    stroke('M 35.5 43.5 H 43.5 V 35.5',red,.88);
    c.restore();
  }
  stroke('M 169 432 V 477',gradient(169,432,169,477,'#b57932','#f6cb8c','#b57932'),.93);
  type('扫码了解',190,454.5,21.9,3.3,red);
  c.restore();
}

 function invitePrint(canvas,meta,qr){
   const gift=decoded.get('folio/gift-single');
   if(!gift)return false;
   const {recipient,sender,inviteId,deadline,unlockDate}=meta;
   if(!recipient||!sender||!due(deadline)||!date(unlockDate)||(qr&&!inviteId))return false;
   drawInvite(canvas,{recipient,sender,number:inviteId,claimDays:meta.claimDays,deadline:due(deadline),opening:date(unlockDate)},gift,qr);
   return true;
 }
 function introPrint(canvas,qr){
   const art={intro:decoded.get('intro'),mark:decoded.get('folio/mark'),fold:decoded.get('corner-fold')};
   if(!Object.values(art).every(Boolean))return false;
   drawIntro(canvas,art,qr);
   return true;
 }
 return {src,frames,prepareRibbon,readyArt,due,date,dates,invitePrint,introPrint,frame:()=>decoded.get('write-frame')};
})();

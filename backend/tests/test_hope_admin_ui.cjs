const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const vm=require('node:vm');
const el=new Map(), requests=[], listeners={};
let expired=false,reloads=0,seedAppeal=false;
const answers=[], confirmations=[];
function node(){return {value:'',valueAsNumber:NaN,hidden:false,children:[],style:{},get childElementCount(){return this.children.length},setAttribute(k,v){this[k]=v;},addEventListener(){},append(...a){this.children.push(...a)},replaceChildren(...a){this.children=a},remove(){},click(){},reset(){},select(){},focus(){},querySelector(){return this.button??=node()}};}
function find(id){if(!el.has(id))el.set(id,node());return el.get(id);}
const document={getElementById:find,createElement:node,body:node(),
 addEventListener(name,callback){listeners[name]=callback;},
 dispatchEvent(event){listeners[event.type]?.(event);},
};
async function fetch(url,opt={}) {
 requests.push({url,opt});
 const fake={ok:true,json:async()=>({}),blob:async()=>({})};
 if(expired || url.endsWith('/session'))return {ok:false,status:401,json:async()=>({})};
 if(url.endsWith('/login'))fake.json=async()=>({csrf_token:'synthetic_csrf'});
 if(url.endsWith('/financial-review-queue'))fake.json=async()=>({appeals:seedAppeal?[{
   appeal_no:'A-MOCK',out_trade_no:'O-MOCK',status:'SUBMITTED',reason_code:'DUPLICATE_CHARGE',
   reason_detail:'合成订单',created_at:'2026-12-25T03:00:00+00:00',
 }]:[],refunds:seedAppeal?[
   {out_refund_no:'R-UNSENT',needs_original_resume:true,channel_payment_verified:true},
   {out_refund_no:'R-REJECTED',rejected_recovery_available:true,channel_payment_verified:true},
   {out_refund_no:'R-SHORT',out_trade_no:'O-SHORT',status:'SHORT_REFUND_REVIEW'}
 ]:[]});
 if(url.endsWith('/review-followups'))fake.json=async()=>({items:[{kind:'SHORT_REFUND',original_ref:'R-SHORT',evidence_ref:'fixture-123',state:'TAKEN',checked_at:'2026-12-25T00:00:00Z',next_check_at:'2026-12-26T00:00:00Z'}]});
 if(url.includes('/reconciliation?'))fake.json=async()=>({day:'2026-12-20',next_offset:null});
 if(url.endsWith('/metrics'))fake.json=async()=>({as_of:'2026-12-25T03:00:00+00:00',funnel:{promo_codes:{},qualified_conversion_rate:null}});
 return fake;
}
vm.runInNewContext(fs.readFileSync(path.join(__dirname,'../app/hope/static/admin.js'),'utf8'),{document,window:{addEventListener(name,cb){listeners[name]=cb;}},location:{reload(){reloads++;}},CustomEvent:class{constructor(type,init){this.type=type;this.detail=init?.detail;}},fetch,confirm:msg=>{confirmations.push(msg);return true;},
 prompt:()=>answers.shift(),setTimeout:()=>{},URLSearchParams,URL:{createObjectURL:()=>'blob:mock',revokeObjectURL:()=>{}}});
const evt={preventDefault(){}};
(async()=>{
 await new Promise(resolve=>setImmediate(resolve)); // guest session bootstrap settles before user sign-in
 find('admin-password').value='fixture only'; await find('admin-login').onsubmit(evt);
 assert(!find('admin-workspace').hidden);
 assert.equal(find('admin-message').textContent,'已登录；管理会话最多保留 30 分钟');
 seedAppeal=true;
 await find('admin-refresh').onclick();
 const shortPanel=find('admin-refunds').children[2].children.find(n=>n.children.some(v=>v.textContent==='保存跟进'));
 const [summary,state,ref,date,save,out]=shortPanel.children;
 ref.value='';await save.onclick();assert.match(out.textContent,/请填写/);
 assert.equal(find('admin-refunds').children[2].children.includes(shortPanel),true);
 ref.value='fixture-123';date.value='2026-12-26T08:00';date.valueAsNumber=Date.parse('2026-12-26T00:00:00Z');
 state.value='TAKEN';await save.onclick();
 assert.match(out.textContent,/fixture-123/);
 assert.equal(find('admin-refunds').children[2].children.includes(shortPanel),true);
 const approve=find('admin-appeals').children[0].children.find(btn=>btn.textContent==='核准退款');
 answers.push('1.234');
 await approve.onclick();
 assert.equal(requests.filter(r=>r.url.endsWith('/A-MOCK/review')).length,0);
 assert.match(find('admin-message').textContent,/两位小数/);
 answers.push('4.20','合成测试');
 await approve.onclick();
 const issued=requests.filter(r=>r.url.endsWith('/A-MOCK/review'));
 assert.equal(issued.length,1);
 assert.deepEqual(JSON.parse(issued[0].opt.body),{
   decision:'APPROVE_REFUND',approved_refund_fen:420,resolution_note:'合成测试',
 });
 for(const [i,num,title,message] of [[0,'R-UNSENT','核准恢复原未发送退款',/尚未外发/],
      [1,'R-REJECTED','核准恢复渠道已拒绝的原退款',/上次已请求，渠道明确拒绝.*同一退款号和原核准金额/]]){
   const button=find('admin-refunds').children[i].children.find(b=>b.textContent===title);
   assert(button);await button.onclick();assert.match(confirmations.at(-1),message);
   assert.equal(requests.filter(r=>r.url.endsWith('/'+num+'/resume-original')&&r.opt.method==='POST').length,1);
 }
 seedAppeal=false;
 find('admin-refund-no').value='ordinary-fixture';
 expired=true;await find('admin-query').onsubmit(evt);
 assert(find('admin-workspace').hidden);
 assert.equal(find('admin-refund-no').value,'');
 expired=false;find('admin-password').value='fixture only';
 await find('admin-login').onsubmit(evt);
 await find('admin-logout').onclick();
 assert(requests.some(x=>x.url.endsWith('/logout')&&x.opt.method==='POST'&&x.opt.headers['X-CSRF-Token']==='synthetic_csrf'));
 assert(find('admin-workspace').hidden);
 find('admin-password').value='fixture only';
 await find('admin-login').onsubmit(evt);
 listeners.pagehide();
 assert(find('admin-workspace').hidden);
 assert.equal(find('admin-password').value,'');
 listeners.pageshow({persisted:true});
 assert.equal(reloads,1);
 const html=fs.readFileSync(path.join(__dirname,'../app/hope/static/admin.html'),'utf8');
 assert(!html.includes('id="promo-create"') && html.includes('id="codes-create"'));
 console.log('Admin UI mocked DOM: sign-in, session expiry, logout and history restoration PASS');
})().catch(e=>{console.error(e);process.exitCode=1});

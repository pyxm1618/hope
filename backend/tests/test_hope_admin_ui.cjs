const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const vm=require('node:vm');
const el=new Map(), requests=[], listeners={};
let invalidCapacity=false,expired=false,reloads=0,seedAppeal=false;
const answers=[];
function node(){return {isConnected:true,dataset:{},value:'',valueAsNumber:NaN,hidden:false,children:[],style:{},get childElementCount(){return this.children.length},addEventListener(){},append(...a){this.children.push(...a)},replaceChildren(...a){this.children=a},remove(){},click(){},reset(){},select(){},focus(){},querySelector(){return this.button??=node()}};}
function find(id){if(!el.has(id))el.set(id,node());return el.get(id);}
const document={getElementById:find,createElement:node,body:node(),
 addEventListener(name,callback){listeners[name]=callback;},
 dispatchEvent(event){listeners[event.type]?.(event);},
};
async function fetch(url,opt={}) {
 requests.push({url,opt});
 const fake={ok:true,json:async()=>({}),blob:async()=>({})};
 if(expired || url.endsWith('/session'))return {ok:false,status:401,json:async()=>({})};
 if(url.endsWith('/ai-capacity'))fake.json=async()=>invalidCapacity?{}:{
   day:'2026-12-24',day_limit:12,used:0,protected:0,available:12,available_seats:0,
   attempts_per_person:22,max_people:10000,revision:0,
 };
 if(url.endsWith('/login'))fake.json=async()=>({csrf_token:'synthetic_csrf'});
 if(url.endsWith('/desk/orders/O-MOCK'))fake.json=async()=>({
   appeal:{appeal_no:'A-MOCK'},refund_bases:{PAYMENT_ERROR:'误扣或重复扣款'},remaining_fen:1000,split_state:'NONE',
 });
 if(url.endsWith('/financial-review-queue'))fake.json=async()=>({appeals:seedAppeal?[{
   appeal_no:'A-MOCK',out_trade_no:'O-MOCK',status:'SUBMITTED',reason_code:'DUPLICATE_CHARGE',
   reason_detail:'合成订单',created_at:'2026-12-25T03:00:00+00:00',
 }]:[],refunds:[]});
 if(url.includes('/reconciliation?'))fake.json=async()=>({day:'2026-12-20',generated_at:'2026-12-20T03:00:00+00:00',next_offset:null});
 if(url.endsWith('/metrics'))fake.json=async()=>({as_of:'2026-12-25T03:00:00+00:00',funnel:{promo_codes:{},qualified_conversion_rate:null}});
 return fake;
}
vm.runInNewContext(fs.readFileSync(path.join(__dirname,'../app/hope/static/admin.js'),'utf8'),{document,window:{HopeOpsDialog:{refundImpact:()=>'已核对',form:async(_title,fields)=>fields.map(()=>answers.shift()||''),confirm:async()=>true,notice:async()=>[]},addEventListener(name,cb){listeners[name]=cb;}},location:{reload(){reloads++;}},CustomEvent:class{constructor(type,init){this.type=type;this.detail=init?.detail;}},fetch,confirm:()=>true,
 prompt:()=>answers.shift(),setTimeout:()=>{},URLSearchParams,URL:{createObjectURL:()=>'blob:mock',revokeObjectURL:()=>{}}});
const evt={preventDefault(){}};
(async()=>{
 await new Promise(resolve=>setImmediate(resolve)); // guest session bootstrap settles before user sign-in
 find('admin-password').value='fixture only'; await find('admin-login').onsubmit(evt);
 assert(!find('admin-workspace').hidden);
 assert.equal(find('admin-message').textContent,'已登录；管理会话最多保留 30 分钟');
 assert.match(find('capacity-seats').textContent,/新购已暂停/);
 assert.equal(find('capacity-people').value,'');
 find('capacity-recommend').onclick();
 assert.equal(find('capacity-people').value,1000);
 invalidCapacity=true;
 await find('admin-refresh').onclick();
 assert.equal(find('capacity-seats').textContent,'名额待核对，请刷新');
 assert(find('capacity-save').disabled);
 invalidCapacity=false;
 seedAppeal=true;
 await find('admin-refresh').onclick();
 const approve=find('admin-appeals').children[0].children.find(btn=>btn.textContent==='核准退款');
 answers.push('1.234');
 await approve.onclick();
 assert.equal(requests.filter(r=>r.url.endsWith('/A-MOCK/review')).length,0);
 assert.match(find('admin-message').textContent,/两位小数/);
 answers.push('4.20','PAYMENT_ERROR','内部核实依据','合成测试');
 await approve.onclick();
 const issued=requests.filter(r=>r.url.endsWith('/A-MOCK/review'));
 assert.equal(issued.length,1);
 assert.deepEqual(JSON.parse(issued[0].opt.body),{
   decision:'APPROVE_REFUND',approved_refund_fen:420,refund_basis:'PAYMENT_ERROR',reason:'内部核实依据',
   split_state:'NONE',remaining_fen:1000,resolution_note:'合成测试',
 });
 seedAppeal=false;
 find('admin-refund-no').value='ordinary-fixture';
 expired=true;await find('admin-query').onsubmit(evt);
 assert(find('admin-workspace').hidden);
 assert.equal(find('admin-refund-no').value,'');
 assert.equal(find('capacity-seats').textContent,'');
 assert.equal(find('capacity-people').value,'');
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
 const desk=fs.readFileSync(path.join(__dirname,'../app/hope/static/admin.html'),'utf8');
 assert.deepEqual([...desk.matchAll(/data-tab="(\w+)"/g)].map(m=>m[1]),['stalls','orders','tasks']);
 assert(desk.includes('desk.js') && !desk.includes('admin-ledger'));
 const html=fs.readFileSync(path.join(__dirname,'fixtures/previous-admin.html'),'utf8');
 assert(!html.includes('id="promo-create"') && html.includes('id="codes-create"'));
 console.log('Admin UI mocked DOM: sign-in, session expiry, logout and history restoration PASS');
})().catch(e=>{console.error(e);process.exitCode=1});

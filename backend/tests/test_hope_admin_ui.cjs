const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const vm=require('node:vm');
const el=new Map(), requests=[], listeners={};
let expired=false,reloads=0;
function node(){return {value:'',valueAsNumber:NaN,hidden:false,children:[],style:{},get childElementCount(){return this.children.length},addEventListener(){},append(...a){this.children.push(...a)},replaceChildren(...a){this.children=a},remove(){},click(){},reset(){},select(){},focus(){},querySelector(){return this.button??=node()}};}
function find(id){if(!el.has(id))el.set(id,node());return el.get(id);}
const document={getElementById:find,createElement:node,body:node(),dispatchEvent(){}};
async function fetch(url,opt={}) {
 requests.push({url,opt});
 const fake={ok:true,json:async()=>({}),blob:async()=>({})};
 if(expired || url.endsWith('/session'))return {ok:false,status:401,json:async()=>({})};
 if(url.endsWith('/login'))fake.json=async()=>({csrf_token:'synthetic_csrf'});
 if(url.endsWith('/financial-review-queue'))fake.json=async()=>({appeals:[],refunds:[]});
 if(url.includes('/reconciliation?'))fake.json=async()=>({day:'2026-12-20',next_offset:null});
 if(url.endsWith('/metrics'))fake.json=async()=>({funnel:{promo_codes:{},qualified_conversion_rate:null}});
 return fake;
}
vm.runInNewContext(fs.readFileSync(path.join(__dirname,'../app/hope/static/admin.js'),'utf8'),{document,window:{addEventListener(name,cb){listeners[name]=cb;}},location:{reload(){reloads++;}},CustomEvent:class{},fetch,confirm:()=>true,setTimeout:()=>{},URL:{createObjectURL:()=>'blob:mock',revokeObjectURL:()=>{}}});
const evt={preventDefault(){}};
(async()=>{
 find('admin-password').value='fixture only'; await find('admin-login').onsubmit(evt);
 assert(!find('admin-workspace').hidden);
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

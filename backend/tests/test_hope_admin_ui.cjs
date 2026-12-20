const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const vm=require('node:vm');
const el=new Map(), requests=[], downloads=[];
function node(){return {value:'',valueAsNumber:NaN,hidden:false,children:[],style:{},get childElementCount(){return this.children.length},addEventListener(){},append(...a){this.children.push(...a)},replaceChildren(...a){this.children=a},remove(){},click(){downloads.push(this.download)},reset(){},select(){},focus(){},querySelector(){return this.button??=node()}};}
function find(id){if(!el.has(id))el.set(id,node());return el.get(id);}
const document={getElementById:find,createElement:node,body:node(),dispatchEvent(){}};
async function fetch(url,opt={}) {
 requests.push({url,opt});
 const fake={ok:true,json:async()=>({}),blob:async()=>({})};
 if(url.endsWith('/session'))return {ok:false,status:401,json:async()=>({})};
 if(url.endsWith('/login'))fake.json=async()=>({csrf_token:'synthetic_csrf'});
 if(url.endsWith('/financial-review-queue'))fake.json=async()=>({appeals:[],refunds:[]});
 if(url.includes('/reconciliation?'))fake.json=async()=>({day:'2026-12-20',next_offset:null});
 if(url.endsWith('/metrics'))fake.json=async()=>({funnel:{promo_codes:{},qualified_conversion_rate:null}});
 if(url.endsWith('/promo-batches'))fake.json=async()=>({items:[{label:'HX01',code:'HX01_A',private_activation_url:'https://example.invalid/h5/vendor/activate/mock-token'}]});
 return fake;
}
vm.runInNewContext(fs.readFileSync(path.join(__dirname,'../app/hope/static/admin.js'),'utf8'),{document,window:{},CustomEvent:class{},fetch,confirm:()=>true,setTimeout:()=>{},URL:{createObjectURL:()=>'blob:mock',revokeObjectURL:()=>{}}});
const evt={preventDefault(){}};
(async()=>{
 find('admin-password').value='fixture only'; await find('admin-login').onsubmit(evt);
 find('promo-batch').value='试点';find('promo-prefix').value='HX';find('promo-count').value='1';await find('promo-create').onsubmit(evt);
 assert(requests.some(x=>x.url.endsWith('/promo-batches')&&JSON.parse(x.opt.body).count===1&&x.opt.headers['X-CSRF-Token']==='synthetic_csrf'&&!x.opt.headers.Authorization));
 assert.equal(find('promo-private-links').children[0].children[1].value,'https://example.invalid/h5/vendor/activate/mock-token');
 assert(find('promo-download-batch').value==='试点');await find('promo-download').onsubmit(evt);
 assert(requests.some(x=>x.url.endsWith('/zip')&&x.opt.credentials==='same-origin'&&!x.opt.headers.Authorization));
 assert.equal(downloads.length,1);
 find('promo-disable-code').value='HX01_A';find('promo-disable-reason').value='撤下海报';await find('promo-disable').onsubmit(evt);
 assert(requests.some(x=>x.url.endsWith('/promo/HX01_A/disable')&&JSON.parse(x.opt.body).reason==='撤下海报'));
 find('attest-code').value='HX01_A';find('attest-ref').value='TEST-A';await find('vendor-attest').onsubmit(evt);
 assert(requests.some(x=>x.url.endsWith('/promo-codes/HX01_A/attest')&&JSON.parse(x.opt.body).evidence_ref==='TEST-A'));
 await find('admin-logout').onclick();
 assert(requests.some(x=>x.url.endsWith('/logout')&&x.opt.method==='POST'&&x.opt.headers['X-CSRF-Token']==='synthetic_csrf'));
 assert(find('admin-workspace').hidden);
 assert.equal(find('promo-private-links').childElementCount,0);
 console.log('Admin UI mocked DOM: sign-in, batch create, authenticated ZIP, disable, attest and logout PASS');
})().catch(e=>{console.error(e);process.exitCode=1});

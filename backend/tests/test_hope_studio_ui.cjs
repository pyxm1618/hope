'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const tick = () => new Promise(resolve => setImmediate(resolve));

// Run the application and its real autosave queue. The view adapters expose the
// current screen's handlers without requiring a browser or a live account.
async function fixture({guided=true,sessionStorage}={}) {
  const nodes=new Map(),requests=[],pending=new Map(),dialogs=[],seats=new Map();
  let editor,pagehide;
  function node(){
    const events=new Map();
    return {
      value:'',textContent:'',children:[],dataset:{},isConnected:true,
      addEventListener(type,fn){events.set(type,[...(events.get(type)||[]),fn]);},
      input(value){this.value=value;for(const fn of events.get('input')||[])fn({target:this});},
      append(...children){this.children.push(...children);},
      replaceChildren(...children){this.children=children;},
      remove(){this.isConnected=false;},focus(){},setAttribute(){},removeAttribute(){},
      querySelectorAll(){return [];},querySelector(){return null;},
    };
  }
  function get(id){
    if(!nodes.has(id))nodes.set(id,node());
    return nodes.get(id);
  }
  const document={
    body:node(),getElementById:get,createElement:node,addEventListener(){},querySelectorAll(){return [];},
    querySelector(selector){return editor?.root.querySelector(selector)||null;},
  };
  const items=[11,22].map(id=>({my_seat_id:id,experience_id:id,my_wish_status:'EDITING',is_buyer:true,unlock_date:'2027-12-24'}));
  const reply=(data,status=200)=>({ok:status===200,status,headers:{get(){return null;}},json:async()=>data});
  async function fetch(url,options){
    const body=options.body&&JSON.parse(options.body);
    requests.push({url,method:options.method,body,...(options.method==='PUT'?{keepalive:options.keepalive}:{})});
    if(url.endsWith('/session'))return reply({entry:sessionStorage?'SHARE':'ORGANIC',appid:'app',user_id:5});
    if(url.endsWith('/checkout/quote'))return reply({tiers:[{seat_count:2,amount_fen:1000}],unlock_date_default:'2027-12-24'});
    if(url.split('?')[0].endsWith('/wishes/mine'))return reply({items,pending_orders:[]});
    const match=url.match(/seats\/(\d+)\/draft$/);
    if(match&&options.method==='GET')return reply({
      status:'EDITING',draft_version:Number(match[1]),current_wish:guided?'wish-'+match[1]:'',
      guide_received:guided,guide_step:guided?2:0,unsent_revision:3,unlock_date:'2027-12-24',
    });
    assert.notEqual(options.method,'GET','Unexpected read '+url);
    if(pending.has(url)&&options.keepalive&&(body.previous||body.previous_text)){
      return reply({detail:'page hidden'},409);
    }
    assert(!pending.has(url),'Duplicate mutation '+url);
    return new Promise(resolve=>pending.set(url,(data,status)=>{
      pending.delete(url);resolve(reply(data,status));
    }));
  }
  function stage(name){
    return (props,handlers)=>{
      const id=name==='ready'?'j-wish':'j-idea',input=node(),root=node();
      input.value=name==='ready'?props.wish:props.input;
      root.querySelector=selector=>selector.includes('#'+id)?input:null;
      nodes.set(id,input);
      nodes.set('j-studio-screen',root);
      editor={name,root,input,handlers};
      return root;
    };
  }
  const window={
    addEventListener(name,fn){if(name==='pagehide')pagehide=fn;},
    HopeMobile:{enter(){},closeSheet(){},closeDialog(){},wait(){},failure(e){throw e;},
      async form(title,fields,submit,note){dialogs.push({title,note});return [];}},
    HopeFolio:{nextYear:()=>true,letterProgress:()=>null},
    HopeAlbum:{archive:()=>node(),archiveCard(item,actions){seats.set(item.my_seat_id,actions.write);return node();}},
    HopeJCheckout:{dismiss(){},reset(){},quote(){},payment(){}},
    HopeFolioStudio:{opening:stage('opening'),ready:stage('ready'),paused:stage('paused')},
  };
  const context=vm.createContext({window,document,fetch,URL,URLSearchParams,history:{state:null},sessionStorage,
    location:{href:'https://fixture.invalid/h5/app'},crypto:{getRandomValues:b=>b.fill(1)},setTimeout(){},clearTimeout(){}});
  for(const script of ['text-limit.js','j/controls.js','legal.js','j-mine.js','j/autosave.js','app.js']){
    vm.runInContext(fs.readFileSync(path.join(__dirname,'../app/hope/static',script),'utf8'),context,{filename:script});
  }
  await tick();
  return {
    get,requests,dialogs,open:id=>seats.get(id)(),screen:()=>editor,
    flush:()=>window.HopeAutosave.flush(),hide:()=>pagehide(),
    finish:(url,data,status)=>{assert(pending.has(url),'No pending request for '+url);pending.get(url)(data,status);},
  };
}

test('seal waits for the last queued draft and uses its acknowledged version only',async()=>{
  const app=await fixture();
  await app.open(11);
  const {root,input,handlers}=app.screen();
  input.input('first edit');
  app.flush();
  input.input('last edit');
  const seal=handlers.seal(root);
  await handlers.seal(root);
  const saved=()=>app.requests.filter(r=>r.method==='PUT').map(r=>r.body);
  assert.deepEqual(saved(),[{wish_text:'first edit',expected_draft_version:11,mode:'HANDWRITTEN'}]);
  app.finish('/api/hope/seats/11/draft',{draft_version:12});
  await tick();
  assert.deepEqual(saved()[1],{wish_text:'last edit',expected_draft_version:12,mode:'HANDWRITTEN'});
  assert.equal(app.dialogs.length,0);
  app.finish('/api/hope/seats/11/draft',{draft_version:13});
  await tick();
  assert.match(app.dialogs.at(-1).note,/last edit.*\n.*\n.*2027-12-24/);
  assert.deepEqual(app.requests.filter(r=>r.url.endsWith('/seal')),[{
    url:'/api/hope/seats/11/seal',method:'POST',body:{confirmed_explicitly:true,expected_draft_version:13},
  }]);
  await app.open(22);
  const current=app.screen();
  current.input.input('seat B');
  app.finish('/api/hope/seats/11/seal',{ticket_no:'A',sealed_wish_id:11});
  await seal;
  assert.equal(app.screen(),current);
  assert.equal(current.input.value,'seat B');
  app.flush();
  assert.equal(app.requests.at(-1).url,'/api/hope/seats/22/draft');
  assert.equal(app.requests.at(-1).body.expected_draft_version,22);
  app.finish('/api/hope/seats/22/draft',{draft_version:23});
  await tick();
});

for(const guided of [true,false]){
  test('pagehide dispatches the last queued '+(guided?'wish':'unsent input')+' before teardown',async()=>{
    const app=await fixture({guided});
    await app.open(11);
    const {input}=app.screen();
    input.input('first');
    app.flush();
    input.input('second');
    input.input(guided?'wish-11':'last');
    app.hide();
    const writes=app.requests.filter(r=>r.method==='PUT');
    assert.equal(writes.length,2);
    assert.equal(writes[1].url,writes[0].url);
    assert.equal(writes[1].keepalive,true);
    assert.deepEqual(writes[1].body,guided?
      {wish_text:'wish-11',expected_draft_version:11,mode:'HANDWRITTEN',previous_text:'first'}:
      {stage:'opening',text:'last',revision:3,expected_draft_version:11,expected_step:0,
        previous:{stage:'opening',text:'first'}});
    app.finish(writes[0].url,{draft_version:12,revision:4});
    await tick();
    assert.equal(app.requests.at(-1),writes[1]);
  });
}

test('a late autosave cannot seal a seat after navigation',async()=>{
  const app=await fixture();
  await app.open(11);
  const {root,input,handlers}=app.screen();
  input.input('edit A');
  const seal=handlers.seal(root);
  await app.open(22);
  app.finish('/api/hope/seats/11/draft',{draft_version:12});
  await seal;
  assert.equal(app.dialogs.length,0);
  assert.equal(app.requests.some(r=>r.url.endsWith('/seal')),false);
  assert.equal(app.screen().input.value,'wish-22');
});

test('AI saves the visible input, isolates a stale failure and preserves newer writing',async()=>{
  const app=await fixture({guided:false});
  async function ask(id){
    await app.open(id);
    const {root,input,handlers}=app.screen();
    input.input('thought '+id);
    const request=handlers.ask(root);
    assert.deepEqual(app.requests.at(-1).body,{stage:'opening',text:'thought '+id,revision:3,expected_draft_version:id,expected_step:0});
    app.finish('/api/hope/seats/'+id+'/unsent',{revision:4});
    await tick();
    assert.equal(app.requests.at(-1).url,'/api/hope/seats/'+id+'/ai/turn');
    assert.equal(app.requests.at(-1).body.processing_consent,true);
    return {request};
  }
  const first=await ask(11),second=await ask(22);
  const current=app.screen();
  current.input.input('newer words');
  app.finish('/api/hope/seats/11/ai/turn',{detail:'private message A'},409);
  await first.request;
  assert.equal(app.screen(),current);
  assert.equal(app.get('toast').textContent,'');
  app.finish('/api/hope/seats/22/ai/turn',{type:'draft',draft_version:23,guide_step:1,candidate_wish:'candidate B'});
  await second.request;
  assert.equal(app.screen().name,'ready');
  assert.equal(app.screen().input.value,'newer words');
  app.flush();
  assert.deepEqual(app.requests.at(-1).body,{wish_text:'newer words',expected_draft_version:23,mode:'HANDWRITTEN'});
  app.finish('/api/hope/seats/22/draft',{draft_version:24});
  await tick();
});

for(const blocked of [false,true]){
  test('pending checkout survives a storage upgrade with writes '+(blocked?'blocked':'enabled'),async()=>{
    const old='hope_v1_checkout_app:5',key='hope_checkout_app:5';
    const value=JSON.stringify({intent:'ci_'+'a'.repeat(24)});
    const storage=new Map([[old,value],[old+'0','different account']]);
    const app=await fixture({sessionStorage:{
      getItem:k=>storage.get(k)??null,
      setItem(k,v){if(blocked)throw Error('quota');storage.set(k,v);},
      removeItem:k=>storage.delete(k),
    }});
    assert.equal(storage.get(blocked?old:key),value);
    assert.equal(storage.has(blocked?key:old),false);
    assert.equal(storage.get(old+'0'),'different account');
    assert.equal(app.get('pay-result').children[1].textContent,'核对上次订单');
    assert.equal(app.requests.some(r=>r.method==='POST'),false);
  });
}

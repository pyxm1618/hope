'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

test('wish studio isolates late operations across navigation by seat', async () => {
  const nodes = new Map(), requests = [], pending = new Map(), dialogs = [];
  let allowDiscard=false;
  const node = () => ({value:'', textContent:'', hidden:false, children:[],dataset:{},validity:{valid:true},addEventListener(){},setCustomValidity(message){this.validity.valid=!message;},
    querySelectorAll(){return [];},removeAttribute(){},classList:{add(){},remove(){}}, append(...items){this.children.push(...items)},
    replaceChildren(...items){this.children = items}});
  const get = id => { if (!nodes.has(id)) nodes.set(id,node()); return nodes.get(id); };
  const nav = {...node(), getAttribute: () => 'home'};
  const document = {body:{removeAttribute(){}},querySelector(){return null;},getElementById:get, createElement:node, addEventListener(){}, querySelectorAll:s => s === '[data-nav]' ? [nav] : []};
  const reply = (data, status=200) => ({ok:status===200,status,json:async()=>data});
  const items = [11,22].map(id => ({my_seat_id:id,experience_id:id,my_wish_status:'EDITING',unlock_date:'2027-12-24'}));
  const draft = (id) => ({status:'EDITING',draft_version:id,current_wish:'wish-'+id,unlock_date:'2027-12-24',shared_targets:[]});
  async function fetch(url, options) {
    requests.push({url,method:options.method,body:options.body && JSON.parse(options.body)});
    if(url.endsWith('/session')) return reply({entry:'ORGANIC'});
    if(url.split('?')[0].endsWith('/wishes/mine')) return reply({items});
    if(url.endsWith('/shared-live')) return reply({items:[]});
    const matched = url.match(/seats\/(\d+)\/draft$/);
    if (matched && options.method === 'GET') return reply(draft(+matched[1]));
    assert(!pending.has(url), 'Unexpected duplicate mutation: '+url);
    return new Promise(resolve => pending.set(url, (data,status) => {pending.delete(url); resolve(reply(data,status));}));
  }
  const tick = () => new Promise(resolve=>setImmediate(resolve));
  const context={
    window:{addEventListener(){},HopeMobile:{enter(){},closeDialog(){},wait(){},failure(e){throw e;},form:async(title,fields,submit,note)=>{dialogs.push(note);return title==="离开编辑？"&&!allowDiscard?null:[];}}},document,fetch,URL,URLSearchParams,history:{state:null},location:{href:"https://fixture.invalid/h5/app"},
    crypto:{getRandomValues:b=>b.fill(1)},setTimeout(){},clearTimeout(){},
    confirm: msg=>{dialogs.push(msg); return true;}
  };
  vm.runInNewContext(fs.readFileSync(path.join(__dirname,'../app/hope/static/text-limit.js'),'utf8'),context);
  vm.runInNewContext(fs.readFileSync(path.join(__dirname,'../app/hope/static/app.js'),'utf8'),context);
  await tick();
  const open = id => get('my-wishes-list').children[id===11?0:1].children[0].children[0].onclick();
  await open(11);
  get('draft-text').value='edit A';
  const saveA=get('btn-save-draft').onclick();
  get('ai-input').value='AI input A';
  const sealA=get('btn-confirm-seal').onclick();
  await tick();
  assert.equal(requests.at(-1).body.expected_draft_version,11);
  assert.equal(requests.at(-1).body.final_wish_override,'edit A');
  assert.match(dialogs.at(-1),/2027-12-24/);
  const aiA=get('btn-ai-send').onclick();
  await nav.onclick(); await tick();
  assert.equal(get('view-studio').hidden,false);
  assert.equal(get('draft-text').value,'edit A');
  assert.match(dialogs.at(-1),/不会上传/);
  allowDiscard=true;
  await nav.onclick(); await tick(); await open(22);
  get('draft-text').value='edit B';
  get('ai-input').value='AI input B';
  const priorToast=get('toast').textContent;
  pending.get('/api/hope/seats/11/draft')({draft_version:12});
  pending.get('/api/hope/seats/11/ai/turn')({detail:'old private operation error'},409);
  pending.get('/api/hope/seats/11/seal')({ticket_no:'A',sealed_wish_id:11});
  await Promise.all([saveA,aiA,sealA]);
  assert.equal(get('draft-text').value,'edit B');
  assert.equal(get('ai-input').value,'AI input B');
  assert.equal(get('studio-sealed-panel').hidden,true);
  assert.equal(get('toast').textContent,priorToast);
  assert.deepEqual(requests.filter(r=>r.url.endsWith('/seal')).map(r=>r.url),['/api/hope/seats/11/seal']);
  const saveB=get('btn-save-draft').onclick();
  assert.equal(requests.at(-1).url,'/api/hope/seats/22/draft');
  assert.equal(requests.at(-1).body.expected_draft_version,22);
  pending.get('/api/hope/seats/22/draft')({draft_version:23});
  await saveB;

  const aiB=get('btn-ai-send').onclick();
  get('draft-text').value='new local edits while AI runs';
  pending.get('/api/hope/seats/22/ai/turn')({type:'draft',draft_version:24,candidate_wish:'candidate B'});
  await aiB;
  assert.equal(get('draft-text').value,'new local edits while AI runs');
});

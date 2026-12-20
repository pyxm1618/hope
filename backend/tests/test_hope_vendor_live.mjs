import test from 'node:test';
import assert from 'node:assert/strict';
import controller from '../app/hope/static/vendor-live.js';

test('vendor statuses pause while hidden, refresh immediately, reject late replies, and retain last data on error', async () => {
  const prompts=[], data=[], errors=[], timers=new Map();
  let id=0;
  const poll=controller.create({
    read: signal=>new Promise((resolve,reject)=>prompts.push({signal,resolve,reject})),
    result: row=>data.push(row),
    error: err=>errors.push(err.message),
    setTimer: (fn,ms)=>{timers.set(++id,{fn,ms});return id;},
    cancelTimer: i=>timers.delete(i),
  });
  const settle=()=>new Promise(resolve=>setImmediate(resolve));
  poll.start(false);
  assert.equal(prompts.length,0);
  poll.setVisible(true);
  assert.equal(prompts.length,1);
  poll.setVisible(false);
  assert.equal(prompts[0].signal.aborted,true);
  poll.setVisible(true);
  prompts[0].resolve('stale account');
  prompts[1].resolve('own status');
  await settle();
  assert.deepEqual(data,['own status']);
  const timer=[...timers.values()][0];
  assert.equal(timer.ms,10000);
  timers.clear();
  timer.fn();
  prompts[2].reject(new Error('temporary error'));
  await settle();
  assert.deepEqual(data,['own status']);
  assert.deepEqual(errors,['temporary error']);
  assert.equal([...timers.values()][0].ms,20000);
  poll.stop();
  assert.equal(timers.size,0);
  poll.setVisible(true);
  assert.equal(prompts.length,3);
});

test('switching views or owners ignores late response from old generation', async () => {
  const promises=[], data=[];
  const poll=controller.create({
    read: signal=>new Promise(resolve=>promises.push({signal,resolve})),
    result: item=>data.push(item),error: ()=>assert.fail('unexpected error'),
    setTimer:()=>1,cancelTimer:()=>{},
  });
  poll.start(true);
  poll.start(true);
  promises[0].resolve('old');
  promises[1].resolve('new');
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(promises[0].signal.aborted,true);
  assert.deepEqual(data,['new']);
  poll.stop();
});

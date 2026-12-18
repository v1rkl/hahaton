const test = require('node:test');
const assert = require('node:assert/strict');
const { merge, serial, voiceDraft, readyToRun } = require('../ui/board.js');

test('ordered event history is stable on duplicate or older snapshots', () => {
  const tabs = { github: {rev:'a'}, web3: {rev:'b'} };
  const initial = merge(null, {seq:2, events:[{seq:2}, {seq:1}, {seq:1}], tabs});
  const fresh = merge(initial,{seq:3, events:[{seq:2}, {seq:3}], tabs});
  assert.deepEqual(fresh.events.map(e=>e.seq), [1,2,3]);
  assert.equal(merge(fresh, initial), fresh);
});
test('both tabs persist, updates without a new event still reach the window', () => {
  const tabs = {github:{rev:'ab'},web3:{rev:'cd'}};
  const state = merge(null,{seq:0,tabs,events:[]});
  const next = merge(state,{seq:0,events:[],tabs:{...tabs,web3:{rev:'ef'}}});
  assert.equal(next.tabs.github.rev,'ab');
  assert.equal(next.tabs.web3.rev,'ef');
});
test('poll is not reentered and recovers after failure', async () => {
  let n=0;
  const poll = serial(async()=>{if(++n===1)throw Error('offline');return n});
  const first = poll();
  assert.equal(await poll(), undefined);
  await assert.rejects(first);
  assert.equal(await poll(),2);
});
test('voice never overwrites newer edits or leaks between tabs',()=>{
  const v={version:3,text:'sample',tab:'github'};
  assert.equal(voiceDraft(v,{tab:'github',version:2,edits:1},'github',1),'sample');
  for(const [tab,edits] of [['web3',1],['github',2]]) {
    assert.equal(voiceDraft(v,{tab:'github',version:2,edits:1},tab,edits),null);
  }
  assert.equal(voiceDraft(v,null,'github',1),null);
});
test('revoking the permission or changing the URL disables Run',()=>{
  const loaded={url:'https://github.com/example/demo',rev:'123'};
  assert.ok(readyToRun(loaded,loaded.url,true));
  assert.ok(!readyToRun(loaded,loaded.url,false));
  assert.ok(!readyToRun(loaded,loaded.url+'2',true));
});

test('only the matching operation can mark an agent as running',()=>{
  const { eventState } = require('../ui/board.js');
  const first = {run_id:'r',operation:10,status:'running'};
  const second = {...first,operation:11};
  assert.deepEqual(eventState(first,10,true),{current:true,status:'running'});
  assert.deepEqual(eventState(first,null,true),{current:false,status:'started'});
  assert.deepEqual(eventState(first,11,true),{current:false,status:'started'});
  assert.deepEqual(eventState(first,11,false),{current:false,status:'started'});
  assert.deepEqual(eventState(second,11,true),{current:true,status:'running'});
  assert.deepEqual(eventState({...second,status:'done'},null,true),{current:false,status:'done'});
});

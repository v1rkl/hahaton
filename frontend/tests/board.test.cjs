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

test('the first review and the results board share one state across polls',()=>{
  const { boardView } = require('../ui/board.js');
  const t = {file_count:0, run_id:'r', facts:[], summary:{}};
  const view=(active=null)=>boardView(t,'github',true,active,[]);
  assert.equal(view().setup,true);
  assert.equal(view().coverage,'');
  assert.equal(view({tab:'github',action:'load'}).phase,'load');
  t.rev='a';
  assert.equal(view().setup,false);
  assert.equal(view().phase,'empty');
  assert.equal(view().coverage,'0 files');
  t.file_count=5;
  assert.equal(view().phase,'loaded');
  t.summary.read=0;
  t.partial=true;
  assert.equal(view().phase,'unread');
  assert.match(view().coverage,/0\/5 files read · Partial coverage/);
  t.summary.read=2;
  assert.equal(view().phase,'checked');
  t.code='unavailable';
  assert.equal(view({tab:'web3',action:'run'}).phase,'error');
  t.facts=[{id:'one'}];
  assert.ok(view().warning);
  assert.equal(view().setup,false);
  t.facts=[]; t.code='cancelled';
  assert.equal(view().phase,'cancelled');
});
test('reviewers and matching activity retain the board without inventing scope',()=>{
  const { boardView } = require('../ui/board.js');
  const t={run_id:'r',facts:[],summary:{},file_count:0};
  assert.equal(boardView(t,'github',false,null,[]).setup,false);
  const old=[{tab:'web3',run_id:'x'},{tab:'github',run_id:'r'}];
  assert.equal(boardView(t,'web3',true,null,old).setup,true);
  const events=[...old,{tab:'web3',run_id:'r'}];
  assert.equal(boardView(t,'web3',true,null,events).setup,false);
  t.summary.linkable=true;t.rev='tx';
  const w=boardView(t,'web3',true,null,[]);
  assert.equal(w.phase,'fuji');
  assert.equal(w.coverage,'');
});

test('review reports identify known findings and keep unmatched IDs',()=>{
  const { comparisonIds } = require('../ui/board.js');
  const facts=[{id:'one',rule:'LOG-DATA'},{id:'two',rule:'LOG-DATA'}];
  assert.equal(comparisonIds([{id:'two'},'another'],facts),'LOG-DATA (two), another');
  assert.equal(comparisonIds([],facts),'none');
  assert.equal(comparisonIds(null,facts),'—');
});

test('a positive read count takes precedence over a missing or inconsistent total',()=>{
  const { boardView } = require('../ui/board.js');
  const t={rev:'a',facts:[],summary:{read:3}};
  for (const file_count of [undefined,0,2]) {
    const view=boardView({...t,file_count},'github',true,null,[]);
    assert.equal(view.phase,'checked');
    assert.equal(view.coverage,'3 files read');
  }
});

test('a later review request can keep Fuji evidence outstanding after a passing test',()=>{
  const { needsFuji } = require('../ui/board.js');
  const pending=(status,passed)=>needsFuji({review:{status},check:{passed}});
  assert.ok(pending('fuji',false));
  for (const status of ['retest','changes']) {
    assert.ok(pending(status,true));
    assert.ok(!pending(status,false));
  }
  assert.ok(!pending('pending',true));
  assert.ok(!pending('accepted',true));
});

test('local scope is separate from the remote URL and has no implicit remote total',()=>{
  const { boardView } = require('../ui/board.js');
  const t={mode:'local_project',rev:'local',url:'example',file_count:0,facts:[],summary:{read:0}};
  assert.equal(readyToRun(t,'example',true),false);
  assert.equal(boardView(t,'github',true,null,[]).coverage,'0 files read');
  assert.equal(boardView(t,'github',true,null,[]).phase,'unread');
});

test('scores compare each decision to its target including zeroes',()=>{
  const { decisionScore, linkReport } = require('../ui/board.js');
  const before=[1,0,0,0,0,0,0], expected=[1,1,0,0,0,1,0];
  assert.equal(decisionScore(before, expected),'5/7');
  assert.equal(decisionScore(expected, expected),'7/7');
  assert.equal(decisionScore([1],[0]),'0/1');
  for(const actual of [null, [], [0,1], ['f1'], [true], [2], '1']) {
    assert.equal(decisionScore(actual,[1]),null);
  }
  assert.equal(decisionScore([],[]),null);
  assert.equal(decisionScore(['f1'],['f1']),null);
  const report=linkReport({actual:before,expected,indices:[10,19,20]});
  assert.match(report,/#10.*#19.*#20/);
  assert.doesNotMatch(report,/IDs/);
  assert.match(linkReport({actual:['x'],expected:['x'],indices:[88]}),/x/);
});

test('binary comparison respects a failed overall verdict and never invents missing scores',()=>{
  const { checkReport } = require('../ui/board.js');
  const check={before:[1,0],after:[1,1],expected:[1,1],passed:false};
  assert.match(checkReport(check,[]),/failed.*1\/2.*2\/2/);
  assert.doesNotMatch(checkReport({...check,after:null},[]),/passed|IDs|Remaining|2\/2/);
  assert.match(checkReport({passed:true,before:['a'],after:[],expected:[]},[{id:'a',rule:'X'}]),/X \(a\).*Remaining/);
});

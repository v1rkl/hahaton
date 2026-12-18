'use strict';

// Accumulate history across polls. Commands can change tab state without an event.
function merge(previous, next) {
  if (previous && previous.seq > next.seq) return previous;
  const bySeq = new Map((previous?.events || []).map(event => [event.seq,event]));
  for (const event of next.events || []) {
    if (event.seq > (previous?.seq || 0) && !bySeq.has(event.seq)) bySeq.set(event.seq,event);
  }
  return {...next,events:[...bySeq.values()].sort((a,b)=>a.seq-b.seq).slice(-500)};
}
function serial(fn) {
  let busy = false;
  return async (...args) => {
    if (busy) return;
    busy = true;
    try { return await fn(...args); } finally { busy = false; }
  };
}
function voiceDraft(voice, request, tab, edits) {
  if (!request || !voice || voice.version <= request.version ||
      voice.tab !== tab || request.tab !== tab || request.edits !== edits) return null;
  return voice.text || null;
}
function readyToRun(t,url,permission) {
  return Boolean(permission && t.rev && t.url && url.trim() === t.url);
}

function eventState(event, activeOperation, last) {
  const current = activeOperation != null && activeOperation === event.operation && last;
  return {current, status:event.status==='running' && !current ? 'started' : event.status};
}

function startBoard(api) {
  const $ = id=>document.getElementById(id);
  const text = (id,val) => {
    const str = String(val ?? '');
    if ($(id).textContent !== str) $(id).textContent = str;
  };
  const show = (id,visible)=> { $(id).hidden = !visible; };
  const enable = (id,yes)=> { $(id).disabled = !yes; };
  const elem = (tag,str,cls) => {
    const node = document.createElement(tag);
    if (str != null) node.textContent = str;
    if (cls) node.className = cls;
    return node;
  };
  const format = value => typeof value === 'string' ? value : JSON.stringify(value,null,2);
  const ids = list => Array.isArray(list) ? list.map(e=>e?.id ?? String(e)).join(', ') || 'none' : format(list ?? '—');
  const changed = (id,data) => {
    const key = JSON.stringify(data);
    if (cache[id] === key) return false;
    cache[id] = key;
    return true;
  };

  let state, tab = 'github', edits = 0, pendingVoice, cache = {}, errorTimer;
  let sending = false, awaiting = false, lastConsent = '', dirty = false;
  const drafts = {github:'', web3:''};
  const titles = {
    invalid:'Check the input and try again.', declined:'Permission or consent required.',
    unavailable:'Unavailable. Check your connection or integration settings.',
    forbidden:'This action needs current review permission.',
    stale:'The evidence changed. Review the current version and try again.',
    busy:'Finish or stop the active operation first.', unsupported:'This action is unavailable here.',
    error:'The request failed. Check your input and try again.',
  };
  const current = ()=> state.tabs[tab];
  const owner = ()=>state.role === 'owner';
  const git = ()=>tab === 'github';
  const source = ()=>({url:$('url').value.trim(),authorized:$('permission').checked});
  const validProject = ()=> readyToRun(current(),$('url').value,$('permission').checked);
  const resetConsent = ()=> { $('consent').checked=false; lastConsent=''; };
  function notify(message) {
    clearTimeout(errorTimer);
    text('notice',message);
    show('notice',Boolean(message));
    if (message) errorTimer = setTimeout(()=>show('notice',false),8500);
  }

  async function send(action, args = {}) {
    if (!state) return;
    const quiet = ['draft','switch','cancel'].includes(action);
    if (!quiet && sending) return;
    if (!quiet) {sending=true; notify(''); controls();}
    const payload = {tab, generation:current().generation, ...args};
    try {
      const result = await api.dispatch(action,payload);
      if (!result.ok && !['draft','switch'].includes(action)) {
        if (action === 'dictate') pendingVoice = null;
        notify(titles[result.code] || result.code);
      }
      if (result.ok && action === 'draft' && payload.text === drafts[payload.tab]) dirty=false;
      return result;
    } catch {
      notify('The Python bridge could not receive the action. Check the app and try again.');
    } finally {
      if (!quiet) sending=false;
      await poll();
    }
  }

  function controls() {
    if (!state) return;
    const t=current(), web=state.tabs.web3;
    const busy = Boolean(sending || state.active);
    const available = !busy && owner();
    const isSol = $('mode').value === 'solidity';
    const hasFile = Boolean(t.filename);
    const hasTx = /^0x[\da-f]{64}$/i.test($('tx').value.trim());
    const canCheck = git() ? validProject() : (isSol ? hasFile : hasTx);
    show('git-fields',git()); show('chain-fields',!git());
    show('choose',isSol); show('filename',isSol); show('tx',!isSol);
    text('filename',t.filename || 'One file up to 256 KiB');
    enable('load',available && source().authorized && source().url);
    enable('choose',available); enable('recorded',available);
    enable('mode',available); enable('run',available && canCheck && !dirty);
    enable('stop',Boolean(state.active) && !['share','invite'].includes(state.active.action)); enable('mic',available && !dirty);
    enable('share',available && !dirty && !state.review.connected);
    enable('invite',available && !dirty && !state.review.connected);
    enable('url',available); enable('permission',available); enable('tx',available);
    enable('task',owner() && (!busy || state.active?.action === 'dictate'));
    const fact = (t.facts || []).find(f=>f.id===t.selected);
    const fixable = fact && fact.fixable !== false;
    const sameProject = !git() || validProject();
    const eligible = available && sameProject && !dirty && fixable;
    enable('preview',eligible); enable('local',eligible);
    enable('analyze',eligible && t.preview && $('consent').checked);
    enable('propose',eligible && t.preview && $('consent').checked && t.analysis);
    enable('recheck',eligible && t.proposal);
    enable('export',eligible && t.review?.can_export);
    const target = git() && t.summary?.fields && web.summary?.linkable;
    show('link',target && fixable);
    enable('link',eligible && target && t.proposal);
    $('link').title = t.proposal ? 'Compare revisions and recheck' : 'Propose a fix first';
    enable('accept',!busy && t.review?.can_accept && (!owner() || sameProject));
    for (const btn of $('findings').querySelectorAll('button')) btn.disabled=!available;
  }

  function renderScope(t) {
    const active = state.active;
    const mode = t.mode === 'recorded' ? 'Recorded Fuji' :
      t.mode === 'solidity' ? 'Solidity' : t.mode === 'fuji' ? 'Fuji' : '';
    let status = active ? `${active.tab==='github'?'GitHub':'Web3'} · ${active.action}…` : '';
    if (!status && t.code && !['idle','done','ready'].includes(t.code)) {
      status = `${t.code.replaceAll('_',' ')} · ${t.message || titles[t.code] || 'Check the request.'}`;
    } else if (!status) {
      status = t.message || (t.rev ? 'Ready' : 'Awaiting input');
    }
    text('status', (mode ? mode+'  /  ' : '') + status);
    $('status').classList.toggle('warn',Boolean(!active && t.code && !['idle','ready','done'].includes(t.code)));
    text('revision', t.rev ? (git()?'SHA  ':'Rev  ') + String(t.rev).slice(0,12) : '');
    $('revision').title = String(t.rev || '');
    const read = t.summary?.read;
    const count = t.file_count;
    text('coverage', [read != null ? `${read}${count?'/'+count:''} files read` :
      (count ? `${count} files` : ''),t.partial?'Partial coverage':''].filter(Boolean).join(' · '));
    const skipped = t.skipped || [];
    show('skips',skipped.length);text('skipped-count',`${skipped.length} skipped`);
    if(changed('skip',skipped)) $('skipped').replaceChildren(...skipped.map(s=>
      elem('p',typeof s === 'string'?s:`${s.file || s.path || 'File'} · ${s.reason || 'Not read'}`)));
    const fields = Object.entries(t.summary || {}).filter(([k,v])=>!['linkable','fields','read'].includes(k) && v!=null);
    show('chain-result',!git() && fields.length);
    if(changed('summary',fields)) $('chain-result').replaceChildren(...fields.map(([k,v])=>{
      const cell=elem('div');
      cell.append(elem('span',k.replaceAll('_',' ')),elem('b',Array.isArray(v)?ids(v):format(v)));
      return cell;
    }));
  }

  function renderEvents(t) {
    const events = state.events.filter(e=>e.tab===tab && e.run_id === t.run_id);
    const active = state.active?.tab === tab ? state.active.operation : null;
    if (!changed('history',[tab,events,active])) return;
    const list = $('events');
    const follow = list.scrollHeight-list.scrollTop-list.clientHeight<25;
    list.replaceChildren(...events.map(e=>{
      const item=elem('div',null,'event');
      const progress=e.total!=null && e.done!=null ? ` ${e.done}/${e.total}`:'';
      const {current:latest,status} = eventState(e,active,e===events.at(-1));
      item.append(elem('b',e.agent),elem('span',status+progress,latest?'event-status current':'event-status'),
        elem('span',[e.action,e.target].filter(Boolean).join(' · ')),
        elem('time',`${(e.elapsed_ms/1000).toFixed(2)}s`));
      return item;
    }));
    if(!events.length) list.append(elem('p',state.cloud?'Activity stays on the owner’s laptop.':'Actions will appear here as agents report them.','hint'));
    if(follow)list.scrollTop=list.scrollHeight;
  }

  function renderEvidence(t) {
    const facts=t.facts||[];
    const f=facts.find(item=>item.id===t.selected);
    text('count',facts.length);
    if(changed('facts',[facts,t.selected])) {
      const list=$('findings');
      list.replaceChildren(...facts.map(item=>{
        const row=elem('button');
        row.type='button';
        row.setAttribute('aria-pressed',String(item.id===t.selected));
        row.append(elem('b',item.rule||item.id),elem('span',`${item.file || 'File'}:${item.line ?? '—'}`));
        row.onclick=()=>{resetConsent();send('select',{id:item.id});};
        return row;
      }));
      if(!facts.length)list.append(elem('p',t.rev && t.summary?.read!=null?'No findings in this result.':'No findings yet.','hint'));
    }
    show('empty',!f);show('evidence',f);
    if(!f) {
      const fuji=!git() && t.summary?.linkable;
      text('empty-title',!owner()?'Waiting for a selection':fuji?'Fuji results ready':
        !git()?'Check Web3 activity':t.summary?.read!=null?'No findings reported':t.rev?'Repository loaded':'Review a repository');
      text('empty-message',!owner()?'The owner’s selected finding will appear here.':
        fuji?'Open GitHub to test a proposed fix against this transaction.':
        !git()?'Select a Solidity file, enter a Fuji transaction or use a recorded example.':
        !t.rev?'Enter the GitHub URL, confirm permission and choose Load.':
        (t.summary?.read!=null?'Review the coverage and skipped files above.':'Enter a task or dictate it, then choose Run.'));
      return;
    }
    text('rule',f.rule || f.id);
    text('path',`${f.file || 'File'}:${f.line ?? '—'}`);
    text('message',state.cloud?'Only file aliases, line numbers and review status are shared.':f.message);
    show('source-wrap',!state.cloud);
    text('source',f.source ?? f.snippet ?? f.source_line ?? 'The engine did not provide a source line.');
    text('recommend',f.recommendation || '');
    const fixable=f.fixable!==false;
    show('analysis-tools',fixable);
    const key=JSON.stringify([tab,t.run_id,t.rev,t.selected,t.preview]);
    if(key!==lastConsent){resetConsent();lastConsent=key;}
    show('consent-pane',fixable && t.preview);
    text('safe',format(t.preview?.safe_payload ?? ''));
    text('analysis',t.analysis ? `${t.analysis.source || 'Grok'} · ${t.analysis.reason}` : '');
    show('proposal-wrap',t.proposal);
    text('provider',`Proposed diff · ${t.proposal?.source || (t.provider==='grok'?'Grok':'Local rule')}`);
    if(changed('diff',t.proposal)){
      if(t.proposal) $('consent-pane').open=false;
      const lines=String(t.proposal?.diff_preview||'').split('\n');
      $('diff').replaceChildren(...lines.map(line=>elem('span',line+'\n',
        line.startsWith('+')?'plus':line.startsWith('-')?'minus':'')));
    }
    show('recheck',t.proposal);show('export',t.proposal);
    const link=t.link;
    text('link-report',link ? `Fuji comparison  ·  Expected IDs: ${ids(link.expected)}  /  Observed: ${ids(link.actual)}  /  Indices: ${ids(link.indices)}` : '');
    const test=t.check;
    text('test-report',test ? (test.passed?'Recheck passed':'Recheck failed') + (state.cloud?'':
      `  ·  Before: ${ids(test.before)}  /  Remaining: ${ids(test.after)}  /  Expected: ${ids(test.expected)}`) : '');
    $('test-report').classList.toggle('warn',Boolean(test && !test.passed));
  }

  function renderReview(t){
    const r=t.review, shared=state.review.shared, connected=state.review.connected;
    text('presence',!shared?'Solo':connected?'Connected':'Disconnected');
    const canReview = shared ? !owner() && connected : owner();
    show('review-tools',canReview && t.selected && r?.key);
    const status={pending:'Awaiting review',accepted:'Accepted',changes:'Changes requested',retest:'Retest requested',fuji:'Fuji check requested'};
    const prompt = !owner() ? 'Waiting for the owner to select a finding.' :
      !git() && t.summary?.linkable ? 'Open GitHub to review a fix against this transaction.' :
      t.facts?.length ? 'Select a finding to start a review.' : 'Review becomes available when a check reports a finding.';
    text('review-state',!t.selected ? prompt :
      [status[r?.status] || 'Pending',canReview?'':r?.assignee,canReview?'':r?.priority].filter(Boolean).join(' · '));
    if (!r) return;
    if(document.activeElement!==$('assign')) $('assign').value=r.assignee || 'unassigned';
    if(document.activeElement!==$('priority')) $('priority').value=r.priority || 'normal';
    const advice = t.facts?.some(f=>f.id===t.selected && f.fixable===false);
    for (const b of document.querySelectorAll('[data-op]')) {
      b.hidden=advice || (b.id!=='accept' && (owner() || (b.dataset.op==='fuji' && !git())));
    }
  }

  function draw(){
    const t=current();
    document.body.classList.toggle('reviewer',!owner());
    show('demo',state.demo);
    text('role',owner()?'':state.cloud?'Remote reviewer':'Reviewer');
    for (const id of ['github','web3']) $(id).setAttribute('aria-pressed',String(tab===id));
    renderScope(t);renderEvidence(t);renderEvents(t);renderReview(t);controls();
  }

  const poll=serial(async()=>{
    try {
      const next = await api.poll(state?.seq || 0);
      if(!next.tabs?.[tab]) {text('status','Waiting for the shared board…');return;}
      if(!state && next.demo && next.role==='owner' && !$('url').value) {
        $('url').value='https://github.com/example/demo';
      }
      state=merge(state,next);
      const draft=voiceDraft(state.voice,pendingVoice,tab,edits);
      if(draft!==null) {
        $('task').value=drafts[tab]=draft;pendingVoice=null;
      }
      if(changed('view', [tab,state.seq,state.tabs,state.active,state.review,state.demo,state.role,state.voice])) draw();
      else controls();
      awaiting=false;
    } catch(err) {
      if(!awaiting)notify('Dashboard connection interrupted. Retrying…');
      awaiting=true;
    }
  });
  const switchTab=id=>{
    if(!state || id===tab) return;
    pendingVoice=null;edits++;resetConsent();
    tab=id;cache={};$('task').value=drafts[tab];dirty=false;
    $('skips').open=false;
    draw();
    if(owner())send('switch');
  };
  for (const id of ['github','web3']) $(id).onclick=()=>switchTab(id);
  $('url').oninput=()=>{
    $('permission').checked=false;
    resetConsent();
    controls();
  };
  for (const id of ['permission','tx','mode','consent']) $(id).oninput=controls;
  $('task').oninput=()=>{
    drafts[tab]=$('task').value;edits++;pendingVoice=null;resetConsent();
    dirty=true;send('draft',{text:drafts[tab]});
  };
  $('load').onclick=()=>send('load',source());
  $('run').onclick=()=>send('run',git()?{...source(),rev:current().rev,text:drafts[tab],mode:'github'}:
    {mode:$('mode').value,text:drafts[tab],tx:$('tx').value.trim()});
  $('recorded').onclick=()=>send('run',{mode:'recorded',text:drafts[tab]});
  $('mic').onclick=()=>{
    pendingVoice={version:state.voice?.version||0,edits,tab};
    send('dictate');
  };
  $('stop').onclick=()=>{pendingVoice=null;send('cancel');};
  for(const name of ['share','invite','choose','recheck','export']) $(name).onclick=()=>send(name);
  $('link').onclick=()=>send('link',{web3_generation:state.tabs.web3.generation});
  const finding=()=>({id:current().selected,text:drafts[tab]});
  $('preview').onclick=()=>{resetConsent();$('consent-pane').open=true;send('preview',finding());};
  $('analyze').onclick=()=>send('analyze',{...finding(),consent:$('consent').checked});
  $('propose').onclick=()=>send('propose',{...finding(),provider:'grok',consent:$('consent').checked});
  $('local').onclick=()=>send('propose',{...finding(),provider:'local',consent:false});
  const review = (op,value)=>send('review',{op,key:current().review.key,value});
  for (const id of ['assign','priority']) $(id).onchange=()=>review(id,$(id).value);
  for (const b of document.querySelectorAll('[data-op]')) b.onclick=()=>review(b.dataset.op);
  poll();
  setInterval(poll,200);
}

if(typeof module!=='undefined' && module.exports) module.exports={merge,serial,voiceDraft,readyToRun,eventState};
if(typeof window!=='undefined') window.addEventListener('pywebviewready',()=>startBoard(window.pywebview.api),{once:true});

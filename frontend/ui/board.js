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
  return Boolean(t.mode!=='local_project' && permission && t.rev && t.url && url.trim() === t.url);
}

function eventState(event, activeOperation, last) {
  const current = activeOperation != null && activeOperation === event.operation && last;
  return {current, status:event.status==='running' && !current ? 'started' : event.status};
}

function boardView(t, tab, owner, active, history) {
  const events = history.filter(e=>e.tab===tab && e.run_id===t.run_id);
  const local = active?.tab===tab ? active.action : null;
  const scanning = local==='load' || local==='run';
  const git = tab==='github', facts = t.facts?.length;
  const setup = owner && !t.rev && !facts && !events.length && !scanning &&
    !Object.keys(t.summary || {}).length;
  const warning = !local && !!t.code && !['idle','done','ready','started'].includes(t.code);
  const read = t.summary?.read;
  // A missing file_count can arrive as zero. Never show more reads than files.
  const count = git && t.mode!=='local_project' && t.rev && t.file_count >= (read ?? 0) ? t.file_count : null;
  const files = read!=null ? `${read}${count!=null?'/'+count:''} ${read===1 && (count==null || count===1)?'file':'files'} read` :
    count!=null ? `${count} ${count===1?'file':'files'}` : '';
  const coverage = [files, t.partial?'Partial coverage':''].filter(Boolean).join(' · ');
  let phase = 'waiting';
  if(scanning) phase=local;
  else if(warning) phase=t.code==='cancelled'?'cancelled':'error';
  else if(facts) phase='results';
  else if(!git && t.summary?.linkable) phase='fuji';
  else if(count===0) phase='empty';
  else if(read===0) phase='unread';
  else if(read!=null) phase='checked';
  else if(git && t.rev) phase='loaded';
  return {phase,setup,warning,events,coverage};
}

function needsFuji(t) {
  const status=t.review?.status;
  // Review.checked clears a passing request unless it still needs linked evidence.
  return status==='fuji' || (t.check?.passed===true && ['changes','retest'].includes(status));
}

function comparisonIds(values,facts) {
  if(values==null) return '—';
  if(!Array.isArray(values)) return typeof values==='string'?values:JSON.stringify(values);
  return values.map(value=>{
    const id=value?.id ?? String(value);
    const rule=facts.find(item=>item.id===id)?.rule;
    return rule && rule!==id ? `${rule} (${id})` : id;
  }).join(', ') || 'none';
}

// Engine v1 returns one decision per case. The offline demo returns finding IDs.
function decisionScore(actual,expected) {
  const bits=values=>Array.isArray(values) && values.length>0 && values.every(v=>v===0 || v===1);
  if(!bits(expected) || !bits(actual) || actual.length!==expected.length) return null;
  return `${actual.filter((v,i)=>v===expected[i]).length}/${expected.length}`;
}

function linkReport(link) {
  if(!link) return '';
  const events=(link.indices || []).map(i=>'#'+i).join(', ');
  const label=`Fuji events ${events}`;
  if(decisionScore(link.actual,link.expected)) return label;
  const names=v=>comparisonIds(v,[]);
  return `${label} · Expected: ${names(link.expected)} · Observed: ${names(link.actual)}`;
}

function checkReport(test,facts) {
  if(!test) return '';
  const label=test.passed?'Recheck passed':'Recheck failed';
  const before=decisionScore(test.before,test.expected);
  const after=decisionScore(test.after,test.expected);
  if(before && after) return `${label} · ${before} → ${after} checks matched`;
  if([test.before,test.after,test.expected].some(a=>Array.isArray(a) && a.some(v=>typeof v==='number')))
    return label+' · Comparison incomplete';
  const names=values=>comparisonIds(values,facts);
  return `${label} · Before: ${names(test.before)}  /  Remaining: ${names(test.after)}  /  Expected: ${names(test.expected)}`;
}

// A dispatch can finish between two polls, without ever producing an event.
// Match the bridge's generation changes as well as the expected result.
function actionOutcome(request, snapshot) {
  const {tab,action,run,selected,key,generation,op} = request;
  const t = snapshot.tabs[tab], active = snapshot.active;
  const freshRun = action==='load' || action==='run';
  const verifying = action==='recheck' || action==='link';
  const review = t?.review, nextKey = review?.key;
  if (!Number.isInteger(t?.generation)) return 'clear';
  if (t.generation < generation || (freshRun && t.generation===generation)) return 'pending';
  if (action==='select') {
    return t.run_id===run && t.selected===request.id && t.generation===generation+1 ? 'success':'clear';
  }
  if (action!=='choose' && t.run_id!==run) return 'clear';
  if (!freshRun && action!=='choose' && (t.selected!==selected || t.rev!==request.rev)) return 'clear';
  const samePatch = key?.digest && key.run_id===run && key.id===selected &&
    nextKey?.run_id===run && nextKey.id===selected && nextKey.digest===key.digest &&
    t.proposal?.digest===key.digest && t.proposal.id===selected;
  if (action==='review') {
    // Review commands are synchronous. Approval leaves generation and tab.code unchanged.
    if (op==='accept') return !active && samePatch && t.generation===generation &&
      key.evidence_version===nextKey.evidence_version && review.status==='accepted' &&
      t.check?.passed===true && !t.link_pending && (snapshot.role!=='owner' || review.can_export===true)
      ? 'success':'clear';
    const confirmed = op==='assign' ? review?.assignee===request.value :
      op==='priority' ? review?.priority===request.value : review?.status===op;
    return confirmed ? 'success':'clear';
  }
  // Load/run replace the tab. Propose, recheck and link invalidate evidence before
  // starting. Every worker advances generation once more when it settles.
  const start = generation + Number(freshRun || verifying || action==='propose');
  if (active) {
    const chained = action==='link' && active.action==='recheck';
    if (active.tab!==tab || active.run_id!==run || (!chained && active.action!==action) ||
        t.generation!==start+(chained?2:0)) return 'clear';
    // A linked recheck takes the next consecutive operation under the same lock.
    if (Number.isInteger(active.operation)) {
      const operation = active.operation - Number(chained);
      if (request.operation!=null && request.operation!==operation) return 'clear';
      request.operation = operation;
    }
    return 'pending';
  }
  if (t.generation<=start || t.code==='started') return 'pending';
  if (t.code==='cancelled') return 'clear';
  if (t.code!=='done') return 'error';
  if (t.generation!==start+(action==='link'?3:1)) return 'clear';
  if (verifying) {
    // Both invalidate() and checked() advance the evidence version, and
    // attaching Fuji evidence first invalidates it one additional time.
    if (!samePatch || nextKey.evidence_version!==key.evidence_version+(action==='link'?3:2) ||
        t.link_pending || (action==='link' && !t.link)) return 'clear';
    return t.check?.passed===true ? 'success':'error';
  }
  if (action==='export') return samePatch && key.evidence_version===nextKey.evidence_version &&
    review.can_export && t.message==='Patch saved.' ? 'success':'clear';
  if (freshRun) return t.rev && t.mode===request.mode ? 'success':'clear';
  if (action==='choose') return !t.run_id && t.mode==='solidity' && t.filename &&
    (!request.name || t.filename===request.name) ? 'success':'clear';
  if (action==='propose') return t.proposal?.id===selected && t.proposal.digest &&
    t.provider===request.provider ? 'success':'clear';
  if ((action==='preview' && !t.preview) || (action==='analyze' && t.analysis?.id!==selected)) return 'clear';
  return 'success';
}

function startBoard(api, browser = null) {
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
  // Prefer a line break at the directory boundary without changing the copied path.
  function pathLabel(value) {
    const node=elem('span');
    const split=value.lastIndexOf('/')+1;
    if(split) node.append(value.slice(0,split),elem('wbr'));
    node.append(value.slice(split));
    return node;
  }
  const format = value => typeof value === 'string' ? value : JSON.stringify(value,null,2);
  const changed = (id,data) => {
    const key = JSON.stringify(data);
    if (cache[id] === key) return false;
    cache[id] = key;
    return true;
  };
  // Fade newly selected content once, even when the board keeps polling.
  const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)');
  function reveal(id) {
    if (reducedMotion.matches) return;
    $(id).animate([{opacity: .25}, {opacity: 1}], {duration: 240, easing: 'cubic-bezier(.2,0,0,1)'});
  }

  let state, tab = browser?.tab() || 'github', edits = 0, pendingVoice, cache = {}, errorTimer;
  let sending = false, awaiting = false, lastConsent = '', dirty = false;
  const drafts = {github:'', web3:''};
  const titles = {
    invalid:'Check the input and try again.', declined:'Permission or consent required.',
    unavailable:'Unavailable. Check your connection or integration settings.',
    forbidden:'This action needs current review permission.',
    stale:'The evidence changed. Review the current version and try again.',
    busy:'Finish or stop the active operation first.', unsupported:'This action is unavailable here.',
    error:'The request failed. Check your input and try again.',
    timeout:'The download timed out. Check the current approval and try again.',
    cancelled:'Action stopped.', needs_review:'Review the current input and try again.',
  };
  const errorTitle = code=>typeof code==='string' && Object.hasOwn(titles,code) ? titles[code] : titles.error;
  // The browser translates engine statuses. The desktop bridge can also supply
  // provider text, so only expose known messages from native operations here.
  const nativeMessages = {
    done:['Patch saved.', 'Reviewer window opened.', 'Check your terminal for the invite.'],
    cancelled:['Stopped.', 'Save cancelled.'],
    stale:['Revision changed. Reload the input.'],
    error:['Choose one .sol file of at most 256 KiB.', 'Could not save. Choose a new .diff filename.',
      'Dictation unavailable. Type your task instead.'],
    unavailable:['Could not open review.', 'Cloud review unavailable. Check LiveKit settings and run from a terminal.'],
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

  let feedback;
  function endPending(request) {
    if (!request.pending) return;
    request.pending=false;
    request.control.removeAttribute('aria-busy');
    if (request.action==='recheck' || request.action==='link') {
      text('test-report','');
      delete cache.view;
    }
  }
  function clearFeedback() {
    if (!feedback) return;
    clearTimeout(feedback.timer);
    endPending(feedback);
    delete feedback.control.dataset.feedback;
    show('feedback',false);
    delete $('feedback').dataset.feedback;
    text('feedback','');
    feedback=null;
  }
  function actionControl(action, args) {
    if (action==='run' && args.mode==='local_project') return $('local-project');
    if (action==='run' && args.mode==='recorded') return $('recorded');
    if (action==='propose' && args.provider==='local') return $('local');
    if (action==='review') return $(args.op) || document.querySelector(`[data-op="${args.op}"]`);
    if (action==='select') return [...$('findings').children].find(row=>row.dataset.finding===args.id);
    return $({dictate:'mic',cancel:'stop',discard:'choose'}[action] || action);
  }
  function beginFeedback(action,args) {
    clearFeedback();
    notify('');
    const control=actionControl(action,args);
    const {generation,run_id:run,rev,selected,review}=state.tabs[args.tab];
    control.setAttribute('aria-busy','true');
    control.dataset.feedback='pending';
    feedback={action,control,tab:args.tab,generation,run,rev,selected,key:review?.key,
      op:args.op,value:args.value,id:args.id,name:args.name,provider:args.provider,
      mode:action==='load'?'github':args.mode,pending:true};
    return feedback;
  }
  function finishFeedback(request,outcome) {
    if (feedback!==request || outcome==='pending') return;
    if (outcome==='clear' || (browser && (!browser.visible() || browser.tab()!==tab))) return clearFeedback();
    endPending(request);
    request.control.dataset.feedback=outcome;
    const confirmation = request.op==='accept' ? 'Approved for export.' :
      request.action==='export' ? (browser ? 'Patch sent to your browser.' : 'Patch saved.') : '';
    if (outcome==='success' && confirmation) {
      $('feedback').dataset.feedback=outcome;
      text('feedback',confirmation);
      show('feedback',true);
    }
    request.timer=setTimeout(()=>{if (feedback===request) clearFeedback();},3500);
  }

  async function send(action, args = {}) {
    if (!state) return;
    const silent = action==='draft' || action==='switch';
    const quiet = silent || action==='cancel';
    if (!quiet && sending) return;
    if(browser && action==='run') browser.beginRun(tab);
    const payload = {tab, generation:current().generation, ...args};
    const request = silent ? null : beginFeedback(action,payload);
    if (!quiet) sending=true;
    if (request) controls();
    try {
      const result = await api.dispatch(action,payload);
      if (request && request===feedback) {
        if (result.ok!==true) {
          if (action==='dictate') pendingVoice=null;
          finishFeedback(request,'error');
          notify(errorTitle(result.code));
        } else if (browser && action==='export') {
          // WebSession and the browser checked the digest, current approval,
          // fresh generation and response body before handing off the download.
          const handedOff=result.code==='done' && result.handedOff===true;
          finishFeedback(request,handedOff?'success':'error');
          if (!handedOff) notify(titles.error);
        } else if (action==='cancel' || result.code==='queued') {
          // A cloud review is only queued. The next shared view owns its status.
          clearFeedback();
        } else {
          const synchronous = action==='review' || action==='select';
          const newRun = action==='load' || action==='run';
          const validRun = newRun ? result.run_id && result.run_id!==request.run : result.run_id===request.run;
          if (validRun && result.code===(synchronous?'done':'started')) {
            request.run=result.run_id;
            request.acknowledged=true;
          } else clearFeedback();
        }
      }
      if (result.ok && action === 'draft' && payload.text === drafts[payload.tab]) dirty=false;
      return result;
    } catch {
      if ((request && request===feedback) || (silent && payload.tab===tab)) {
        if (request) finishFeedback(request,'error');
        notify(browser ? 'Connection interrupted. Check the current result before trying again.' :
          'The Python bridge could not receive the action. Check the app and try again.');
      }
    } finally {
      if (browser && !quiet) {
        // The browser queues this read behind the dispatch and any earlier poll.
        // Keep actions locked until the new generation has reached the UI.
        await pollNow();
        sending=false;
        controls();
      } else {
        if (!quiet) sending=false;
        await poll();
      }
    }
  }

  function controls() {
    if (!state) return;
    const t=current(), web=state.tabs.web3;
    const pendingAction = feedback?.pending && feedback.tab===tab ? feedback.action : null;
    const operation = awaiting ? null : state.active?.tab===tab ? state.active.action : pendingAction;
    document.body.classList.toggle('checking',(!browser || browser.tab()===tab) &&
      (operation==='load' || operation==='run'));
    text('scan-label',operation==='load' || operation==='run' ? activityLabel(operation) : '');
    if (pendingAction==='recheck' || pendingAction==='link') {
      text('test-report',activityLabel(operation));
      $('test-report').classList.remove('warn');
    }
    const busy = Boolean(sending || feedback?.pending || state.active || (browser && awaiting));
    const available = !busy && owner();
    const isSol = $('mode').value === 'solidity';
    const reading = browser?.readingFile();
    const hasFile = Boolean(t.filename && !reading);
    const hasTx = /^0x[\da-f]{64}$/i.test($('tx').value.trim());
    const bundled = git() && t.mode==='local_project';
    const canCheck = git() ? validProject() : (isSol ? hasFile : hasTx);
    const setup = document.body.classList.contains('setup-view');
    show('load',git());
    show('local-project',git() && !state.demo && owner());
    enable('local-project',available && !dirty);
    show('run',!git() || (!setup && !bundled));
    show('recorded',!git());
    const stoppable = owner() && !!state.active && !['share','invite'].includes(state.active.action)
      && !(browser && state.active.action==='export');
    show('stop',stoppable);
    enable('stop',stoppable && !awaiting && !(feedback?.pending && feedback.action==='cancel'));
    text('load-label',setup?'Load repository':validProject()?'Reload':'Load');
    const noSources = git() && !bundled && !!t.rev && !t.facts?.length && t.file_count===0 && !t.summary?.read;
    $('load').classList.toggle('primary', !bundled && (setup || !t.rev || !validProject() || noSources));
    $('run').classList.toggle('primary',!noSources && (!git() || validProject()) && !t.facts?.length);
    const staleProject = git() && !bundled && !!t.rev && !validProject();
    const typedURL = bundled && !!source().url;
    const pending=t.link_pending && !state.active;
    show('input-warning',staleProject || typedURL || pending);
    if(pending) text('input-warning','Run a new Web3 check or restart the project to replace the previous Fuji evidence.');
    else if(typedURL) text('input-warning','Reviewing demo_project/. Confirm permission and choose Load to switch to the GitHub URL.');
    else if(staleProject) text('input-warning',source().url!==t.url?
      'Results still refer to the previous repository. Confirm permission and load the new URL.':
      'Confirm permission to continue reviewing this repository.');
    show('git-fields',git()); show('chain-fields',!git());
    show('choose',isSol); show('filename',isSol); show('tx',!isSol);
    text('filename',reading ? 'Reading ' + reading + '…' : t.filename || 'One file up to 256 KiB');
    enable('load',available && source().authorized && source().url);
    enable('choose',available); enable('recorded',available);
    enable('mode',available); enable('run',available && canCheck && !noSources && !dirty);
    enable('mic',available && !dirty);
    enable('share',available && !dirty && !state.review.connected);
    enable('invite',available && !dirty && !state.review.connected);
    enable('url',available); enable('permission',available); enable('tx',available);
    enable('task',owner() && (!busy || state.active?.action === 'dictate'));
    const fact = (t.facts || []).find(f=>f.id===t.selected);
    const fixable = fact && fact.fixable !== false;
    const sameProject = !t.link_pending && (!git() || bundled || validProject());
    const eligible = available && sameProject && !dirty && fixable;
    $('local').classList.toggle('primary',!t.proposal && !t.preview);
    $('analyze').classList.toggle('primary',!!t.preview && !t.analysis);
    $('propose').classList.toggle('primary',!!t.analysis && !t.proposal);
    enable('preview',eligible); enable('local',eligible);
    if(browser) {
      show('preview',state.grok);
      browser.inputs(tab,t,setup);
    }
    enable('analyze',eligible && t.preview && $('consent').checked);
    enable('propose',eligible && t.preview && $('consent').checked && t.analysis);
    enable('recheck',eligible && t.proposal);
    enable('export',eligible && t.review?.can_export);
    $('export').classList.toggle('primary',!!t.review?.can_export);
    $('recheck').classList.toggle('primary',!t.review?.can_export && !t.check?.passed);
    const target = git() && t.review?.can_request_fuji && web.summary?.linkable;
    show('link',target && fixable);
    enable('link',eligible && target && t.proposal);
    $('link').title = t.proposal ? 'Compare revisions and recheck' : 'Propose a fix first';
    enable('accept',!busy && t.review?.can_accept && (!owner() || sameProject));
    for (const btn of $('findings').querySelectorAll('button')) {
      // Keep focus on the selected row while dispatch is pending.
      btn.disabled=!owner();
      btn.setAttribute('aria-disabled',String(!available));
    }
  }

  function activityLabel(action) {
    const labels = {
      load:'Loading repository',run:'Running checks',dictate:'Dictating',share:'Opening reviewer window',
      invite:'Preparing invitation',preview:'Preparing preview',analyze:'Analyzing finding',
      propose:'Preparing fix',link:'Comparing revisions',recheck:'Rechecking fix',
      choose:'Choosing file',export:'Saving patch',
    };
    return (typeof action==='string' && Object.hasOwn(labels,action) ? labels[action] : 'Working')+'…';
  }

  function renderScope(t,view) {
    const active = state.active;
    const mode = t.mode === 'local_project' ? 'Local project · demo_project' :
      t.mode === 'recorded' ? 'Recorded Fuji' :
      t.mode === 'solidity' ? 'Solidity' : t.mode === 'fuji' ? 'Fuji' : '';
    const elsewhere = active && active.tab!==tab;
    const known = typeof t.code==='string' && Object.hasOwn(nativeMessages,t.code) &&
      nativeMessages[t.code].includes(t.message);
    const message = browser || known ? t.message : '';
    let status = message || (t.rev?'Ready':'Awaiting input');
    if(view.warning) status = message || errorTitle(t.code);
    else if(active && !elsewhere) status = activityLabel(active.action);
    else if(!owner() && !state.review.connected) status = 'Review disconnected';
    else if(!message && view.phase==='results') status = 'Review findings';
    else if(!message && view.phase==='empty') status = 'No source files';
    else if(!message && view.phase==='unread') status = 'No files checked';
    text('operation',elsewhere ? (active.tab==='github'?'GitHub':'Web3')+' · '+activityLabel(active.action):'');
    show('operation',elsewhere);
    text('status',(mode ? mode+'  /  ' : '') + status);
    $('status').classList.toggle('warn',view.warning);
    $('status').classList.toggle('active',Boolean(active && !elsewhere));
    $('status').parentElement.classList.toggle('quiet',!!(view.setup && !active && !view.warning && !message));
    text('revision', t.rev ? (git() && t.mode!=='local_project'?'SHA  ':'Rev  ') + String(t.rev).slice(0,12) : '');
    $('revision').title = String(t.rev || '');
    text('coverage',[t.branch,view.coverage].filter(Boolean).join(' · '));
    const skipped = t.skipped || [];
    show('skips',skipped.length);text('skipped-count',`${skipped.length} skipped`);
    if(changed('skip',skipped)) $('skipped').replaceChildren(...skipped.map(s=>
      elem('p',typeof s === 'string'?s:`${s.file || s.path || 'File'} · ${s.reason || 'Not read'}`)));
    renderChain(t.summary || {});
  }

  function renderChain(summary) {
    const fields = Object.entries(summary).filter(([k,v])=>!['linkable','fields','read'].includes(k) && v!=null);
    const result=$('chain-result');
    show('chain-result',!git() && fields.length);
    if(git() || !changed('summary',fields)) return;
    if(fields.length) reveal('chain-result');
    const {rows,alerts}=summary;
    const hasEvents=Array.isArray(rows) && rows.every(r=>Number.isInteger(r?.index)) && Array.isArray(alerts);
    const cells=fields.filter(([k])=>!hasEvents || !['rows','alerts'].includes(k)).map(([k,v])=>{
      const cell=elem('div');
      const value=Array.isArray(v) ? v.map(item=>item?.id ?? format(item)).join(', ') || 'none' :
        typeof v==='boolean' ? (v?'Yes':'No') : format(v);
      cell.append(elem('span',k.replaceAll('_',' ')),elem('b',value));
      return cell;
    });
    result.replaceChildren();
    if(!hasEvents) { result.append(...cells); return; }
    const list=elem('section',null,'fuji-events');
    const numbers=alerts.map(n=>'#'+n).join(', ');
    list.append(elem('h2',`${rows.length} role event${rows.length===1?'':'s'} · ${alerts.length} alert${alerts.length===1?'':'s'} ${numbers}`));
    for (const row of rows) {
      const alert=alerts.includes(row.index);
      const line=elem('p',null,alert?'notified':'');
      line.append(elem('b',row.id || `#${row.index} ${row.event}`),elem('strong',alert?'Notify':'No alert'));
      list.append(line);
    }
    const details=elem('details');
    const metadata=elem('section',null,'metadata');
    metadata.append(...cells);
    details.append(elem('summary','Transaction details'),metadata);
    list.append(details);
    result.append(list);
  }

  function renderDecisions(test,rule,link) {
    const scores=$('decisions');
    if(!changed('decisions',[test,rule,link])) return;
    const valid=rule==='ALERT-PATH' && test && decisionScore(test.before,test.expected) &&
      decisionScore(test.after,test.expected);
    scores.hidden=!valid;
    scores.replaceChildren();
    if(!valid) return;
    const table=elem('table');
    table.append(elem('caption','Alert decisions · 1 = notify, 0 = skip'));
    const head=table.createTHead().insertRow();
    head.append(elem('th','Case'));
    for(let i=0;i<test.expected.length;i++){
      const cell=elem('th',String.fromCharCode(65+i));
      const event=link?.indices?.[i-4];
      if(event!=null) cell.append(elem('small','#'+event));
      head.append(cell);
    }
    const body=table.createTBody();
    for (const [label,values] of [['Before',test.before],['After',test.after],['Expected',test.expected]]) {
      const row=body.insertRow();
      row.append(elem('th',label));
      values.forEach((v,i)=>row.append(elem('td',v,v!==test.expected[i]?'minus':label==='After'?'plus':'')));
    }
    scores.append(table);
  }

  function renderEvents(events) {
    const active = !awaiting && state.active?.tab === tab ? state.active.operation : null;
    if (!changed('history',[tab,events,active])) return;
    const list = $('events');
    const follow = list.scrollHeight-list.scrollTop-list.clientHeight<25;
    list.replaceChildren(...events.map(e=>{
      const item=elem('div',null,'event');
      const progress=e.total!=null && e.done!=null ? ` ${e.done}/${e.total}`:'';
      const {current:latest,status} = eventState(e,active,e===events.at(-1));
      item.classList.toggle('done',e.status==='done');
      item.classList.toggle('current',latest);
      item.append(elem('b',e.agent),elem('span',status+progress,'event-status'),
        elem('time',`${(e.elapsed_ms/1000).toFixed(2)}s`),
        pathLabel([e.action,e.target].filter(Boolean).join(' · ')));
      return item;
    }));
    if(!events.length) list.append(elem('p',state.cloud?'Activity stays on the owner’s laptop.':'Actions will appear here as agents report them.','hint'));
    if(follow)list.scrollTop=list.scrollHeight;
  }

  // Display-only triage hints. Neither this map nor a severity changes Review.priority.
  const estimates = new Map([
    ['LOG-DATA','high'], ['ALERT-PATH','high'], ['CONFIG','medium'], ['LOG-SAMPLE','low']
  ]);
  const reportedSeverity = fact=>typeof fact.severity==='string' &&
    ['critical','high','medium','low'].includes(fact.severity.toLowerCase());
  function priority(fact,mixed) {
    const reported = reportedSeverity(fact);
    const value = reported ? fact.severity.toLowerCase() : estimates.get(fact.rule) || 'unrated';
    const prefix = mixed && !reported && value!=='unrated' ? 'Est. ' : '';
    const badge = elem('small',prefix+value[0].toUpperCase()+value.slice(1),'priority');
    badge.dataset.level = value;
    const source = reported ? 'Reported severity' : value==='unrated' ? 'No rating' : 'Estimated priority';
    badge.title = source;
    badge.setAttribute('aria-label',source + ', ' + value);
    return badge;
  }
  function renderEvidence(t,view) {
    const facts=t.facts||[];
    const f=facts.find(item=>item.id===t.selected);
    text('count',facts.length);
    const list=$('findings');
    if(changed('facts',facts)) {
      const provided = facts.some(reportedSeverity);
      const estimated = facts.some(f=>!reportedSeverity(f) && estimates.has(f.rule));
      const mixed = provided && estimated;
      text('priority-note',mixed ? 'Severity and estimated priority' : provided ? 'Reported severity' :
        estimated ? 'Estimated priority by rule' : 'No priority assigned');
      const focused=document.activeElement;
      const previous=list.contains(focused) ? focused.dataset.finding : undefined;
      list.replaceChildren(...facts.map(item=>{
        const row=elem('button');
        row.type='button';
        row.dataset.finding=item.id;
        row.append(elem('b',item.rule||item.id));
        if (!state.cloud) row.append(priority(item,mixed));
        row.append(pathLabel(`${item.file || 'File'}:${item.line ?? '—'}`));
        row.onclick=()=>{
          if(row.getAttribute('aria-disabled')==='true') return;
          const reveal = browser?.revealFinding(item.id);
          if(current().selected===item.id) { reveal?.(); return; }
          resetConsent();
          send('select',{id:item.id}).then(result=>{ if(result?.ok) reveal?.(); });
        };
        return row;
      }));
      if(previous!=null && owner()) [...list.children].find(b=>b.dataset.finding===previous)?.focus({preventScroll:true});
    }
    for(const row of list.children) row.setAttribute('aria-pressed',String(row.dataset.finding===t.selected));
    show('priority-note',facts.length && !state.cloud);
    show('switch-note',facts.length>1 && t.proposal);
    show('list-hint',!facts.length);
    show('empty',!f);show('evidence',f);
    if(!f) {
      const notes={
        load:['Loading the repository','Follow the source agent in the history.','Reading the project…'],
        run:['Checking the project','Agent activity will appear as it happens.','Waiting for results…'],
        error:['Action unavailable',owner()?'Check the status above and try again.':'The owner can retry the action.','No result available.'],
        cancelled:['Action stopped',owner()?'Check the input before trying again.':'Waiting for the owner.','No result available.'],
        fuji:['Fuji results ready',owner()?'Open GitHub to test a proposed fix against this transaction.':'The transaction summary is above.','See the transaction summary above.'],
        empty:['No source files found','Check the skipped files or choose another repository.','No files to check.'],
        unread:['No files were checked',t.skipped?.length?'Open the skipped files list to see why.':'Check the input and try again.','No results to review.'],
        checked:['No findings reported',t.partial?'Only part of this project was checked. Review skipped files above.':'See the coverage above for details.','No findings in this result.'],
        loaded:['Ready to run',owner()?(browser?'Choose Run to check the loaded revision.':'Choose Run to start. You can type or dictate a task first.'):'Waiting for the owner to run a check.','Results will appear after the check.'],
        waiting:owner()?['Choose an input',git()?'Confirm permission and load the repository.':'Choose a Solidity file, enter a Fuji hash or run the recorded example.','No findings yet.']:
          state.review.connected?['Waiting for a selection','The owner’s selected finding will appear here.','No findings yet.']:
          ['Review disconnected','Ask the owner to share the board again.','No active review.'],
      };
      const [title,message,hint]=notes[view.phase] || notes.waiting;
      text('empty-title',title);text('empty-message',message);text('list-hint',hint);
      return;
    }
    text('rule',f.rule || f.id);
    text('path',`${f.file || 'File'}:${f.line ?? '—'}`);
    text('message',state.cloud?'Only file aliases, line numbers and review status are shared.':f.message);
    const sourceLine=f.source ?? f.snippet ?? f.source_line;
    show('source-wrap',!state.cloud && sourceLine!=null);
    text('line',f.line ?? '');
    text('source',sourceLine);
    text('recommend',f.recommendation || '');
    if(changed('selection',[t.run_id,t.selected])) reveal('finding-detail');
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
    const link=t.proposal && t.review?.can_request_fuji && t.link;
    text('link-report',linkReport(link));
    const test=t.check;
    text('test-report',state.cloud && test ? (test.passed?'Recheck passed':'Recheck failed') : checkReport(test,facts));
    $('test-report').classList.toggle('warn',Boolean(test && !test.passed));
    renderDecisions(test,f.rule,link);
  }

  function renderReview(t){
    const r=t.review, shared=state.review.shared, connected=state.review.connected;
    text('presence',!shared?'Solo':connected?'Connected':'Disconnected');
    $('presence').classList.toggle('connected',shared && connected);
    const canReview = shared ? !owner() && connected : owner();
    show('review-tools',canReview && t.selected && r?.key);
    const status={pending:'Awaiting review',accepted:'Accepted',changes:'Changes requested',retest:'Retest requested',fuji:'Fuji check requested'};
    const prompt = shared && !connected ? 'No reviewer connected.' : !owner() ? 'Waiting for the owner to select a finding.' :
      !git() && t.summary?.linkable ? 'Open GitHub to review a fix against this transaction.' :
      t.facts?.length ? 'Select a finding to start a review.' : 'Review becomes available when a check reports a finding.';
    const advice = t.facts?.some(f=>f.id===t.selected && f.fixable===false);
    const label=advice && r?.status==='pending' ? 'Recommendation only' : status[r?.status] || 'Pending';
    text('review-state',!t.selected ? prompt :
      [label,canReview?'':r?.assignee,canReview?'':r?.priority].filter(Boolean).join(' · '));
    let hint='';
    if(shared && !connected) hint=owner()?'Share again to reconnect a reviewer before saving a patch.':'Reconnect to resume this review.';
    else if(t.link_pending) hint=state.active?'Updating evidence…':'Waiting for new Web3 evidence or a new project run.';
    else if(t.selected && !advice) {
      if(r?.can_export) hint='Save the approved patch as a new .diff file.';
      else if(r?.status==='accepted') hint='The owner can save this patch.';
      else if(needsFuji(t)) hint=owner()?
        'Run a Fuji check in Web3, then select “Test with this project” on GitHub.':
        'Waiting for the owner to link Fuji evidence.';
      else if(r?.can_accept) hint=state.cloud?'Confirm the current check with the owner before accepting.':'Review the proposed diff and test results before accepting.';
      else if(t.check?.passed) hint='Waiting for the reviewer to accept the current result.';
      else if(t.proposal) hint=owner()?'Recheck the proposed fix before approval.':'The owner needs to run a recheck.';
      else if(owner()) hint=browser && !state.grok ? 'Choose Local rule to see a suggested fix, then Recheck to test it.' :
        'Choose Local rule for an offline fix or preview what Grok would receive.';
    }
    text('review-hint',hint);
    if(!r) return;
    if(document.activeElement!==$('assign')) $('assign').value=r.assignee || 'unassigned';
    if(document.activeElement!==$('priority')) $('priority').value=r.priority || 'normal';
    for (const b of document.querySelectorAll('[data-op]')) {
      const fuji=b.dataset.op==='fuji';
      b.hidden=advice || (b.id!=='accept' && (owner() || (fuji && (!git() || !(r.can_request_fuji || state.cloud)))));
      if(fuji && state.cloud && !state.demo) b.title='Confirm ALERT-PATH with the owner first. Other findings cannot use Fuji.';
    }
  }

  function draw(){
    const t=current();
    const view=boardView(t,tab,owner(),state.active,state.events);
    document.body.classList.remove('connecting');
    document.body.classList.toggle('setup-view',view.setup);
    document.body.classList.toggle('web3',!git());
    document.body.classList.toggle('reviewer',!owner());
    text('start-title',git()?'Review a repository':'Check Web3 activity');
    text('start-hint',git() ? state.demo?
      'Try a code review with sample data. The repository won’t be downloaded.':
      'Load a public GitHub repository or choose Local project to check the bundled example offline.':
      'Choose a Solidity file or a Fuji transaction. You can also try a recorded example.');
    show('demo',state.demo);
    text('role',owner()?'':state.cloud?'Remote reviewer':'Reviewer');
    for (const id of ['github','web3']) $(id).setAttribute('aria-pressed',String(tab===id));
    renderScope(t,view);renderEvidence(t,view);renderEvents(view.events);renderReview(t);controls();
    browser?.render(state,tab,view);
    if (awaiting) showInterruption();
  }

  // Keep the last snapshot for recovery, but never present it as live activity.
  function showInterruption() {
    const status = $('status');
    status.parentElement.classList.remove('quiet');
    status.classList.remove('active');
    status.classList.add('warn');
    text('status','Connection interrupted. Retrying…');
    show('operation',false);
    if (!state || state.active?.tab!==tab) return;
    const view = boardView(current(),tab,owner(),state.active,state.events);
    renderEvents(view.events);
    if (view.phase==='load' || view.phase==='run') {
      text('empty-title','Waiting for a connection');
      text('empty-message','The check status will update when the dashboard reconnects.');
      text('list-hint','Waiting for an update.');
    }
  }

  async function pollNow(){
    // A read already in flight at dispatch or acknowledgment cannot confirm it.
    // Capture the request before awaiting, even for polls that skip draw().
    const request = feedback?.acknowledged ? feedback : null;
    try {
      const next = await api.poll(state?.seq || 0);
      if(!next.tabs?.[tab]) {
        clearFeedback();
        controls();
        text('status','Waiting for the shared board…');
        return;
      }
      if(!state && browser) {
        $('url').value=next.tabs.github.url || '';
        $('permission').checked=false;
        if(next.tabs.web3.mode==='fuji') $('mode').value='fuji';
      }
      if(!state && next.demo && next.role==='owner' && !$('url').value) {
        $('url').value='https://github.com/example/demo';
      }
      if(request && request===feedback && next.seq>=(state?.seq || 0)) {
        const outcome=actionOutcome(request,next);
        if(request.pending) finishFeedback(request,outcome);
        else if(request.control.dataset.feedback==='success' && outcome!=='success') clearFeedback();
      }
      state=merge(state,next);
      const draft=voiceDraft(state.voice,pendingVoice,tab,edits);
      if(draft!==null) {
        $('task').value=drafts[tab]=draft;pendingVoice=null;
      }
      if(awaiting) {
        if (next.seq < state.seq) return;
        delete cache.view;
      }
      awaiting=false;
      if(changed('view', [tab,state.seq,state.tabs,state.active,state.review,state.demo,state.role,state.voice,state.grok])) draw();
      else controls();
    } catch(err) {
      clearFeedback();
      awaiting=true;
      controls();
      showInterruption();
    }
  }
  const poll=serial(pollNow);
  const switchTab=id=>{
    if(browser || id!==tab) {
      clearFeedback();
      notify('');
      document.body.classList.remove('checking');
    }
    if(browser) {
      clearBrowserPreview();
      if(!id) return;
      if(!state) {tab=id;return;}
      cache={};
      if(id===tab) {poll();return;}
    }
    if(!state || id===tab) return;
    pendingVoice=null;edits++;resetConsent();
    tab=id;cache={};$('task').value=drafts[tab];dirty=false;
    $('skips').open=false;
    draw();
    if(document.body.classList.contains('setup-view')) reveal('intro');
    if(owner() && !browser)send('switch');
  };
  function clearBrowserPreview(){
    browser.invalidatePreview();
    // A freshly requested preview can have the same content as the cleared one.
    delete cache.view;
    resetConsent();
    if(state) {
      for(const data of Object.values(state.tabs)) data.preview=data.analysis=null;
    }
    $('consent-pane').hidden=true;
    $('consent-pane').open=false;
    text('safe','');
    text('analysis','');
  }
  for (const id of ['github','web3']) $(id).onclick=()=>browser ? browser.go(id) : switchTab(id);
  $('url').oninput=()=>{
    $('permission').checked=false;
    if(browser) clearBrowserPreview();
    else resetConsent();
    controls();
  };
  for (const id of ['permission','tx','mode','consent']) $(id).oninput=()=>{
    if(browser && id!=='consent') clearBrowserPreview();
    controls();
  };
  $('task').oninput=()=>{
    drafts[tab]=$('task').value;edits++;pendingVoice=null;resetConsent();
    if(browser) {
      clearBrowserPreview();
      controls();
      return;
    }
    dirty=true;send('draft',{text:drafts[tab]});
  };
  $('load').onclick=()=>send('load',source());
  $('local-project').onclick=()=>{
    resetConsent();
    $('permission').checked=false;
    send('run',{mode:'local_project',text:drafts[tab]});
  };
  $('run').onclick=()=>send('run',git()?{...source(),rev:current().rev,text:drafts[tab],mode:'github'}:
    {mode:$('mode').value,text:drafts[tab],tx:$('tx').value.trim()});
  $('recorded').onclick=()=>send('run',{mode:'recorded',text:drafts[tab]});
  $('mic').onclick=()=>{
    pendingVoice={version:state.voice?.version||0,edits,tab};
    send('dictate');
  };
  $('stop').onclick=()=>{
    pendingVoice=null;
    if(!browser) return send('cancel');
    const active=state.active;
    if(active) send('cancel',{tab:active.tab,generation:state.tabs[active.tab].generation,operation:active.operation});
  };
  for(const name of ['share','invite','choose','recheck','export']) $(name).onclick=()=>send(name);
  if(browser) $('choose').onclick=()=>{
    clearFeedback();
    notify('');
    clearBrowserPreview();
    browser.choose(current().generation, send, notify, controls);
  };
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
  setInterval(()=>{if(!browser || browser.visible())poll();},200);
  return switchTab;
}

if(typeof module!=='undefined' && module.exports) module.exports={merge,serial,voiceDraft,readyToRun,eventState,boardView,comparisonIds,needsFuji,decisionScore,linkReport,checkReport};
if(typeof window!=='undefined') window.addEventListener('pywebviewready',()=>startBoard(window.pywebview.api),{once:true});

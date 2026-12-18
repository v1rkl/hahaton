'use strict';

(() => {
  const $ = id => document.getElementById(id);
  const github = '#/dashboard/github', web3 = '#/dashboard/web3';
  const tab = () => location.hash === github ? 'github' : location.hash === web3 ? 'web3' : null;
  const go = id => { location.hash = id === 'github' ? github : web3; };
  const key = 'aegis.session';
  let token, routeVersion = 0, navigate, connecting = false, failure = '';
  let snapshot, preview, selection = 0, pendingFile = '';
  let rejectedGeneration = null;
  try { token = sessionStorage.getItem(key); } catch { /* In-memory session only */ }

  // Set up the web controls once. Only the native shell has a reviewer window.
  const header = document.querySelector('header');
  const setup = document.querySelector('.setup');
  setup.id = 'source-inputs';
  const template = $('web-controls').content;
  setup.before(template.querySelector('#source-bar'));
  setup.append(template.querySelector('#example'));
  $('example').append($('local-project'),$('recorded'));
  document.querySelector('.evidence').prepend(template.querySelector('#back-findings'));
  $('analysis-tools').after(template.querySelector('#open-fuji'));
  $('rule').tabIndex = -1;
  $('back-findings').onclick = () => {
    const row = $('findings').querySelector('[aria-pressed=true]');
    row?.focus({preventScroll:true});
    row?.scrollIntoView({block:'center'});
  };
  $('local-project').lastChild.textContent = 'Run example project';
  $('local-project').title = 'Check the bundled example offline';
  $('local').lastChild.textContent = 'Suggest fix';
  $('accept').lastChild.textContent = 'Approve for export';
  $('review-state').setAttribute('role','status');
  document.querySelector('.evidence > h2').append($('review-state'));
  $('analysis-tools').before($('review-hint'));
  const brand = header.querySelector('.brand');
  $('home-brand').prepend(brand.querySelector('svg').cloneNode(true));
  const reduced = matchMedia('(prefers-reduced-motion: reduce)');
  const drawDiagram = () => { $('diagram').innerHTML = filterGraphic(); };
  drawDiagram();
  reduced.addEventListener('change',drawDiagram);
  if ('IntersectionObserver' in window) {
    const reveal = new IntersectionObserver(entries => {
      for (const {target,isIntersecting} of entries) if (isIntersecting) {
        reveal.unobserve(target);
        if (!reduced.matches) {
          target.classList.add('in-view');
          const clear = () => target.classList.remove('in-view');
          target.addEventListener('animationend',clear,{once:true});
          target.addEventListener('animationcancel',clear,{once:true});
        }
      }
    });
    reveal.observe(document.querySelector('.guide'));
  }
  const logo = document.createElement('a');
  logo.href = '#/';
  logo.setAttribute('aria-label','AEGIS home');
  brand.replaceWith(logo);
  logo.append(brand);
  header.append(template.querySelector('.board-links'));
  const help = $('help-menu'), guide = $('guide-dialog');
  const closeOutside = event => {
    if (!help.contains(event.target)) help.open = false;
  };
  document.addEventListener('click',closeOutside);
  document.addEventListener('focusin',closeOutside);
  help.addEventListener('keydown', event => {
    if (help.open && event.key === 'Escape') {
      help.open = false;
      $('help-toggle').focus();
    }
  });
  $('review-guide').onclick = () => {
    help.open = false;
    $('help-toggle').focus({preventScroll:true});
    guide.showModal();
  };
  $('close-guide').onclick = $('guide-done').onclick = () => guide.close();
  guide.addEventListener('click', event => {
    if (event.target !== guide) return;
    const {left,right,top,bottom} = guide.getBoundingClientRect();
    if (event.clientX < left || event.clientX > right || event.clientY < top || event.clientY > bottom) guide.close();
  });
  $('chain-result').insertAdjacentHTML('afterend',`<p id="fuji-next" hidden>
    <a href="#/dashboard/github">Continue in GitHub <svg class="icon" aria-hidden="true"><use href="#arrow-icon"/></svg></a>
    <span id="fuji-guide"></span></p>`);
  $('export').before($('accept'));
  $('accept').hidden = true;
  $('task').value = '';
  $('url').placeholder = 'https://github.com/org/repo';
  $('permission').checked = $('consent').checked = false;
  $('task').autocomplete = $('tx').autocomplete = 'off';
  const validation = document.createElement('p');
  validation.id = 'input-error';
  validation.hidden = true;
  validation.setAttribute('role','status');
  $('start-actions').before(validation);
  $('mode').addEventListener('input', () => { selection++; pendingFile = ''; });
  $('restart').onclick = () => {
    if (failure === 'expired') {
      try { sessionStorage.removeItem(key); } catch { /* Storage disabled */ }
    }
    location.reload();
  };

  function updateShell() {
    const dashboard = !!tab();
    const waiting = dashboard && (!snapshot || failure);
    $('home').hidden = dashboard;
    document.body.classList.toggle('dashboard',dashboard && !waiting);
    $('connection').hidden = !waiting;
    $('connection').querySelector('.skeleton').hidden = !!failure;
    if (failure && guide.open) guide.close();
    $('restart').hidden = !failure;
    $('restart').textContent = failure === 'expired' ? 'Start a new session' : 'Retry';
    $('connection-message').textContent = ({
      expired:'This session has ended. Start a new session to run another check.',
      busy:'All sessions are in use. Try again after an inactive session expires.',
      offline:'Cannot connect to the local AEGIS server. Check that it is running.',
    })[failure] || 'Opening dashboard…';
  }

  function route() {
    if (!['#/', '#/how', github, web3].includes(location.hash)) {
      history.replaceState(null,'','#/');
    }
    routeVersion++;
    help.open = false;
    if (guide.open) guide.close();
    transfer('');
    foregroundRun = null;
    pendingFile = '';
    const id = tab();
    document.title = id ? (id === 'github' ? 'GitHub' : 'Web3') + ' · AEGIS' : 'AEGIS · Code and Web3 review';
    updateShell();
    if (navigate) navigate(id);
    else if (id && !connecting && !failure) connect();
    if (location.hash === '#/how') {
      $('how').focus({preventScroll:true});
      $('how').scrollIntoView();
    } else {
      window.scrollTo(0,0);
      if (id && snapshot && !failure) $(id).focus({preventScroll:true});
      if (!id && routeVersion > 1) $('home-brand').focus({preventScroll:true});
    }
  }

  // Reopen the guide even when the visitor scrolled back to the hero.
  for (const link of document.querySelectorAll('a[href="#/how"]')) {
    link.addEventListener('click', event => {
      if (location.hash !== '#/how' || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
      $('how').focus({preventScroll:true});
      $('how').scrollIntoView();
    });
  }

  async function post(name, data) {
    const headers = {'Content-Type':'application/json'};
    if (token) headers['X-Aegis-Session'] = token;
    const response = await fetch('/api/' + name, {
      method:'POST', headers, body:JSON.stringify(data), mode:'same-origin', redirect:'error',
      // WebKit sends Origin: null on POST under the page's no-referrer policy.
      referrerPolicy:'same-origin',
      signal:AbortSignal.timeout(15000)
    }).catch(error => {
      if (!snapshot) { failure = 'offline'; updateShell(); }
      throw error;
    });
    if (!response.ok) {
      if (response.status === 401) failure = 'expired';
      if (response.status === 503 && name === 'session') failure = 'busy';
      if (!snapshot) failure ||= 'offline';
      if (failure) updateShell();
      throw new Error('Request failed');
    }
    return response;
  }

  // One ordered channel for polling, actions and bounded attachment responses.
  let tail = Promise.resolve();
  function ordered(task) {
    const result = tail.then(() => {
      if (failure) throw new Error('Session unavailable');
      return task();
    });
    tail = result.catch(() => {});
    return result;
  }

  function transfer(message) {
    $('transfer').textContent = message;
    $('transfer').hidden = !message;
  }

  function approved(source, key, generation) {
    const current = source?.review;
    return current?.can_export === true && source.generation === generation &&
      source.selected === key.id && source.run_id === key.run_id &&
      current.key?.id === key.id && current.key.run_id === key.run_id &&
      current.key.digest === key.digest && current.key.evidence_version === key.evidence_version;
  }

  async function download(response, version, args, key) {
    const diff = await response.blob();
    if (!diff.size || version !== routeVersion) return {ok:false,code:'stale'};
    // Export settles one generation. Check for invalidation during the transfer
    // directly here, since this task already owns the ordered channel.
    const fresh = await (await post('poll',{seq:snapshot.seq})).json();
    const source = fresh.tabs[args.tab];
    if (version !== routeVersion || fresh.seq < snapshot.seq || fresh.active || source?.code !== 'done' ||
        !approved(source,key,args.generation+1)) return {ok:false,code:'stale'};
    const anchor = document.createElement('a');
    anchor.download = 'aegis.diff';
    anchor.href = URL.createObjectURL(diff);
    document.body.append(anchor);
    anchor.click();
    anchor.remove();
    setTimeout(()=>URL.revokeObjectURL(anchor.href),30000);
    return {ok:true,code:'done',handedOff:true};
  }

  // Engine v1 mixes Russian and English operation messages. Translate the
  // status only. Keep source text, evidence and user input unchanged.
  function statusMessage(data) {
    if (!data.message || ['done','ready','idle','started'].includes(data.code)) return '';
    if (data.code === 'cancelled') return 'Check stopped.';
    // Only these fixed preview hints are safe to show alongside an existing result.
    if (data.code === 'needs_review') {
      if (data.message === 'Enter a plain question of up to 300 characters without secrets.')
        return 'Use up to 300 characters. Leave out secrets and pasted code.';
      if (data.message === 'Remove project file names from the question.')
        return 'Remove project file names from your question and preview it again.';
    }
    // Load and Run start with an empty tab. Later actions keep the findings,
    // but their terminal snapshot does not identify which action failed.
    if (data.facts?.length || data.selected || Object.keys(data.summary || {}).length ||
        !['invalid','error','unsupported','unavailable','declined','needs_review','failed'].includes(data.code)) {
      return 'Could not complete the action. Review the current result and try again.';
    }
    if (data.mode === 'solidity') return 'Check the .sol syntax and use UTF-8 encoding (up to 256 KiB).';
    if (data.mode === 'recorded') return 'Check the bundled Fuji recording.';
    if (data.mode === 'fuji') return 'Check the Fuji transaction hash and receipt.';
    if (data.code === 'unsupported') return 'No eligible source files. Choose another project.';
    if (data.mode === 'local_project') return 'Check that demo_project is available to the Engine.';
    if (data.code === 'unavailable') return 'GitHub is temporarily unavailable. Try again later.';
    if (data.code === 'declined') return 'Confirm permission to review this repository.';
    if (/превышает|превышен размер/i.test(data.message)) return 'The download exceeds the size or file limit. Choose a smaller repository.';
    if (/ZIP|архив/i.test(data.message)) return 'Could not verify the GitHub archive. Check the revision or try another repository.';
    if (data.code === 'needs_review') return 'Check the public GitHub URL and whether the revision is available.';
    return 'Could not load the project. Check your connection and try again.';
  }

  const api = {
    poll: seq => ordered(async () => {
      const state = await (await post('poll',{seq})).json();
      // The Engine can retain an earlier preview. Consent is page-local and
      // only a new explicit preview may reveal it after a navigation or edit.
      for (const [id, data] of Object.entries(state.tabs)) {
        data.message = statusMessage(data);
        if (!state.grok || id !== preview?.tab || data.run_id !== preview.run ||
            data.selected !== preview.finding || $('task').value !== preview.text) {
          data.preview = data.analysis = null;
        }
      }
      snapshot = state;
      return state;
    }),
    dispatch(action,args) {
      const version = routeVersion;
      const request = action === 'run' ? foregroundRun : null;
      const approval = action === 'export' && snapshot.tabs[args.tab].review?.key;
      if (action === 'export') transfer('Preparing approved patch…');
      if (action === 'preview') preview = null;
      if (!snapshot.grok && 'text' in args) args.text = '';
      return ordered(async () => {
        if (version !== routeVersion) return {ok:false,code:'stale'};
        if (action === 'export' && (!approval || !approved(snapshot.tabs[args.tab],approval,args.generation))) {
          return {ok:false,code:'stale'};
        }
        const response = await post('dispatch',{action,args});
        if (action === 'export') {
          const type = response.headers.get('Content-Type')?.split(';')[0].trim();
          if (type === 'application/octet-stream') return download(response,version,args,approval);
          const error = type === 'application/json' && await response.json();
          return {ok:false,code:error?.ok === false ? error.code : 'error'};
        }
        const result = await response.json();
        if (request && result.ok) request.run = result.run_id;
        if (action === 'preview' && result.ok && version === routeVersion) {
          preview = {tab:args.tab,run:snapshot.tabs[args.tab].run_id,finding:args.id,text:args.text};
        }
        return result;
      }).finally(() => {
        if (request && !request.run && request === foregroundRun) foregroundRun = null;
        if (action === 'export' && version === routeVersion) transfer('');
      });
    }
  };

  function choose(generation, send, notify, controls) {
    const input = $('sol-upload'), version = routeVersion, request = ++selection;
    pendingFile = '';
    controls();
    const current = () => version === routeVersion && request === selection &&
      $('mode').value === 'solidity' && generation === snapshot.tabs.web3.generation;
    input.value = '';
    const reject = async message => {
      rejectedGeneration = generation;
      if (snapshot.tabs.web3.filename) await send('discard',{generation});
      if (version === routeVersion && request === selection) notify(message);
    };
    input.onchange = () => {
      const file = input.files[0];
      input.value = '';
      if (!file || !current()) return;
      if (!/\.sol$/i.test(file.name) || !file.size || file.size > 256*1024) {
        reject('Choose one non-empty .sol file of at most 256 KiB.');
        return;
      }
      const reader = new FileReader();
      pendingFile = file.name;
      controls();
      reader.onload = () => {
        if (!current() || snapshot.active) return;
        // send() takes the action lock synchronously until the upload is acknowledged.
        send('choose',{name:file.name,body:reader.result.split(',')[1],generation});
      };
      reader.onerror = () => { if (current()) reject('Could not read the file. Choose it again.'); };
      reader.onloadend = () => {
        if (version !== routeVersion || selection !== request) return;
        pendingFile = '';
        controls();
      };
      reader.readAsDataURL(file);
    };
    input.click();
  }

  function validRepository(url) {
    const match = /^https:\/\/github\.com\/(?=[A-Za-z0-9-]{1,39}\/)[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*\/([\w.-]+)(?:\/tree\/([\w.-][\w./-]{0,239}?))?\/?$/.exec(url);
    if (!match) return false;
    const branch = match[2], repo = branch ? match[1] : match[1].replace(/\.git$/, '');
    if (!repo || repo.length > 100 || /^\.{1,2}$|\.git$/i.test(repo)) return false;
    return !branch || (/^\w/.test(branch) && !branch.includes('..') &&
      branch.split('/').every(part => part && !part.startsWith('.') && !/(\.lock|\.)$/.test(part)));
  }

  function inputs(id, t, setup) {
    const git = id === 'github';
    const url = $('url').value.trim(), tx = $('tx').value.trim();
    const action = git ? 'Run checks' : $('mode').value === 'solidity' ? 'Check file' : 'Check transaction';
    if ($('run').lastChild.textContent !== action) $('run').lastChild.textContent = action;
    const badUrl = git && url && !validRepository(url);
    const badTx = !git && $('mode').value === 'fuji' && tx && !/^0x[\da-fA-F]{64}$/.test(tx);
    if (!git && $('mode').value === 'solidity' && t.generation === rejectedGeneration) {
      $('run').disabled = true;
      $('filename').textContent = 'Select a valid .sol file to continue.';
    }
    if (badUrl) $('load').disabled = true;
    if (badTx) $('run').disabled = true;
    const error = badUrl ? 'Use https://github.com/owner/project or a link ending in /tree/branch.' :
      badTx ? 'Enter 0x followed by the 64 hexadecimal digits of the Fuji transaction.' : '';
    if (validation.textContent !== error) {
      validation.textContent = error;
      validation.hidden = !error;
      for (const [field,invalid] of [[$('url'),badUrl],[$('tx'),badTx]]) {
        field.setAttribute('aria-invalid',String(!!invalid));
        if (invalid) field.setAttribute('aria-describedby',validation.id);
        else field.removeAttribute('aria-describedby');
      }
    }
    if (setup && validation.previousElementSibling !== $(git?'git-fields':'chain-fields')) {
      $(git?'git-fields':'chain-fields').after(validation);
    }
    const quickStart = setup && !(git ? url : $('mode').value === 'solidity' ? t.filename : tx);
    $('local-project').classList.toggle('quick-start', git && quickStart);
    $('recorded').classList.toggle('quick-start', !git && quickStart);
  }

  // The input form and its drafts remain mounted when a check finishes.
  const results = new Map();
  let foregroundRun;
  function beginRun(id) {
    foregroundRun = setup.contains(document.activeElement) ? {id} : null;
  }
  document.addEventListener('focusin', () => { foregroundRun = null; });

  function expandInputs(expanded) {
    setup.hidden = !expanded;
    $('source-toggle').setAttribute('aria-expanded',String(expanded));
    $('source-toggle').querySelector('span').textContent = expanded ? 'Hide inputs' : 'Edit inputs';
  }
  $('source-toggle').onclick = () => {
    const result = results.get(tab());
    if (!result) return;
    result.expanded = !result.expanded;
    expandInputs(result.expanded);
  };

  function renderSource(id, t) {
    const hasResult = t.run_id && (t.facts?.length || Object.keys(t.summary || {}).length);
    $('source-bar').hidden = !hasResult;
    if (!hasResult) {
      results.delete(id);
      setup.hidden = false;
      if (foregroundRun?.run === t.run_id && t.code !== 'started') foregroundRun = null;
      return;
    }
    const fresh = results.get(id)?.run !== t.run_id;
    if (fresh) {
      const permissionNeeded = id === 'github' && t.url && !$('permission').checked;
      results.set(id,{run:t.run_id, expanded:Boolean(permissionNeeded)});
    }
    const names = {
      local_project:'Example project', github:t.url?.replace('https://github.com/',''),
      solidity:t.filename, recorded:'Recorded Fuji', fuji:'Fuji transaction'
    };
    $('source-name').textContent = names[t.mode] || (id==='github' ? 'Repository' : 'Web3');
    $('source-icon').setAttribute('href',id==='github'?'#repo-icon':'#box-icon');
    expandInputs(results.get(id).expanded);
    if (fresh && foregroundRun?.id === id && foregroundRun.run === t.run_id && tab() === id) {
      foregroundRun = null;
      if (setup.hidden && !document.hidden) {
        $('source-toggle').focus({preventScroll:true});
        window.scrollTo(0,0);
      }
    }
  }

  function revealFinding(finding) {
    const version = routeVersion, id = tab(), run = snapshot.tabs[id].run_id;
    return () => {
      if (version !== routeVersion || id !== tab() || document.hidden || failure ||
          !matchMedia('(max-width: 700px)').matches) return;
      const current = snapshot.tabs[id];
      if (current.run_id !== run || current.selected !== finding || $('evidence').hidden) return;
      $('rule').focus({preventScroll:true});
      $('back-findings').scrollIntoView({block:'start'});
    };
  }

  function renderSetup(git, initial) {
    if (initial) {
      $('start-title').textContent = git ? 'Review a repository' : 'Check Web3 activity';
      $('start-hint').textContent = git ?
        'Load a public GitHub repository. You can review the revision and file count before running checks.' :
        'Check one Solidity file or look up a transaction on the Avalanche Fuji test network.';
      $('example-title').textContent = git ? 'No repository handy?' : 'Try a recorded transaction';
      $('example-desc').textContent = git ? 'Explore a sample project offline.' : 'Check role changes without a live connection.';
    } else {
      $('example-title').textContent = git ? 'Offline example' : 'Recorded transaction';
      $('example-desc').textContent = git ? 'Running the example replaces the current project in this tab.' :
        'Playing the recording replaces the current Web3 check.';
    }
  }

  function renderReview(t, state, id) {
    const fact = t.facts?.find(item => item.id === t.selected);
    $('back-findings').hidden = !fact;
    $('open-fuji').hidden = !(id === 'github' && t.review?.can_request_fuji &&
      t.proposal && !state.tabs.web3.summary?.linkable);
    const status = $('review-state'), hint = $('review-hint');
    const actions = t.proposal ? $('recheck').parentElement : $('analysis-tools');
    if (hint.nextElementSibling !== actions) actions.before(hint);
    status.hidden = !fact;
    if (!fact) return;
    $('local').lastChild.textContent = t.proposal ? 'Replace suggestion' : 'Suggest fix';
    $('local').title = t.proposal ? 'Replace the current fix and clear its approval' : 'Propose an offline fix using a local rule';
    const r = t.review;
    const canLink = r.can_request_fuji && state.tabs.web3.summary?.linkable && !t.link;
    const label = fact.fixable === false ? 'Recommendation only' : r.can_export ? 'Approved' :
      r.can_accept ? 'Ready for review' : t.check && !t.check.passed ? 'Check failed' :
      t.proposal ? 'Proposed fix' : 'Open';
    status.textContent = label;
    status.classList.toggle('verified',!!(r.can_export || r.can_accept));
    if (fact.fixable === false || t.link_pending) return;
    if (r.can_export) hint.textContent = 'Download the approved patch. The source files stay unchanged.';
    else if (r.can_accept) hint.textContent = 'Approve the change to enable export. Your source files stay unchanged.';
    else if (t.proposal && canLink) hint.textContent = 'Choose Test with this project to include the Fuji events in your recheck.';
    else if (t.proposal) hint.textContent = 'Review the proposed change, then run Recheck to test it.';
    else if (state.grok) hint.textContent = 'Suggest a fix with a local rule or preview the fields for Grok.';
    else if (t.mode === 'local_project' && fact.rule === 'LOG-DATA') {
      hint.textContent = 'The example logs an email address. Suggest a fix to see how a local rule masks it before logging.';
    } else hint.textContent = 'Suggest a fix with a local rule, then inspect and test the change.';
  }

  function renderFuji(t) {
    const list = $('chain-result').querySelector('.fuji-events');
    if (!list || list.querySelector('.event-explanation')) return;
    const {rows, alerts} = t.summary;
    const explanations = [];
    for (const row of rows) {
      if (row.event !== 'RoleGranted') continue;
      if (Number.isInteger(row.revoked_by)) explanations.push(`Event #${row.revoked_by} revoked grant #${row.index}.`);
      else if (alerts.includes(row.index) && row.at_block && row.at_head) {
        explanations.push(`Grant #${row.index} was active at both checked blocks.`);
      }
    }
    if (!explanations.length) return;
    const note = document.createElement('div');
    note.className = 'event-explanation';
    note.textContent = explanations.join(' ');
    list.querySelector('h2').after(note);
  }

  function render(state, id, view) {
    const t = state.tabs[id];
    $('empty').classList.toggle('failed',view.phase === 'error');
    $('source-inputs').setAttribute('aria-label',id === 'github' ? 'GitHub review' : 'Web3 review');
    renderSetup(id === 'github',view.setup);
    renderSource(id,t);
    if (view.phase === 'loaded') $('empty-message').textContent = 'Choose Run checks to review the loaded revision.';
    if (view.phase === 'empty') {
      const source = t.branch ? 'Branch ' + t.branch : 'This revision';
      $('empty-message').textContent = source + ' has no eligible source files. Paste a /tree/branch link or choose Run example project.';
    }
    if (!$('source-bar').hidden && !view.warning && !t.message && !state.active &&
        !['empty','unread'].includes(view.phase)) {
      $('status').textContent = t.facts?.length ? 'Review findings' : 'Check complete';
    }
    renderReview(t,state,id);
    if(id === 'web3') renderFuji(t);
    const result = id === 'web3' && !!t.summary?.linkable;
    document.body.classList.toggle('fuji-result',result && !t.facts?.length);
    $('fuji-next').hidden = !result;
    const project = state.tabs.github;
    $('fuji-guide').textContent = project.review?.can_request_fuji && project.proposal ?
      'Choose Test with this project to check your proposed fix against these events.' :
      'In the example project, select ALERT-PATH, choose Suggest fix, then Test with this project.';
    $('accept').hidden = !t.proposal || !t.review?.can_accept;
    $('export').hidden = !t.review?.can_export;
    const label = document.querySelector('.task-label');
    label.firstChild.textContent = state.grok ? 'Grok task' : 'Notes';
    $('task').placeholder = state.grok ? 'Describe what to check before previewing the request' :
      'Tab notes · cleared on refresh';
    updateShell();
  }

  async function connect() {
    connecting = true;
    try {
      if (!token) {
        const session = await (await post('session',{})).json();
        token = session.token;
        try { sessionStorage.setItem(key,token); } catch { /* Storage disabled */ }
      }
      if (tab()) {
        navigate = startBoard(api,{
          tab, go, choose, inputs, render, beginRun, revealFinding,
          readingFile:()=>pendingFile, invalidatePreview:()=>{preview=null;},
          visible:()=>!!tab() && !document.hidden && !failure
        });
      }
    } catch {
      failure ||= 'offline';
      updateShell();
    } finally {
      connecting = false;
    }
  }

  history.scrollRestoration = 'manual';
  window.addEventListener('hashchange',route);
  route();
})();

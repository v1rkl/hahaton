'use strict';

(() => {
  const $ = id => document.getElementById(id);
  const github = '#/dashboard/github', web3 = '#/dashboard/web3';
  const tab = () => location.hash === github ? 'github' : location.hash === web3 ? 'web3' : null;
  const go = id => { location.hash = id === 'github' ? github : web3; };
  const key = 'aegis.session';
  let token, routeVersion = 0, navigate, connecting = false, failure = '';
  let snapshot, preview, announcement, selection = 0, pendingFile = '';
  try { token = sessionStorage.getItem(key); } catch { /* In-memory session only */ }

  // Set up the web controls once. Only the native shell has a reviewer window.
  const header = document.querySelector('header');
  const brand = header.querySelector('.brand');
  $('home-brand').prepend(brand.querySelector('svg').cloneNode(true));
  $('diagram').innerHTML = filterGraphic();
  const logo = document.createElement('a');
  logo.href = '#/';
  logo.setAttribute('aria-label','AEGIS home');
  brand.replaceWith(logo);
  logo.append(brand);
  header.insertAdjacentHTML('beforeend',`<div class="board-links">
    <a id="home-link" href="#/"><svg class="icon" aria-hidden="true"><use href="#arrow-icon"/></svg>Home</a>
    <a href="#/how">How it works</a></div>`);
  $('chain-result').insertAdjacentHTML('afterend',`<p id="fuji-next" hidden>
    <a href="#/dashboard/github">Continue in GitHub →</a>
    <span id="fuji-guide"></span></p>`);
  $('export').before($('accept'));
  $('accept').hidden = true;
  $('task').value = '';
  $('permission').checked = $('consent').checked = false;
  $('task').autocomplete = $('tx').autocomplete = 'off';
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

  async function post(name, data) {
    const headers = {'Content-Type':'application/json'};
    if (token) headers['X-Aegis-Session'] = token;
    const response = await fetch('/api/' + name, {
      method:'POST', headers, body:JSON.stringify(data), mode:'same-origin', redirect:'error',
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

  function transfer(message, done = false) {
    clearTimeout(announcement);
    announcement = null;
    $('transfer').textContent = message;
    $('transfer').hidden = !message;
    if (done) announcement = setTimeout(()=>transfer(''),3200);
  }

  async function download(response, version) {
    const diff = await response.blob();
    if (!diff.size || version !== routeVersion) return {ok:false,code:'stale'};
    const anchor = document.createElement('a');
    anchor.download = 'aegis.diff';
    anchor.href = URL.createObjectURL(diff);
    document.body.append(anchor);
    anchor.click();
    anchor.remove();
    setTimeout(()=>URL.revokeObjectURL(anchor.href),30000);
    transfer('Patch sent to your browser for download.',true);
    return {ok:true,code:'done'};
  }

  // Engine v1 mixes Russian and English operation messages. Translate the
  // status only. Keep source text, evidence and user input unchanged.
  function statusMessage(data) {
    if (!/[А-Яа-яЁё]/.test(data.message)) return data.message;
    if (data.code === 'cancelled') return 'Check stopped.';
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
      if (action === 'export') transfer('Preparing approved patch…');
      if (action === 'preview') preview = null;
      if (!snapshot.grok && 'text' in args) args.text = '';
      return ordered(async () => {
        if (version !== routeVersion) return {ok:false,code:'stale'};
        const response = await post('dispatch',{action,args});
        if (action === 'export' && response.headers.get('Content-Type')?.startsWith('application/octet-stream')) {
          return await download(response,version);
        }
        const result = await response.json();
        if (action === 'preview' && result.ok && version === routeVersion) {
          preview = {tab:args.tab,run:snapshot.tabs[args.tab].run_id,finding:args.id,text:args.text};
        }
        return result;
      }).finally(() => { if (action === 'export' && !announcement) transfer(''); });
    }
  };

  function choose(generation, send, notify, controls) {
    const input = $('sol-upload'), version = routeVersion, request = ++selection;
    pendingFile = '';
    controls();
    const current = () => version === routeVersion && request === selection &&
      $('mode').value === 'solidity' && generation === snapshot.tabs.web3.generation;
    input.value = '';
    input.onchange = () => {
      const file = input.files[0];
      input.value = '';
      if (!file || !current()) return;
      if (!/\.sol$/i.test(file.name) || !file.size || file.size > 256*1024) {
        notify('Choose one non-empty .sol file of at most 256 KiB.');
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
      reader.onerror = () => { if (current()) notify('Could not read the file. Choose it again.'); };
      reader.onloadend = () => {
        if (version !== routeVersion || selection !== request) return;
        pendingFile = '';
        controls();
      };
      reader.readAsDataURL(file);
    };
    input.click();
  }

  function inputs(id, t, setup) {
    const git = id === 'github';
    const url = $('url').value.trim(), tx = $('tx').value.trim();
    const badUrl = url && !/^https:\/\/github\.com\/[a-zA-Z\d](?:[a-zA-Z\d-]{0,37}[a-zA-Z\d])?\/(?!\.{1,2}\/?$)[\w.-]{1,100}\/?$/.test(url);
    const badTx = tx && !/^0x[\da-fA-F]{64}$/.test(tx);
    if (git && badUrl) {
      $('load').disabled = true;
      $('input-warning').hidden = false;
      $('input-warning').textContent = 'Enter a repository URL like https://github.com/owner/project.';
    } else if (!git && $('mode').value === 'fuji' && badTx) {
      $('run').disabled = true;
      $('input-warning').hidden = false;
      $('input-warning').textContent = 'Enter 0x followed by the 64 hexadecimal digits of the Fuji transaction.';
    }
    const quickStart = setup && !(git ? url : $('mode').value === 'solidity' ? t.filename : tx);
    $('local-project').classList.toggle('quick-start', git && quickStart);
    $('recorded').classList.toggle('quick-start', !git && quickStart);
  }

  function render(state, id, view) {
    const t = state.tabs[id];
    const result = id === 'web3' && !!t.summary?.linkable;
    document.body.classList.toggle('fuji-result',result && !t.facts?.length);
    $('fuji-next').hidden = !result;
    const project = state.tabs.github;
    $('fuji-guide').textContent = project.review?.can_request_fuji && project.proposal ?
      'Choose Test with this project to check your proposed fix against these events.' :
      'In Local project, select ALERT-PATH, choose Local rule, then Test with this project.';
    $('accept').hidden = !t.proposal || !t.review?.can_accept;
    $('export').hidden = !t.review?.can_export;
    const label = document.querySelector('.task-label');
    label.firstChild.textContent = state.grok ? 'Grok task' : 'Notes';
    $('task').placeholder = state.grok ? 'Describe what to check before previewing the request' :
      'Tab notes · cleared on refresh';
    if (view.setup) {
      $('start-hint').textContent = id === 'github' ?
        'Load a public GitHub repository, then choose Run. To try the bundled example offline, choose Local project. No URL required.' :
        'Choose a Solidity file or enter a Fuji transaction hash, then choose Run. To try an offline example, choose Run recorded Fuji.';
    }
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
          tab, go, choose, inputs, render, readingFile:()=>pendingFile, invalidatePreview:()=>{preview=null;},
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

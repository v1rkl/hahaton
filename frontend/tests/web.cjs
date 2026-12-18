'use strict';

// Run with Node 22, Playwright and the combined Python checkout. No service keys needed.
const test = require('node:test');
const assert = require('node:assert/strict');
const { spawn } = require('node:child_process');
const { createHash } = require('node:crypto');
const { once } = require('node:events');
const { createInterface } = require('node:readline');
const { readFile } = require('node:fs/promises');
const { resolve } = require('node:path');
const { chromium } = require('playwright');

async function startServer(t) {
  const server = spawn(process.env.PYTHON || 'python3', ['-m', 'frontend.web', '--port', '0'], {
    cwd: resolve(__dirname, '../..'),
    env: { ...process.env, PYTHONUNBUFFERED: '1', XAI_API_KEY: '', MAZED_API_KEY: '' },
    stdio: ['ignore', 'pipe', 'inherit'],
  });
  t.after(() => server.kill());
  const lines = createInterface({input: server.stdout});
  const [url] = await Promise.race([
    once(lines, 'line', { signal: AbortSignal.timeout(15000) }),
    once(server, 'exit').then(([code]) => { throw Error('Server exited with code ' + code); }),
  ]);
  assert.match(url, /^http:\/\/127\.0\.0\.1:\d+\/?$/);
  return new URL(url).href;
}

async function dashboard(page, name) {
  await page.waitForURL('**/#/dashboard/' + name);
  await page.locator('#' + name + '[aria-pressed=true]').waitFor();
  const action = page.locator(name === 'github' ? '#local-project:enabled' : '#recorded:enabled');
  await action.waitFor({state: 'attached'});
  if (!await action.isVisible()) await disclosure(page, false);
  for (const id of ['demo', 'mic', 'share', 'invite', 'preview']) {
    assert.equal(await page.locator('#' + id).isVisible(), false, id);
  }
}

async function disclosure(page, expanded) {
  const toggle = page.locator('#source-toggle');
  await toggle.waitFor();
  assert.equal(await toggle.getAttribute('aria-controls'), 'source-inputs');
  assert.equal(await toggle.getAttribute('aria-expanded'), String(expanded));
  assert.equal(await page.isVisible('#source-inputs'), expanded);
  assert.match(await toggle.innerText(), expanded ? /Hide inputs/ : /Edit inputs/);
}

async function fits(page) {
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - innerWidth);
  assert.ok(overflow <= 1, 'Page overflows by ' + overflow + 'px at ' + page.viewportSize().width);
}

async function separateExample(page, action) {
  assert.ok(await page.isVisible('#example ' + action));
  assert.ok(await page.isVisible('#example-title'));
  const run = await page.locator('#run').boundingBox();
  const example = await page.locator('#example').boundingBox();
  assert.ok(example.y >= run.y + run.height, 'Offline example must follow the project action');
  await fits(page);
}

async function choose(page, file) {
  const [picker] = await Promise.all([page.waitForEvent('filechooser'), page.click('#choose')]);
  assert.equal(await picker.element().getAttribute('id'), 'sol-upload');
  await picker.setFiles(file);
}

async function holdNext(page, endpoint) {
  const gate = Promise.withResolvers();
  const match = '**/api/' + endpoint;
  await page.route(match, async route => {
    await gate.promise;
    await route.fallback();
  }, {times: 1});
  return {received: page.waitForRequest(match), release: gate.resolve};
}

test('local dashboard with the real Engine', async t => {
  const url = await startServer(t);
  const browser = await chromium.launch({executablePath: process.env.CHROMIUM_PATH});
  t.after(() => browser.close());

  function scenario(title, width, check) {
    return t.test(title, async child => {
      const page = await browser.newPage({
        viewport: {width, height: 844}, isMobile: width < 500, hasTouch: width < 500,
        reducedMotion: width < 800 ? 'reduce' : 'no-preference',
      });
      page.setDefaultTimeout(10000);
      child.after(() => page.close());
      const errors = [], actions = [];
      page.on('pageerror', err => errors.push(err.message));
      page.on('console', msg => {
        if (msg.type() !== 'error') return;
        if (/^Failed to load resource:.*\b(401|503)\b/.test(msg.text()) &&
            /\/api\/(session|poll)$/.test(msg.location().url)) return;
        errors.push(msg.text());
      });
      await page.route('**/*', route => {
        const request = route.request();
        if (!request.url().startsWith(url)) {
          errors.push('Unexpected request outside the local server');
          return route.abort();
        }
        if (request.url() === url + 'api/dispatch') {
          const {action, args} = request.postDataJSON();
          actions.push({action, args});
          if (['load', 'analyze', 'dictate', 'invite'].includes(action) || args.provider === 'grok' ||
              (action === 'run' && !['local_project', 'recorded', 'solidity'].includes(args.mode))) {
            errors.push('Unexpected service action ' + action);
            return route.abort();
          }
        }
        return route.continue();
      });
      await check(page, actions);
      assert.deepEqual(errors, []);
    });
  }

  await scenario('keyboard, history and independent drafts', 760, async (page, actions) => {
    const response = await page.goto(url);
    const policy = response.headers()['content-security-policy'];
    assert.match(policy, /script-src 'self'/);
    assert.doesNotMatch(policy, /unsafe-eval|unsafe-inline/);
    await page.waitForSelector('#diagram svg');
    assert.equal(await page.locator('#diagram animateMotion').count(), 0);
    await fits(page);
    for (let i = 0; i < 15 && !await page.locator('#open-dashboard:focus').count(); i++) {
      await page.keyboard.press('Tab');
    }
    assert.equal(await page.locator('#open-dashboard:focus').count(), 1);
    await page.keyboard.press('Enter');
    await dashboard(page, 'github');
    await page.fill('#url', 'https://github.com/incomplete');
    assert.ok(await page.isVisible('#input-error'));
    assert.equal(await page.getAttribute('#url','aria-describedby'),'input-error');
    assert.equal(await page.getAttribute('#url','aria-invalid'),'true');
    await page.fill('#url', 'https://github.com/v1rkl/hahaton');
    assert.ok(await page.isHidden('#input-error'));
    assert.equal(await page.getAttribute('#url','aria-invalid'),'false');
    assert.ok(await page.isDisabled('#load'));
    await page.check('#permission');
    assert.ok(await page.isEnabled('#load'));
    await page.locator('#task').pressSequentially('Check logs');
    await page.press('#web3', 'Enter');
    await dashboard(page, 'web3');
    assert.equal(await page.inputValue('#task'), '');
    await page.fill('#task', 'Check events');
    await page.goBack();
    await dashboard(page, 'github');
    assert.equal(await page.inputValue('#task'), 'Check logs');
    assert.ok(await page.isChecked('#permission'));
    await page.goForward();
    await dashboard(page, 'web3');
    assert.equal(await page.inputValue('#task'), 'Check events');
    await page.click('#home-link');
    await page.waitForURL(url + '#/');
    await page.click('#home-how');
    await page.waitForURL(url + '#/how');
    await page.waitForFunction(() => document.getElementById('how').getBoundingClientRect().top < innerHeight);
    await page.click('#home-github');
    await dashboard(page, 'github');
    await fits(page);
    await page.reload();
    await dashboard(page, 'github');
    assert.equal(await page.inputValue('#task'), '');
    assert.equal(await page.isChecked('#permission'), false);
    assert.ok(actions.every(({action}) => action === 'switch'), 'Navigation or edits triggered work');
  });

  await scenario('loaded repository, zero reads, permission on refresh and cancellation', 1024, async page => {
    // Keep this synthetic session offline. A successful check may report zero reads.
    const github = {mode: 'github', run_id: 'a', rev: 'abc', url: 'https://github.com/example/project',
      file_count: 1, code: 'ready', facts: [], summary: {}};
    await page.route('**/api/session', route => route.fulfill({json: {token: 'stub'}}));
    await page.route('**/api/poll', route => route.fulfill({json: {
      role: 'owner', seq: 1, events: [], review: {}, tabs: {github, web3: {}},
    }}));
    await page.goto(url + '#/dashboard/github');
    await dashboard(page, 'github');
    assert.ok(await page.isHidden('#source-toggle'));
    await page.check('#permission');
    assert.ok(await page.isEnabled('#run'));
    await separateExample(page, '#local-project');
    Object.assign(github, {code: 'done', summary: {read: 0}});
    await disclosure(page, false);
    assert.equal(await page.innerText('#status'), 'No files checked');
    github.file_count = 0;
    await page.locator('#status', {hasText: 'No source files'}).waitFor();
    github.file_count = 1;
    github.code = 'error';
    await page.waitForSelector('#status.warn');
    await disclosure(page, false);
    github.code = 'done';
    await page.reload();
    await disclosure(page, true);
    assert.ok(!await page.isChecked('#permission'));
    assert.ok(await page.isDisabled('#run'));
    await page.setViewportSize({width: 320, height: 560});
    await separateExample(page, '#local-project');
    await page.fill('#url', 'https://github.com/example/replacement');
    assert.match(await page.innerText('#source-name'), /example\/project/);
    await page.fill('#url', github.url);
    await page.check('#permission');
    await page.click('#source-toggle');
    await disclosure(page, false);
    Object.assign(github, {run_id: 'b', code: 'cancelled', summary: {}});
    await page.waitForSelector('#status.warn');
    assert.ok(await page.isHidden('#source-toggle'));
    assert.ok(await page.isVisible('#run'));
  });

  await scenario('project, approved patch, recorded Fuji and linked decisions', 1440, async (page, actions) => {
    await page.goto(url);
    await page.click('#open-dashboard');
    await dashboard(page, 'github');
    const pending = await holdNext(page, 'dispatch');
    await page.dblclick('#local-project');
    await pending.received;
    assert.ok(await page.isDisabled('#local-project'));
    await page.click('#web3');
    await page.waitForURL('**/#/dashboard/web3');
    pending.release();
    await dashboard(page, 'web3');
    assert.ok(await page.isVisible('#web3:focus'));
    await page.click('#github');
    await dashboard(page, 'github');
    await page.waitForSelector('#findings button:nth-child(4)');
    await disclosure(page, false);
    assert.ok(await page.isVisible('#github:focus'));
    assert.deepEqual((await page.locator('#findings b').allTextContents()).sort(),
      ['ALERT-PATH', 'CONFIG', 'LOG-DATA', 'LOG-SAMPLE']);
    await page.locator('#findings button', {hasText: 'LOG-DATA'}).click();
    await page.locator('#path', {hasText: 'demo_project/alerts.py:7'}).waitFor();
    assert.ok(await page.isVisible('#findings button:focus'));
    assert.match(await page.innerText('#evidence #review-hint'), /suggest.*fix/i);
    await page.click('#local');
    await page.locator('#diff', {hasText: '[REDACTED]'}).waitFor();
    assert.ok(await page.isDisabled('#accept'));
    assert.ok(await page.isDisabled('#export'));
    await page.click('#recheck');
    await page.waitForSelector('#accept:enabled');
    assert.match(await page.innerText('#review-hint'), /approv/i);
    assert.ok(await page.isDisabled('#export'));
    await page.click('#accept');
    await page.locator('#review-hint', {hasText: /approved patch/i}).waitFor();
    let downloads = 0;
    page.on('download', () => downloads++);
    const delayed = await holdNext(page, 'dispatch');
    await page.click('#export');
    await delayed.received;
    assert.match(await page.innerText('#transfer'), /Preparing/);
    assert.ok(await page.isDisabled('#export'));
    await page.click('#web3');
    await page.waitForURL('**/#/dashboard/web3');
    delayed.release();
    await dashboard(page, 'web3');
    await page.click('#github');
    await dashboard(page, 'github');
    assert.equal(downloads, 0, 'Discard the download after navigating away');
    const [download] = await Promise.all([page.waitForEvent('download'), page.click('#export')]);
    assert.equal(downloads, 1);
    assert.equal(download.suggestedFilename(), 'aegis.diff');
    const patch = await readFile(await download.path(), 'utf8');
    assert.match(patch, /^--- a\/demo_project\/alerts\.py\n\+\+\+ b\/demo_project\/alerts\.py\n@@/);
    assert.match(patch, /- +logger\.info\(email\)\n\+ +logger\.info\("\[REDACTED\]"\)/);
    await page.waitForSelector('#export:enabled');
    await page.locator('#findings button', {hasText: 'ALERT-PATH'}).click();
    await page.locator('#rule', {hasText: 'ALERT-PATH'}).waitFor();
    assert.ok(await page.isHidden('#export'));
    await page.click('#local');
    await page.locator('#diff', {hasText: 'subject.role'}).waitFor();
    await page.click('#home-link');
    await page.click('#home-web3');
    await dashboard(page, 'web3');
    await page.click('#recorded');
    await page.waitForSelector('.fuji-events p:nth-of-type(3)');
    await disclosure(page, false);
    assert.match(await page.innerText('#source-name'), /Recorded Fuji/);
    assert.deepEqual(await page.locator('.fuji-events strong').allTextContents(), ['No alert', 'Notify', 'No alert']);
    assert.match(await page.innerText('.event-explanation'), /#20.*#10/);
    await page.click('.fuji-events summary');
    assert.match(await page.innerText('.fuji-events'), /#19 RoleGranted .* · block yes · head/);
    await fits(page);
    await page.click('#fuji-next a');
    await dashboard(page, 'github');
    await page.click('#link');
    await page.locator('#test-report', {hasText: '5/7 → 7/7'}).waitFor();
    assert.deepEqual(await page.locator('#decisions small').allTextContents(), ['#10', '#19', '#20']);
    const scores = await page.locator('#decisions tbody tr').evaluateAll(rows =>
      rows.map(row => [...row.cells].slice(1).map(cell => cell.textContent).join('')));
    assert.deepEqual(scores, ['1000000', '1100010', '1100010']);
    await page.click('#accept');
    await page.waitForSelector('#export:enabled');
    await page.reload();
    await dashboard(page, 'github');
    await page.waitForSelector('#export:enabled');
    assert.match(await page.innerText('#test-report'), /5\/7 → 7\/7/);
    await page.setViewportSize({width: 375, height: 812});
    await fits(page);
    await page.click('#web3');
    await dashboard(page, 'web3');
    await fits(page);
    await page.click('#source-toggle');
    await page.selectOption('#mode', 'fuji');
    assert.match(await page.innerText('#source-name'), /Recorded Fuji/);
    await separateExample(page, '#recorded');
    await page.click('#recorded');
    await dashboard(page, 'web3');
    await page.waitForSelector('.fuji-events p:nth-of-type(3)');
    await disclosure(page, false);
    await page.click('#github');
    await dashboard(page, 'github');
    assert.ok(await page.isDisabled('#export'));
    assert.equal(await page.innerText('#test-report'), '');
    assert.deepEqual(actions.filter(x => x.action === 'run').map(x => x.args.mode),
      ['local_project', 'recorded', 'recorded']);
  });

  await scenario('mobile focus follows explicit actions on the current route', 375, async (page, actions) => {
    await page.goto(url + '#/dashboard/github');
    await dashboard(page, 'github');
    const run = await holdNext(page, 'dispatch');
    await page.press('#local-project', 'Enter');
    await run.received;
    await page.focus('#github');
    await page.keyboard.press('Tab');
    assert.ok(await page.isVisible('#web3:focus'));
    run.release();
    await disclosure(page, false);
    assert.ok(await page.isVisible('#web3:focus'));
    await page.press('#source-toggle', 'Enter');
    await disclosure(page, true);
    await page.fill('#url', 'https://github.com/example/other');
    await page.click('#web3');
    await page.click('#github');
    await disclosure(page, true);
    assert.match(await page.innerText('#source-name'), /Example project/);
    assert.equal(await page.inputValue('#url'), 'https://github.com/example/other');
    const rerun = await holdNext(page, 'dispatch');
    await page.click('#local-project');
    await rerun.received;
    await page.click('#web3');
    await page.click('#github');
    await page.waitForSelector('#github:focus');
    rerun.release();
    await page.waitForSelector('#source-toggle[aria-expanded=false]');
    assert.ok(await page.isVisible('#github:focus'));
    const selected = page.locator('#findings button[aria-pressed=true]');
    const other = page.locator('#findings button[aria-pressed=false]').first();
    for (const row of [selected, other]) {
      const rule = await row.locator('b').innerText();
      await row.tap();
      await page.waitForSelector('#rule:focus');
      assert.equal(await page.innerText('#rule'), rule);
      await page.tap('#back-findings');
      assert.ok(await selected.evaluate(el => el === document.activeElement));
    }
    assert.equal(actions.filter(x => x.action === 'select').length, 1);
    const delayed = await holdNext(page, 'dispatch');
    const rule = await other.locator('b').innerText();
    await other.tap();
    await delayed.received;
    await page.click('#web3');
    await page.click('#github');
    await page.waitForSelector('#github:focus');
    delayed.release();
    await page.locator('#rule', {hasText: rule}).waitFor();
    await page.waitForResponse('**/api/poll');
    assert.ok(await page.isVisible('#github:focus'));
    assert.equal(await page.evaluate(() => scrollY), 0);
    await fits(page);
  });

  await scenario('slow deep link, mobile upload and stale file read', 375, async (page, actions) => {
    const firstPoll = await holdNext(page, 'poll');
    await page.goto(url + '#/dashboard/web3');
    await firstPoll.received;
    await page.goto(url + '#/dashboard/github');
    firstPoll.release();
    await dashboard(page, 'github');
    await page.click('#web3');
    await dashboard(page, 'web3');
    await page.reload();
    await dashboard(page, 'web3');
    await page.click('#home-link');
    await page.waitForSelector('#open-dashboard');
    await fits(page);
    await page.click('#home-web3');
    await dashboard(page, 'web3');
    await fits(page);
    await page.selectOption('#mode', 'fuji');
    await page.fill('#tx', '0x123');
    assert.ok(await page.isDisabled('#run'));
    assert.ok(await page.isVisible('#input-error'));
    assert.equal(await page.getAttribute('#tx','aria-invalid'),'true');
    await page.fill('#tx', '0x' + 'a'.repeat(64));
    assert.ok(await page.isHidden('#input-error'));
    assert.ok(await page.isEnabled('#run'));
    await page.selectOption('#mode', 'solidity');
    const file = {
      name: 'Box.sol', mimeType: 'text/plain',
      buffer: Buffer.from('contract Box { function change() external {} }'),
    };
    await choose(page, {...file, buffer: Buffer.alloc(256 * 1024 + 1)});
    await page.locator('#notice', {hasText: '256 KiB'}).waitFor();
    // Let navigation finish before the browser delivers this file.
    await page.evaluate(() => {
      const read = FileReader.prototype.readAsDataURL;
      FileReader.prototype.readAsDataURL = function(file) {
        FileReader.prototype.readAsDataURL = read;
        window.finishRead = () => new Promise(resolve => {
          this.addEventListener('loadend', () => resolve(), {once: true});
          read.call(this, file);
        });
      };
    });
    await choose(page, file);
    await page.waitForFunction(() => !!window.finishRead);
    await page.click('#github');
    await dashboard(page, 'github');
    await page.click('#web3');
    await dashboard(page, 'web3');
    await page.evaluate(() => window.finishRead());
    await page.waitForResponse('**/api/poll');
    assert.ok(await page.isDisabled('#run'));
    assert.ok(actions.every(x => x.action === 'switch'));
    await choose(page, file);
    await page.locator('#filename', {hasText: 'Box.sol'}).waitFor();
    assert.ok(await page.isHidden('#source-toggle'));
    await page.press('#run:enabled', 'Enter');
    await page.locator('#findings', {hasText: 'SOL-AUDIT'}).waitFor();
    await disclosure(page, false);
    assert.ok(await page.isVisible('#source-toggle:focus'));
    assert.match(await page.innerText('#path'), /Box\.sol:1/);
    assert.equal(await page.getAttribute('#revision', 'title'), createHash('sha256').update(file.buffer).digest('hex'));
    assert.ok(await page.isHidden('#local'));
    await fits(page);
  });

  await scenario('previous Grok previews never restore consent or a missing task', 1000, async page => {
    let enabled = true, previewText;
    // Simulate a configured provider retaining an old preview. No model calls.
    await page.route('**/api/poll', async route => {
      const state = await (await route.fetch()).json();
      state.grok = enabled;
      if (previewText) state.tabs.github.preview = {safe_payload: {text:previewText}};
      await route.fulfill({json:state});
    });
    await page.route('**/api/dispatch', async route => {
      const {action,args} = route.request().postDataJSON();
      if (action !== 'preview') return route.fallback();
      previewText = args.text;
      await route.fulfill({json:{ok:true, code:'done'}});
    });
    await page.goto(url + '#/dashboard/github');
    await page.click('#local-project');
    await page.click('#source-toggle');
    await page.fill('#task','Check alerts');
    await page.click('#preview');
    await page.check('#consent');
    assert.ok(await page.isEnabled('#analyze'));
    await page.fill('#url','https://github.com/v1rkl/hahaton');
    assert.ok(await page.isHidden('#consent-pane'));
    await page.fill('#url','');
    await page.click('#preview');
    await page.check('#consent');
    await page.check('#permission');
    assert.ok(await page.isHidden('#consent-pane'));
    assert.ok(await page.isDisabled('#analyze'));
    await page.click('#preview');
    await page.check('#consent');
    await page.click('#web3');
    await page.click('#github');
    await page.waitForSelector('#preview:enabled');
    assert.ok(await page.isHidden('#consent-pane'));
    await page.click('#preview');
    await page.waitForSelector('#consent');
    assert.ok(!await page.isChecked('#consent'));
    await page.check('#consent');
    await page.fill('#task','Edited');
    assert.ok(await page.isHidden('#consent-pane'));
    assert.ok(await page.isDisabled('#analyze'));
    await page.click('#preview');
    await page.locator('#safe',{hasText:'Edited'}).waitFor();
    await page.reload();
    await page.click('#source-toggle');
    await page.waitForSelector('#preview:enabled');
    assert.equal(await page.inputValue('#task'),'');
    assert.ok(await page.isHidden('#consent-pane'));
    enabled = false;
    await page.waitForSelector('#preview',{state:'hidden'});
  });

  await scenario('only the latest file wins and malformed Solidity gets useful guidance', 900, async (page, actions) => {
    await page.goto(url + '#/dashboard/web3');
    await dashboard(page, 'web3');
    const file = name => ({name, mimeType:'text/plain', buffer:Buffer.from('contract Broken {')});
    await choose(page, {...file('Existing.sol'),buffer:Buffer.from('contract Existing {}')});
    await page.waitForSelector('#run:enabled');
    for (const first of [0,1]) {
      await page.evaluate(() => {
        const read = FileReader.prototype.readAsDataURL;
        window.reads = [];
        FileReader.prototype.readAsDataURL = function(file) {
          window.reads.push(() => new Promise(resolve => {
            this.addEventListener('loadend', () => resolve(), {once:true});
            read.call(this, file);
          }));
          if (window.reads.length === 2) FileReader.prototype.readAsDataURL = read;
        };
      });
      await choose(page, file('Old.sol'));
      const current = 'New' + first + '.sol';
      await choose(page, file(current));
      await page.waitForFunction(() => window.reads.length === 2);
      assert.ok(await page.isDisabled('#run'), 'Do not run a previous file while reading a replacement');
      assert.ok(await page.isEnabled('#choose'));
      const upload = await holdNext(page, 'dispatch');
      await page.evaluate(i => window.reads[i](), first);
      assert.ok(await page.isDisabled('#run'));
      await page.evaluate(i => window.reads[1-i](), first);
      await upload.received;
      assert.ok(await page.isDisabled('#run'), 'Wait for the upload to be acknowledged');
      upload.release();
      await page.locator('#filename', {hasText:current}).waitFor();
      await page.waitForSelector('#run:enabled');
    }
    assert.deepEqual(actions.filter(x => x.action === 'choose').map(x => x.args.name),
      ['Existing.sol','New0.sol','New1.sol']);
    await page.click('#run');
    await page.locator('#status.warn').waitFor();
    assert.match(await page.innerText('#status'),/syntax.*UTF-8/);
    assert.ok(await page.isVisible('#choose'));
    assert.ok(await page.isHidden('#source-toggle'));
  });

  await scenario('retry, stale Stop and explicit session recovery', 1024, async (page, actions) => {
    await page.route('**/api/session', route => route.fulfill({status: 503, json: {}}), {times: 1});
    await page.goto(url + '#/dashboard/github');
    await page.click('#restart');
    await dashboard(page, 'github');
    // A click queued behind a slow poll must not start work after leaving its route.
    const pending = await holdNext(page, 'poll');
    await pending.received;
    await page.click('#local-project');
    await page.click('#web3');
    await page.waitForURL('**/#/dashboard/web3');
    pending.release();
    await dashboard(page, 'web3');
    await page.click('#github');
    await dashboard(page, 'github');
    assert.ok(!actions.some(x => x.action === 'run'));
    await page.click('#local-project');
    await page.waitForSelector('#findings button:nth-child(4)');
    // Supply an obsolete busy snapshot until Stop. The real server must stay idle.
    await page.route('**/api/poll', async route => {
      if (actions.some(x => x.action === 'cancel')) return route.fallback();
      const state = await (await route.fetch()).json();
      state.active = {tab: 'github', action: 'run', run_id: state.tabs.github.run_id, operation: 123};
      await route.fulfill({json: state});
    });
    await page.click('#stop');
    await page.waitForSelector('#stop', {state: 'hidden'});
    assert.equal(actions.find(x => x.action === 'cancel').args.operation, 123);
    await page.route('**/api/poll', route => route.fallback({
      headers: {...route.request().headers(), 'x-aegis-session': 'expired'},
    }), {times: 1});
    await page.waitForSelector('#restart');
    assert.ok(await page.isHidden('#findings'));
    await page.click('#restart');
    await dashboard(page, 'github');
    assert.equal(await page.locator('#findings button').count(), 0);
  });
});

# AEGIS review dashboard

Use AEGIS in a browser or desktop window to review GitHub findings, Web3 evidence and proposed patches. Both use the Python Engine and the same HTML, CSS and JavaScript. No JavaScript build is required.

## Open the website

From the combined project root with Python 3.12 and an active virtual environment, run

```bash
python -m pip install -r frontend/requirements.txt -r backend/requirements.txt
python -m frontend.web
```

If you have only `feat/dashboard`, you can run against the tested Engine revision in a separate directory without merging branches. From the repository root in an active Python 3.12 environment, run

```bash
git clone --no-checkout https://github.com/v1rkl/hahaton.git ../aegis-engine
git -C ../aegis-engine checkout --detach 02d6a7de03a0345713112ab893050fa3753f616e
python -m pip install -r frontend/requirements.txt -r ../aegis-engine/backend/requirements.txt
export PYTHONPATH="$PWD/../aegis-engine"
python -m frontend.web
```

Open [AEGIS](http://127.0.0.1:8787/) on the same machine. **Open dashboard** opens [GitHub](http://127.0.0.1:8787/#/dashboard/github). Only the desktop app offers voice, sharing and native dialogs.

1. For a public repository, paste its URL, confirm permission, choose **Load repository** and then **Run checks**. For the offline walkthrough, choose **Run example project** directly.
2. Select **LOG-DATA** in the example, then **Suggest fix** and **Recheck**. Inspect the patch and test result. Choose **Approve for export** and **Export .diff** to download `aegis.diff`. The source stays unchanged.
3. [Web3](http://127.0.0.1:8787/#/dashboard/web3) offers a Solidity file, a Fuji hash or **Run recorded Fuji**. After running the recording, choose **Continue in GitHub**. Select **ALERT-PATH** in the example, then **Suggest fix** and **Test with this project**.
4. **Edit inputs** brings back the form and notes. While you type, the previous result keeps its original source label. Uploading a new Solidity file clears the previous Web3 result. On phones, tap a finding to jump to the evidence and **Findings** to return.

- Use the exact printed loopback address. `--port 0` chooses a free port. Stop with Ctrl+C. This is a local tool. Do not expose it through a public proxy.
- Browser Back, Forward and the AEGIS logo preserve the two workspaces. Refresh uses a session key in `sessionStorage` and requires fresh repository permission and model consent. Private tab notes are held in page memory. With `XAI_API_KEY` configured, the field becomes an optional Grok task and you can preview the payload before consenting. The local example and recording need no keys.
- The server holds up to eight in-memory sessions. An idle session expires after 30 minutes without an action, once any operation finishes. Save approved downloads before closing the session or stopping the server.

### Reading the dashboard

Open **Help → Review guide** in the browser for the walkthrough and priority legend. Press Escape to return. The dashboard uses an explicit severity when present. Otherwise it estimates review priority from the rule. High covers LOG-DATA and ALERT-PATH, Medium covers CONFIG, and Low covers LOG-SAMPLE. Other rules, including SOL-AUDIT, are unrated unless the Engine supplies severity. These labels help order a review. They do not measure exploitability or change an assigned priority.

The spinning icon means a request is pending. Recheck reports the result of the new check. The approval toast confirms the current revision, and the download checkmark indicates that the patch was handed to your browser. The browser controls the final save. Motion follows your system’s reduced motion preference.

### Interface assets

The UI works offline with no font or script CDN. The inline icons come from [Lucide](https://lucide.dev/icons/) 1.8.0 with [ISC and MIT notices](LUCIDE-LICENSE.txt). The landing headline uses outlines of [Manrope](https://github.com/google/fonts/tree/main/ofl/manrope) at weight 735 with [SIL OFL 1.1](MANROPE-OFL.txt). The heading text remains in the accessibility tree. Other typography uses the system stack.

## Try the desktop demo

Use a graphical desktop with Python 3.12. The commands below target macOS and a POSIX shell. Linux needs a supported pywebview GUI backend such as GTK with PyGObject and WebKitGTK. Run module commands from the repository root.

```bash
git clone --branch feat/dashboard https://github.com/v1rkl/hahaton.git
cd hahaton
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r frontend/requirements.txt
python -m frontend --demo-ui
```

With uv, use `uv venv --python 3.12`, activate that environment and run `uv pip install -r frontend/requirements.txt` instead.

**TEST DATA** marks synthetic results. The sample uses a placeholder repository, a scripted voice draft and a sample diff. It never fetches the repository, records audio, contacts Grok or queries a chain. Use **Share** to try review offline. **Invite** is a separate, optional network action.

1. Leave the sample URL in place, check **I have permission** for the simulation and choose **Load repository**. Inspect the revision and skipped files. You can enter an optional task before loading or edit it afterward. **English · Mazed** fills the task field with a draft. Click **Run** to start the check.
2. Select **LOG-DATA** to see a source line. In this synthetic example **ALERT-PATH** has advice only. Choose **Local rule** or use **Preview for Grok**, inspect the fields, opt in, then **Analyze** and **Propose fix**.
3. Choose **Recheck** to see which IDs remain. In solo mode, **Accept** enables **Export .diff**. Select a new filename. The app writes a separate patch and leaves the source untouched.
4. Choose **Share** to open a local reviewer window. Request **Retest** there. Recheck in the owner window, accept the current evidence in the reviewer window and save as the owner. Closing the reviewer revokes approval. Share again to resume review.
5. The **Web3** tab works independently. Choose one `.sol` file of at most 256 KiB, enter a Fuji transaction hash (`0x` followed by 64 hex digits), or use **Run recorded Fuji**. To satisfy a **Check Fuji** request, run a linkable transaction or recording, return to **GitHub** and choose **Test with this project** on a proposed fix. This links the two revisions and starts a recheck.

## Run the desktop app with the real Engine

Use the combined project with `frontend/`, `backend/` and `demo_project/` at the repository root. Activate a Python 3.12 environment and run the following commands.

```bash
python -m pip install -r frontend/requirements.txt -r backend/requirements.txt
python -m frontend
```

1. **Local project** runs the bundled `demo_project/` without a URL, permission checkbox or **Load**. The example yields four findings. Choose **LOG-DATA** at `demo_project/alerts.py:7`, then **Local rule**, **Recheck**, **Accept** and **Export .diff**. The preview masks the original argument. The separate patch contains the actual change.
2. Select **ALERT-PATH** and choose **Local rule**. In **Web3**, choose **Run recorded Fuji**. Check the three events at indices 10, 19 and 20. Only 19 generates an alert. Return to **GitHub** and select **Test with this project**. This triggers **Recheck**. The example matches five of seven decisions before the change and all seven afterward. Cases A–D cover the local rules and E–G come from the transaction.
3. Choose **Local rule** again. The dashboard asks the Engine to link the same project and transaction to the replacement proposal. The old preview and approval expire even if the diff is identical. Choose **Recheck** and verify all seven decisions before accepting again. If the link is interrupted, complete a new Web3 run or restart the project check.
4. To review a public repository, enter its GitHub URL, confirm permission, then choose **Load repository** or **Load**. Check the revision and file count before **Run**. A repository with only a README can load successfully with zero eligible files.

The local example and recorded transaction require no service keys. **English · Mazed** requires microphone access and `MAZED_API_KEY`, `LIVEKIT_URL`, `LIVEKIT_API_KEY` and `LIVEKIT_API_SECRET` in the process environment. Dictation fills an editable draft. Analysis starts only on an explicit action. Without voice configuration, type the task manually.

The normal entry point imports `backend.api.Engine` and awaits `engine.execute(action, payload, emit, cancel)` on a background event loop. Missing service code produces an explicit startup error. The application never switches to test data automatically.

Only load repositories you have permission to inspect. The engine provides repository access, findings, source snippets, dictation, model calls, chain data, checks and export bytes. The UI shows a source line when the engine supplies `source`, `snippet` or `source_line`. Mark recommendation-only findings with `fixable: false`. Project linking requires GitHub `summary.fields` and Fuji `summary.linkable`. The two tabs keep separate results. Selecting another finding clears the working proposal and its approval.

## Optional second laptop

The owner runs from an interactive terminal with `LIVEKIT_URL` (a `wss://<project>.livekit.cloud` URL), `LIVEKIT_API_KEY` and `LIVEKIT_API_SECRET` in the process environment. Keep those credentials on the owner machine and out of Git. Choose **Invite**. After connecting, the terminal prints a private three-part invitation valid for joining within five minutes. Share it privately with the intended reviewer only.

On the other laptop, install the same frontend dependencies, run `python -m frontend --join` and paste the invitation at the hidden prompt. This separate data room sends aliases, line numbers and review state on `aegis.v1`. Source, task text and diffs stay on the owner machine. A disconnected review blocks export until a reviewer reconnects and approves the current evidence.

## Offline tests

Use Node 22 for JavaScript tests. The Python suite uses local fixtures, simulated LiveKit participants and native dialog stubs. Real service credentials are unnecessary. `frontend/tests/test_engine.py` runs the bundled example and recorded transaction through the Engine and checks a controlled voice response. Those tests skip when the backend package is absent.

```bash
python -m pytest -q frontend/tests
node --test frontend/tests/board.test.cjs
```

With the real Engine available, run the browser checks from the same directory. The suite starts its own loopback server and blocks external browser requests. Use Node 22 with Playwright and its Chromium browser installed. Point `PYTHON` or `CHROMIUM_PATH` at custom executables if necessary.

```bash
npm install --no-save --no-package-lock playwright
npx playwright install chromium
node frontend/tests/web.cjs
```

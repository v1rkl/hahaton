# AEGIS review dashboard

A desktop UI for GitHub findings, Web3 evidence and patch review. Python owns the session, roles and native dialogs. The UI runs in an embedded webview with local HTML, CSS and JavaScript. No local server or JavaScript build is required.

## Try the dashboard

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

## Run with the real Engine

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

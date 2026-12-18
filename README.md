<h1 align="center">AEGIS</h1>
<p align="center"><strong>Review code. Verify alerts.</strong></p>
<p align="center">A local Blue Team workspace for GitHub projects, Solidity contracts and Avalanche Fuji transactions.</p>
<p align="center">
  <a href="#quick-start">Quick start</a> ·
  <a href="#replay-the-missed-alert">Try the demo</a> ·
  <a href="#where-aegis-fits">Use cases</a>
</p>

**An account gained admin access. Why did the monitoring service stay silent?** In our example, the service still reads an old field after the event format changes. The code runs, but the alert never fires.

We built AEGIS so a developer and a security reviewer can investigate that failure in one place. Start with a GitHub URL, watch the agents inspect the project, then replay recorded events against a proposed fix. You decide whether to export the patch. AEGIS leaves the original files unchanged.

![The GitHub dashboard shows four findings, a proposed logging fix and the agent history.](docs/images/aegis-review.png)

## Where AEGIS fits

| Who | When | What they can check |
| --- | --- | --- |
| Application developers | Before a release | Are email addresses or session IDs reaching logs? Is production debug mode enabled? |
| Blue Team analysts | After a missed alert | Does the application read the role of the person receiving access? Would a proposed change catch the event? |
| Web3 developers | During a contract review | Which public functions have no direct `emit`? Which admin grants were still active at the end of a Fuji block? |
| Security reviewers | Before accepting a fix | Which lines would change, which checks passed, and does the approval still match this revision? |

## Quick start

Use **Python 3.12** on macOS with a POSIX shell. Once dependencies are installed, the bundled project and recorded transaction run offline with the real Engine. No API keys, wallet or JavaScript build are required for this walkthrough.

**From a combined checkout** containing `frontend/web.py`, `backend/api.py` and `demo_project/`, run these commands from the repository root.

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r frontend/requirements.txt -r backend/requirements.txt
python -m frontend.web
```

<details>
<summary><strong>Starting from GitHub with the dashboard and Engine on separate branches?</strong></summary>

Use a fresh directory. This pairs the dashboard with a tested Engine revision in a sibling folder. The two checkouts remain independent.

```bash
git clone --branch feat/dashboard https://github.com/v1rkl/hahaton.git aegis
git clone --no-checkout https://github.com/v1rkl/hahaton.git aegis-engine
git -C aegis-engine checkout --detach 02d6a7de03a0345713112ab893050fa3753f616e
cd aegis
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r frontend/requirements.txt -r ../aegis-engine/backend/requirements.txt
export PYTHONPATH="$PWD/../aegis-engine"
python -m frontend.web
```

In a new shell, reactivate the environment and set `PYTHONPATH` again from the dashboard root.

</details>

Open [AEGIS on localhost](http://127.0.0.1:8787/) and choose **Open dashboard**. If the port is busy, run `python -m frontend.web --port 0` and follow the printed address. Keep the server on your own machine.

## Replay the missed alert

1. **GitHub → Run example project.** The Engine reads three files and reports four findings. Select **ALERT-PATH** at `demo_project/alerts.py:3` and choose **Suggest fix**.
2. **Web3 → Run recorded Fuji.** Inspect the three role events. Grant **#10** was revoked by **#20** in the same transaction. Only grant **#19** remained active at block close and should raise an alert.
3. **Continue in GitHub → Test with this project.** AEGIS combines four local cases with the three recorded events and compares the original and proposed decisions.

```diff
- ROLE_FIELDS = {"v1":"new_role","v2":"new_role"}
+ ROLE_FIELDS = {"v1":"new_role","v2":"subject.role"}
```

The corrected rule reads the recipient’s role from the new event format while preserving the original format.

| Decisions matching the expected outcome | Before | After |
| --- | ---: | ---: |
| Local cases A–D | 3/4 | 4/4 |
| Recorded events #10, #19 and #20 | 2/3 | 3/3 |
| **Total** | **5/7** | **7/7** |

These seven decisions belong to the bundled example. They measure how this rule handles these events.

<details>
<summary>Inspect the recorded transaction and the seven decisions</summary>

**Web3 in the browser**

![Fuji replay shows the revoked grant and one notification for event 19.](docs/images/aegis-fuji.png)

**The same verification in the desktop app**

![The Verifier compares before, after and expected outcomes for all seven cases.](docs/images/aegis-replay.png)

</details>

### Export a reviewed patch

For a second example, select **LOG-DATA** at `demo_project/alerts.py:7`. Choose **Suggest fix → Recheck** and inspect the change.

```diff
-    logger.info(email)
+    logger.info("[REDACTED]")
```

Choose **Approve for export → Export .diff** to download `aegis.diff`. Approval belongs to the current proposal and evidence. Switching findings clears the working proposal, so export a patch you want to keep before moving on.

## Inside the dashboard

To check this build, paste https://github.com/v1rkl/hahaton/tree/integration/aegis into the GitHub field. A repository URL without a branch uses the default branch. The dashboard accepts a trailing slash or a clone URL ending in `.git`. Check the branch and commit before running. If there are no eligible files, choose another branch or **Run example project**.

**GitHub.** Paste a public repository URL you have permission to inspect. Choose **Load repository**, review the revision and eligible file count, then **Run checks**. The Engine inspects supported Python, JavaScript and TypeScript files, `config.production.json` and `audit.sample.jsonl`. Check the skipped files when assessing coverage. A repository with zero eligible files can still load successfully.

**Web3.** Open a UTF-8 Solidity file up to 256 KiB, enter a Fuji transaction hash or replay the bundled recording. The Solidity check flags public or external functions that may change state and have no direct `emit`. These findings call for manual review. Transaction checks read role events and contract state. Cross-checking a GitHub fix requires a compatible `ROLE_FIELDS` mapping and matching Fuji evidence.

Try `demo_project/AuditExample.sol` in **Web3 → Choose .sol → Check file**. Both `set` and `setSilently` change the same value. Only `set` emits `ValueChanged`. The dashboard flags `setSilently` for review.

**Agent history.** Follow the work as it happens. Each entry identifies the agent, action, target and status. The dashboard keeps GitHub and Web3 results separate until you explicitly link them.

| Agent | Responsibility |
| --- | --- |
| Source | Reads the project snapshot and reports findings with file and line references. |
| Web3 | Inspects Solidity or interprets role changes in a Fuji transaction. |
| Analyst | Prepares an optional model request for your review and explains a finding with consent. |
| Engineer | Proposes a supported edit using a local rule or the optional model. |
| Verifier | Tests the edit on a private copy, compares outcomes and prepares the approved diff. |

### Optional integrations

- **Mazed voice input.** Start the desktop app with `python -m frontend`. With microphone access and Mazed + LiveKit configured, **English · Mazed** turns “Check our alerts” into an editable draft. You choose when to start analysis. The browser supports typed input.
- **Grok.** With `XAI_API_KEY` configured, inspect the proposed fields in **Preview for Grok** and decide whether to send them. The offline walkthrough uses local rules.
- **Peer review.** In the desktop app, **Share** opens a second local review window. **Invite** supports an optional LiveKit session with another reviewer.

Keep credentials in the process environment. The [dashboard setup guide](https://github.com/v1rkl/hahaton/blob/feat/dashboard/frontend/README.md) lists the required variables, platform notes and browser test instructions.

## Engineering notes

The browser and desktop app share HTML, CSS and JavaScript. A Python bridge manages sessions, cancellation and approvals. The Engine parses project files and verifies proposed changes without running the submitted application.

Run the offline checks from a combined checkout with the Python environment active and Node.js 22 installed.

```bash
python -m pytest -q frontend/tests backend/tests
node --test frontend/tests/board.test.cjs
```

**Scope.** AEGIS is a hackathon prototype for focused defensive reviews. A passing recheck applies to the selected rule and evidence. Broader application testing and a full smart-contract audit remain separate tasks.

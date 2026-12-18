# AEGIS Fuji review and coverage Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Keep the dashboard's Fuji evidence and coverage consistent with the checks the real Engine ran.

**Architecture:** The Engine retires a previous patch's link on replacement. The Bridge must explicitly request a new link for the same previously selected revisions and wait for confirmation. The dashboard reads coverage from the Bridge's tab snapshot.

**Tech Stack:** Python 3.12, pytest, Node 22, pywebview.

**Spec:** [v1 interface](../../interface.md), [demo cases](../../demo.md), [Engine replacement contract](../../../backend/tests/test_journey.py), [dashboard acceptance](../../../frontend/tests/test_engine.py).

## Global Constraints

- Work locally from `c6d9465` in the isolated integration clone. Leave shared branches and the candidate unchanged.
- Keep the v1 Engine API, revision checks, explicit model consent, reviewer rights and existing tests intact.
- Use the sibling Python 3.12 environment with no service credentials. Only local fixtures, no live services or new dependencies.

## Review Focus

- Replacing an identical diff still revokes approval and requires fresh evidence.
- A linked preview cannot authorize another model call after replacement starts.
- A failed renewal must never leave the old link or an acceptable check visible.
- A cancelled operation must ignore late evidence, including after Web3 runs again.
- A parse failure after a complete download must report partial coverage.

---

### Task 1: Renew a previously selected Fuji comparison

**Files:**
- Modify: `frontend/bridge.py`, `frontend/README.md`.
- Test: `frontend/tests/test_engine.py`, `frontend/tests/test_review.py`.

**Interfaces:**
- Consumes: `await Engine.execute(action, payload, emit, cancel) -> dict` and the existing Tab revision pair.
- Produces: `Bridge.poll(seq: int) -> dict` with confirmed `link` or no link. Only a fresh recheck can allow approval.

- [ ] **Step 1: Test replacement in the real local project and interruption with the controllable board.** Use recorded Fuji, approve the first proposal and preview the linked finding. Replace it with the same local fix. For failures use the board's held or rejected link, including a late completion after a new Web3 run.

```python
# test_replacement_requires_fresh_preview_and_approval
assert changed["preview"] is None and changed["check"] is None
assert not changed["review"]["can_export"]
assert not api.dispatch("review", dict(tab="github", op="accept", key=old_key))["ok"]
assert checked["check"]["after"] == [1, 1, 0, 0, 0, 1, 0]
# test_interrupted_renewal_cannot_approve (error, cancel)
assert not (tab["link"] or tab["check"] or tab["review"]["can_accept"])
assert not board.dispatch("export")["ok"]
# test_rejected_replacement_clears_consent
assert not (tab["preview"] or tab["analysis"] or tab["link"])
```

- [ ] **Step 2: Reproduce.** Run `python -m pytest -q frontend/tests/test_engine.py frontend/tests/test_review.py`.
Expected: original four versus seven failure and new failures for stale previews or missing renewal.

- [ ] **Step 3: Update the proposal and completion paths in the Bridge.** In `_finding(s, name, tab, action, args) -> str` retire the old preview and approval on a linked replacement. In `_execute` chain a v1 link only after a successful compatible proposal and for the previously selected pair. Use the same revision checks and cancellation fences as manual link. Manual link still starts a recheck. Renewal waits for the user's Recheck. Failure or cancellation must leave approval blocked. Document this distinction in the frontend guide.

- [ ] **Step 4: Verify both contracts.** Run `python -m pytest -q frontend/tests/test_engine.py frontend/tests/test_review.py backend/tests/test_journey.py`.
Expected: all pass including the unmodified four-case backend and seven-case dashboard assertions.

- [ ] **Step 5: Commit.** Run `git add frontend/bridge.py frontend/README.md frontend/tests/test_engine.py frontend/tests/test_review.py && git commit -m "Renew Fuji evidence after a replacement proposal before allowing review"`.
Expected: one local commit. Run Step 4 again through task-done.
Expected: all pass.

### Task 2: Report scan coverage and document the integrated run

**Files:**
- Modify: `frontend/bridge.py`, `README.md`, `docs/demo.md`.
- Test: `frontend/tests/test_engine.py`.

**Interfaces:**
- Consumes: Task 1's `Bridge.poll(seq: int) -> dict`, `run.data.summary.partial` and the load result.
- Produces: `tabs.github.partial: bool` true when either step reports partial coverage.

- [ ] **Step 1: Test a complete download of a file with a parse error.** Use the team's in-memory GitHub archive containing `broken.py` with `b"def broken("`, then restart with the bundled project.

```python
# test_parse_error_marks_coverage_until_new_project
assert not loaded["partial"]
assert scanned["summary"]["read"] == 0 and scanned["partial"]
assert scanned["skipped"] == [{"file": "broken.py", "reason": "Parse error"}]
assert not local["partial"]
```

- [ ] **Step 2: Reproduce.** Run `python -m pytest -q frontend/tests/test_engine.py -k parse_error`.
Expected: partial flag is false after parsing.

- [ ] **Step 3: Update `_apply(s, tab, op, payload, data, rev) -> None` in the run branch.** Include a true scan partial flag without losing partial download status. Add root launch commands and separate the older demo observations from the current repeatable local checks.

- [ ] **Step 4: Verify coverage and review.** Run `python -m pytest -q frontend/tests/test_bridge.py frontend/tests/test_engine.py`.
Expected: all pass including load coverage and new project isolation.

- [ ] **Step 5: Commit.** Run `git add frontend/bridge.py frontend/tests/test_engine.py README.md docs/demo.md && git commit -m "Surface partial scans in the dashboard and refresh local demo instructions"`.
Expected: one local commit. Run Step 4 again through task-done.
Expected: all pass.

## Final checks

- Run `python -m pytest backend/tests frontend/tests -q`.
  Expected: no failures or skipped integration cases.
- Run `node --test frontend/tests/board.test.cjs`.
  Expected: zero failures.
- Run `python -c "from backend.api import Engine; from frontend.bridge import Bridge; assert callable(Engine().execute) and callable(Bridge.dispatch) and callable(Bridge.poll)"`.
  Expected: exit 0.
- Run `git diff --check c6d9465 HEAD && git status --porcelain`.
  Expected: no output.

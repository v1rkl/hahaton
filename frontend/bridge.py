"""The two-method JavaScript boundary for Engine v1 and local review."""
import asyncio
import math
import re
import uuid
from pathlib import Path
from weakref import WeakKeyDictionary, ref

from .session import Operation, Session, SOL_LIMIT, Tab


# pywebview can resolve attributes by dotted name. Keep authority off the exposed object.
_CALLERS = WeakKeyDictionary()
_REPO = re.compile(
    r"(?P<root>https://github\.com/(?=[A-Za-z0-9-]{1,39}/)[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*/)"
    r"(?P<repo>[A-Za-z0-9_.-]{1,104})(?:/tree/(?P<branch>[A-Za-z0-9_][A-Za-z0-9_./-]{0,239}?))?/?"
)
_TX = re.compile(r"0x[0-9a-fA-F]{64}")
_VERSIONED = ("run", "select", "preview", "analyze", "propose", "link", "recheck", "export")


def _version(number, tab):
    return type(number) is int and number == tab.generation


def _public(data):
    """Copy JSON values, excluding private fields and binary data at every depth."""
    if isinstance(data, dict):
        private = ("body", "patch_bytes", "token", "api_key", "authorization", "password", "secret")
        return {k: _public(v) for k, v in data.items() if isinstance(k, str) and not k.startswith("_")
                and k.lower() not in private and not isinstance(v, bytes)}
    if isinstance(data, (tuple, list)):
        return [_public(item) for item in data]
    if isinstance(data, (str, bool, int)) or (isinstance(data, float) and math.isfinite(data)):
        return data
    return None


def _may_review(session, caller):
    if caller == "owner":
        return not session.review_mode
    return caller == session.review_mode and session.review_connected


def _can_export(session, tab):
    if tab.link_pending or (session.review_mode and not session.review_connected):
        return False
    return tab.review.snapshot(tab, owner=True, authorized=False)["can_export"]


def _fuji_eligible(session, name, tab):
    """Mirror Engine's project mapping and require a compatible selected finding."""
    if name != "github" or tab.link_pending:
        return False
    fact = next((f for f in tab.facts if f["id"] == tab.selected), None)
    if not fact or fact.get("fixable") is not True:
        return False
    fields = tab.summary.get("fields")
    if session.demo:
        return bool(fields)
    return (fact.get("rule") == "ALERT-PATH" and isinstance(fields, dict)
            and fields.get("v1") == "new_role"
            and fields.get("v2") in ("new_role", "subject.role", "actor.role"))


class Bridge:
    def __init__(self, role, session, *, cloud=False):
        if role not in ("owner", "reviewer") or not isinstance(session, Session):
            raise ValueError("Invalid dashboard binding.")
        caller = "owner" if role == "owner" else "cloud" if cloud else "local"
        with session.lock:
            if caller == "local":
                session.local_reviewer = ref(self)
            _CALLERS[self] = session, caller

    def poll(self, seq):
        s, caller = _CALLERS[self]
        if type(seq) is not int:
            seq = 0
        with s.lock:
            if caller == "local" and (not _may_review(s, caller) or not s.local_reviewer
                                      or s.local_reviewer() is not self):
                # Before connection or after close, return only the empty UI shape.
                return dict(seq=s.seq, events=[], role="reviewer", demo=s.demo, active=None,
                            review=dict(shared=True, connected=False), voice=dict(version=0, tab="", text=""),
                            tabs={name: _public(vars(Tab())) for name in s.tabs})
            owner = caller == "owner"
            tabs = {}
            for name, tab in s.tabs.items():
                review = tab.review.snapshot(tab, owner=owner, authorized=_may_review(s, caller))
                review["can_request_fuji"] = _fuji_eligible(s, name, tab)
                # The Engine retains the pair across selection changes, independently of the card.
                link = tab.link if tab.proposal and review["can_request_fuji"] else None
                tabs[name] = _public(vars(tab) | {"review": review, "link": link})
            op = s.active
            active = op and dict(tab=op.tab, action=op.action, run_id=op.run_id, operation=op.number)
            return dict(seq=s.seq, events=[e.copy() for e in s.events if e["seq"] > seq],
                        role="owner" if owner else "reviewer", demo=s.demo, active=active,
                        review=dict(shared=bool(s.review_mode), connected=s.review_connected),
                        voice=s.voice.copy(), tabs=tabs)

    def dispatch(self, action, args):
        s, caller = _CALLERS[self]
        with s.lock:
            name = args.get("tab") if isinstance(args, dict) else None
            if name not in ("github", "web3") or not isinstance(action, str):
                return dict(ok=False, code="invalid", run_id="")
            if s.closed:
                code = "unavailable"
            elif caller == "local" and (not s.local_reviewer or s.local_reviewer() is not self):
                code = "forbidden"
            elif action == "review":
                code = _review(s, caller, name, args)
            elif caller != "owner":
                code = "forbidden"
            else:
                code = _dispatch(s, action, name, args)
            return dict(ok=code in ("done", "started"), code=code, run_id=s.tabs[name].run_id)


def _review(s, caller, name, args):
    if not _may_review(s, caller):
        return "forbidden"
    tab = s.tabs[name]
    if args.get("op") == "fuji" and not _fuji_eligible(s, name, tab):
        return "unsupported"
    if args.get("op") == "accept" and tab.link_pending:
        return "forbidden"
    code = tab.review.apply(tab, args)
    if s.active and s.active.tab == name and not s.current(s.active):
        s.stop()
    return code


def _dispatch(s, action, name, args):
    tab, op = s.tabs[name], s.active
    if action == "cancel" and op and op.action in ("share", "invite"):
        # Native window creation cannot be interrupted by cancelling its worker.
        return "busy"
    if action in ("cancel", "draft", "switch"):
        if action == "cancel" or (op and op.action == "dictate"):
            s.stop()
        s.set_voice(name)
        if action == "draft":
            if s.active and op.tab == name and op.action in ("preview", "analyze", "propose"):
                s.stop()
            if tab.preview is not None and args.get("text") != tab._preview_text:
                tab.clear_preview()
                if s.active and op.tab == name:
                    if op.action in ("share", "invite"):
                        # Setup owns this generation and advances it on completion.
                        return "done"
                    s.stop()
                tab.generation += 1
        return "done"
    if op:
        return "busy"
    if action in _VERSIONED and not _version(args.get("generation"), tab):
        return "stale"
    if action in ("invite", "share"):
        if s.review_connected:
            return "busy"
        previous = s.review_mode
        s.review_mode = "cloud" if action == "invite" else "local"
        s.disconnect_review()
        return _start(s, name, action, {"previous": previous})
    if action == "choose":
        return _start(s, name, action, {"choose_file": s.choose_file}) if name == "web3" else "invalid"
    if action == "dictate":
        s.set_voice(name)
        return _start(s, name, action, {})
    if action == "load":
        url = args.get("url")
        match = _REPO.fullmatch(url) if isinstance(url, str) else None
        if name != "github" or not match:
            return "invalid"
        branch = match["branch"]
        repo = match["repo"] if branch else match["repo"].removesuffix(".git")
        if repo in ("", ".", "..") or len(repo) > 100 or repo.lower().endswith(".git"):
            return "invalid"
        if branch and (".." in branch or any(
            not part or part.startswith(".") or part.endswith((".", ".lock"))
            for part in branch.split("/")
        )):
            return "invalid"
        if args.get("authorized") is not True:
            return "declined"
        s.tabs[name] = Tab(generation=tab.generation + 1, run_id=uuid.uuid4().hex, url=url, mode=name)
        payload = dict(url=match["root"] + repo, authorized=True)
        if branch:
            payload["branch"] = branch
        return _start(s, name, action, payload)
    if action == "run":
        return _run(s, name, tab, args)
    if tab.link_pending and action in ("preview", "analyze", "propose", "recheck", "link", "export"):
        return "needs_review"
    if action in ("select", "preview", "analyze", "propose"):
        return _finding(s, name, tab, action, args)
    if action in ("recheck", "link", "export"):
        return _verify(s, name, tab, action, args)
    return "unsupported"


def _run(s, name, tab, args):
    mode, text = args.get("mode"), args.get("text")
    if not isinstance(text, str):
        return "invalid"
    payload = dict(mode=mode, text=text)
    new = Tab(generation=tab.generation + 1, run_id=uuid.uuid4().hex, mode=mode)
    # Only the real Engine can choose its bundled project without a prior Load.
    if name == "github" and (mode != "local_project" or s.demo):
        if mode not in ("github", "local_project") or args.get("authorized") is not True:
            return "declined"
        if (not tab.url or not tab.rev or args.get("rev") != tab.rev
                or args.get("url") != tab.url):
            return "stale"
        new.url, new.rev = tab.url, tab.rev
        new.branch = tab.branch
        new.file_count, new.partial, new.skipped = tab.file_count, tab.partial, tab.skipped
    elif name == "web3":
        if mode == "solidity" and s.solidity:
            new.filename, body = s.solidity
            payload.update(name=new.filename, body=body)
        elif mode == "fuji" and isinstance(args.get("tx"), str) and _TX.fullmatch(args["tx"]):
            payload["tx"] = args["tx"]
        elif mode != "recorded":
            return "invalid"
        if mode != "solidity":
            s.solidity = None
        _unlink_project(s)
    s.tabs[name] = new
    return _start(s, name, "run", payload)


def _unlink_project(s):
    project = s.tabs["github"]
    if project._link_revs:
        project.suspend_link()


def _finding(s, name, tab, action, args):
    finding = args.get("id")
    fact = next((f for f in tab.facts if f["id"] == finding), None)
    if not fact:
        return "stale"
    if action == "select":
        if finding != tab.selected:
            tab.select(finding)
        else:
            tab.generation += 1
        return "done"
    if fact.get("fixable") is False:
        return "unsupported"
    text = args.get("text")
    if finding != tab.selected or not isinstance(text, str):
        return "stale"
    payload = dict(id=finding, text=text)
    if action == "preview":
        tab.clear_preview()
    elif action == "analyze" or args.get("provider") == "grok":
        if args.get("consent") is not True:
            return "declined"
        if not tab.preview or tab._preview_text != text:
            return "stale"
        payload["consent"] = True
        if action == "analyze":
            tab.analysis = None
        elif not tab.analysis:
            return "stale"
    if action == "propose":
        provider = args.get("provider")
        if provider not in ("local", "grok"):
            return "unsupported"
        if tab._link_revs and s.demo:
            # FakeEngine supplies a one-off comparison, never a persistent link.
            tab.clear_link()
        elif tab._link_revs:
            # Engine retires the old patch's evidence even for an identical diff.
            # Remember the requested revisions, never the old result or consent.
            tab.link = None
            tab.link_pending = True
            tab.clear_preview()
        tab.invalidate()
        tab.provider, tab.proposal = "", None
        payload = dict(id=finding, provider=provider, consent=provider == "grok")
    return _start(s, name, action, payload)


def _verify(s, name, tab, action, args, *, auto_recheck=True):
    if not tab.proposal:
        return "forbidden"
    web = s.tabs["web3"]
    payload = dict(id=tab.selected, digest=tab.proposal["digest"])
    if action == "link":
        if name != "github" or not _version(args.get("web3_generation"), web):
            return "stale"
        if (not _fuji_eligible(s, name, tab) or web.mode not in ("fuji", "recorded")
                or not web.rev or web.summary.get("linkable") is not True
                or (not s.demo and web.summary.get("tx") != web.rev)):
            return "unsupported"
        payload = dict(project_rev=tab.rev, tx_rev=web.rev)
    if tab._link_revs and tab._link_revs != (tab.rev, web.rev):
        tab.suspend_link()
        return "stale"
    if action == "export":
        if not _can_export(s, tab):
            return "forbidden"
    elif action == "link":
        tab.suspend_link()
    else:
        tab.invalidate()
    return _start(s, name, action, payload, auto_recheck=auto_recheck)


def _start(s, name, action, payload, *, auto_recheck=False):
    """Caller holds s.lock. Only one operation may publish to this session."""
    tab = s.tabs[name]
    s.number += 1
    op = Operation(s.number, name, action, tab.run_id, tab.rev, tab.generation)
    s.active = op
    tab.code, tab.message = "started", ""
    payload.update(tab=name, rev=op.rev, run_id=op.run_id)
    asyncio.run_coroutine_threadsafe(_execute(s, op, payload, auto_recheck), s.loop)
    return "started"


def _settle(s, op, code, message=""):
    if s.current(op):
        tab = s.tabs[op.tab]
        tab.code, tab.message = code, message
        tab.generation += 1
        s.active = None


async def _execute(s, op, payload, auto_recheck):
    try:
        with s.lock:
            if not s.current(op):
                return
            tab = s.tabs[op.tab]
            key = tab.review.key(tab)
        if op.action in ("choose", "share", "invite"):
            await _native(s, op, payload)
            return
        result = await s.engine.execute(op.action, payload.copy(), lambda e: s.emit(op, e), op.cancel)
        with s.lock:
            if not s.current(op):
                return
            rev = result.get("rev")
            if op.action != "dictate" and op.rev and rev and rev != op.rev:
                if op.tab == "web3":
                    _unlink_project(s)
                _settle(s, op, "stale")
                s.tabs[op.tab] = Tab(generation=tab.generation, code="stale",
                                     message="Revision changed. Reload the input.")
                return
            if result.get("ok") is not True or result.get("code") != "done":
                if op.action == "propose":
                    # A returned failure leaves no proposal to verify.
                    tab.link_pending = False
                code = result.get("code")
                if code not in ("needs_review", "cancelled", "unsupported", "declined", "unavailable"):
                    code = "error"
                message = result.get("data", {}).get("message")
                _settle(s, op, code, message if isinstance(message, str) else "")
                return
            if op.action != "dictate" and (not isinstance(rev, str) or not rev):
                raise ValueError
            if op.action != "export":
                data = _public(result["data"])
                if op.action == "preview" and data.get("safe_payload") != result["data"].get("safe_payload"):
                    # Consent must cover all outgoing fields. Do not silently hide one.
                    raise ValueError
                _apply(s, tab, op, payload, data, rev)
                _settle(s, op, "done")
                if op.action == "propose" and tab._link_revs:
                    # Renew only the previously selected pair, under the same lock.
                    # A replacement still needs a fresh, user-initiated Recheck.
                    args = {"web3_generation": s.tabs["web3"].generation}
                    code = _verify(s, op.tab, tab, "link", args, auto_recheck=False)
                    if code != "started":
                        if not tab.link_pending:
                            tab.suspend_link()
                        tab.code = code
                elif op.action == "link" and auto_recheck:
                    _verify(s, op.tab, tab, "recheck", {})
                return
            patch = result["data"]["patch_bytes"]
            if not isinstance(patch, bytes) or not patch:
                raise ValueError
            # Bind the callback while this operation still owns the slot.
            save_patch = s.save_patch

        def still_valid():
            with s.lock:
                return s.current(op) and tab.review.key(tab) == key and _can_export(s, tab)

        if still_valid():
            saved = await asyncio.to_thread(save_patch, patch, still_valid)
            with s.lock:
                _settle(s, op, "done" if saved else "cancelled",
                        "Patch saved." if saved else "Save cancelled.")
    except Exception:
        # Never pass exception text, local paths or credential-bearing SDK errors to JS.
        with s.lock:
            message = {"choose": "Choose one .sol file of at most 256 KiB.",
                       "export": "Could not save. Choose a new .diff filename.",
                       "dictate": "Dictation unavailable. Type your task instead."}
            _settle(s, op, "error", message.get(op.action, "Operation failed. Please try again."))
    finally:
        # Also release the slot when an Engine cancels its own task or sets its event.
        with s.lock:
            if s.active is op:
                s.stop()


async def _native(s, op, payload):
    if op.action == "choose":
        file = await asyncio.to_thread(payload["choose_file"])
        with s.lock:
            if not s.current(op):
                return
            if file is None:
                _settle(s, op, "cancelled")
                return
            name, body = file
            if (not isinstance(name, str) or Path(name).name != name or "\\" in name
                    or Path(name).suffix.lower() != ".sol" or not isinstance(body, bytes)
                    or len(body) > SOL_LIMIT):
                raise ValueError
            _unlink_project(s)
            _settle(s, op, "done")
            s.solidity = name, body
            s.tabs["web3"] = Tab(generation=op.generation + 1, code="done", mode="solidity", filename=name)
        return
    local = op.action == "share"
    try:
        ok = await asyncio.to_thread(s.open_reviewer if local else s.invite)
    except Exception:
        ok = False
    with s.lock:
        if not s.current(op):
            return
        if not ok:
            s.review_mode = payload["previous"]
            s.disconnect_review()
            _settle(s, op, "unavailable", "Could not open review." if local else
                    "Cloud review unavailable. Check LiveKit settings and run from a terminal.")
        else:
            if local:
                s.connect_review()
            _settle(s, op, "done", "Reviewer window opened." if local else "Check your terminal for the invite.")


def _apply(s, tab, op, payload, data, rev):
    action = op.action
    if not isinstance(data, dict):
        raise ValueError
    if action == "load":
        tab.rev = rev
        tab.file_count = data.get("file_count", 0)
        tab.partial = data.get("partial") is True
        tab.skipped = data.get("skipped", [])
    elif action == "run":
        facts, summary = data.get("facts", []), data.get("summary") or {}
        if not isinstance(facts, list) or not isinstance(summary, dict):
            raise ValueError
        ids = [f["id"] for f in facts]
        if len(set(ids)) != len(ids) or not all(isinstance(i, str) and i for i in ids):
            raise ValueError
        tab.rev, tab.facts, tab.summary = rev, facts, summary
        tab.partial = tab.partial or summary.get("partial") is True
        tab.skipped = data.get("skipped", tab.skipped)
        if ids:
            tab.selected = ids[0]
        if op.tab == "web3" and s.tabs["github"].link_pending:
            project = s.tabs["github"]
            project.link_pending = False
            project.invalidate()
    elif action == "dictate":
        if not isinstance(data["text"], str):
            raise ValueError
        if tab._preview_text != data["text"]:
            tab.clear_preview()
        s.set_voice(op.tab, data["text"])
    elif action == "preview":
        if data.get("safe_payload") is None:
            raise ValueError
        tab.preview, tab._preview_text = dict(safe_payload=data["safe_payload"]), payload["text"]
    elif action in ("analyze", "propose"):
        if data.get("id") != tab.selected:
            raise ValueError
        if action == "analyze":
            tab.analysis = dict(id=tab.selected, reason=data["reason"], source=data.get("source", "Grok"))
        else:
            if not isinstance(data.get("digest"), str) or not data["digest"]:
                raise ValueError
            tab.proposal = {k: data[k] for k in ("id", "digest", "diff_preview", "source")}
            tab.provider = payload["provider"]
            if tab.link_pending:
                tab.link_pending = False
                if not _fuji_eligible(s, op.tab, tab):
                    tab.clear_link()
    elif action == "link":
        pair = payload["project_rev"], payload["tx_rev"]
        if pair != (tab.rev, s.tabs["web3"].rev):
            raise ValueError
        tab.link = {k: data[k] for k in ("indices", "expected", "actual")}
        tab._link_revs = pair
        tab.link_pending = False
    elif action == "recheck":
        if type(data.get("passed")) is not bool:
            raise ValueError
        tab.check = {k: data[k] for k in ("passed", "before", "after", "expected") if k in data}
        tab.review.checked(data["passed"], tab.link is not None)

"""Python entry point for the dashboard."""

import asyncio
from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass, replace
from threading import Event, Lock

import httpx

from . import fuji, github, grok, solidity, source, verify, voice

_ROLES = {
    "preview": "Analyst",
    "analyze": "Analyst",
    "propose": "Engineer",
    "recheck": "Verifier",
    "export": "Verifier",
}


@dataclass(frozen=True)
class _Web3:
    """Last successful Web3 revision, independent of the GitHub review."""

    rev: str
    summary: dict


@dataclass
class _Review:
    """Only the current run's selected proposal can be verified or exported."""

    run_id: str
    project: github.Project
    scan: source.Scan
    preview: dict | None = None
    analyzed: bool = False
    patch: verify.Patch | None = None
    verified: verify.Key | None = None

    def begin(self, action: str, payload: dict) -> dict | None:
        """Invalidate superseded permissions before releasing the engine lock."""
        rev = self.project.rev
        if action == "preview":
            self.preview, self.analyzed = None, False
            return None
        if action in ("recheck", "export"):
            key = rev, payload["id"], payload.get("digest")
            if not self.patch or self.patch.key != key:
                return _failure("needs_review", rev, "Select the current patch.")
            if action == "recheck":
                self.verified = None
            elif self.verified != key:
                return _failure("needs_review", rev, "Recheck the current patch before export.")
            return None

        provider = payload.get("provider")
        if action == "propose":
            if provider not in ("grok", "local"):
                return _failure("unsupported", rev, "Choose Grok or Local rule.")
            self.patch, self.verified = None, None
            if provider == "local":
                return None
        else:
            self.analyzed = False
            if provider not in (None, "grok"):
                return _failure("unsupported", rev, "Choose Local rule to propose offline.")

        # The bridge sends text on analyze and omits it on propose.
        safe = self.preview
        check_text = action == "analyze" or "text" in payload
        if (
            not safe
            or safe["id"] != payload["id"]
            or (check_text and payload.get("text") != safe["text"])
        ):
            self.preview, self.analyzed = None, False
            return _failure("declined", rev, "Preview this question and confirm again.")
        if payload.get("consent") is not True or (action == "propose" and not self.analyzed):
            return _failure("declined", rev, "Confirm the preview and analyze this finding.")
        return None

    def perform(
        self,
        action: str,
        payload: dict,
        fact: dict,
        cancelled: github.Cancelled,
        transport: httpx.BaseTransport | None,
    ) -> dict:
        """Work on an isolated copy. Only a current operation may publish it."""
        if action == "preview":
            self.preview = grok.safe_payload(
                fact, self.scan.summary, payload.get("text"), self.project.files.keys()
            )
            return {"safe_payload": deepcopy(self.preview)}
        if action == "analyze":
            data = grok.request("Analyst", self.preview, cancelled, transport)
            self.analyzed = True
            return data
        if action == "propose":
            local = payload["provider"] == "local"
            if local:
                choice, value = verify.local_choice(fact)
            else:
                answer = grok.request("Engineer", self.preview, cancelled, transport)
                choice, value = answer["action"], answer["value"]
            span = self.scan.spans[fact["id"]]
            self.patch = verify.propose(self.project, fact, span, choice, value)
            return {
                "id": fact["id"],
                "digest": self.patch.key[2],
                "diff_preview": self.patch.diff_preview,
                "source": "Local rule" if local else "Grok",
            }
        if action == "recheck":
            verdict = verify.recheck(self.project, self.scan, self.patch, cancelled)
            if verdict["passed"]:
                self.verified = self.patch.key
            return verdict
        if action == "export":
            return {"patch_bytes": self.patch.patch_bytes}
        raise ValueError("Unknown review action")


def _failure(code: str, rev: str, message: str) -> dict:
    return {"ok": False, "code": code, "rev": rev, "data": {"message": message}}


class Engine:
    def __init__(self, *, transport: httpx.BaseTransport | None = None):
        self._transport = transport
        self._lock = Lock()
        self._current_operation = None
        self._projects: dict[str, github.Project] = {}
        self._spans: dict[str, dict[str, source.Span]] = {}
        self._review: _Review | None = None
        self._web3: _Web3 | None = None

    async def execute(
        self, action: str, payload: dict, emit: Callable[[dict], None], cancel: Event
    ) -> dict:
        """Return a v1 result for one dashboard operation."""
        rev = payload["rev"]
        if cancel.is_set():
            return _failure("cancelled", rev, "Операция отменена.")
        mode = payload.get("mode")
        web3 = action == "run" and mode in ("solidity", "recorded")
        if action == "link" or (
            action == "run" and not web3 and mode not in ("github", "local_project")
        ):
            return _failure("unavailable", rev, "Действие пока недоступно.")
        if action not in ("load", "run", "dictate") and action not in _ROLES:
            return _failure("unsupported", rev, "Неизвестное действие.")
        if web3 and payload["tab"] != "web3":
            return _failure("needs_review", rev, "Выберите вкладку Web3.")
        if not web3 and action != "dictate" and payload["tab"] != "github":
            return _failure("needs_review", rev, "Выберите вкладку GitHub.")

        # A previous worker may still be unwinding when the next operation starts.
        token = object()
        with self._lock:
            project = self._projects.get("github")
            if action == "run" and mode == "github" and (project is None or rev != project.rev):
                return _failure("needs_review", rev, "Загрузите нужную ревизию GitHub.")
            self._current_operation = token

        def cancelled() -> bool:
            return cancel.is_set() or self._current_operation is not token

        try:
            if web3:
                return await self._run_web3(payload, emit, cancelled)
            if action in _ROLES:
                return await self._card(action, payload, emit, cancelled)
            if action == "dictate":
                text = await voice.dictate(cancelled)
            elif action == "load":
                project = await asyncio.to_thread(
                    github.load,
                    payload.get("url"),
                    payload.get("authorized"),
                    emit,
                    cancelled,
                    self._transport,
                )
                data = {
                    "file_count": len(project.files),
                    "partial": project.partial,
                    "skipped": project.skipped,
                }
            else:
                if mode == "local_project":
                    try:
                        project = await asyncio.to_thread(source.demo_project, cancelled)
                    except OSError:
                        return _failure("needs_review", rev, "Проверьте файлы demo_project/.")
                result = await asyncio.to_thread(source.scan, project, emit, cancelled)
                if mode == "local_project":
                    result.summary["source"] = "demo_project/"
                data = deepcopy(
                    {"facts": result.facts, "summary": result.summary, "skipped": result.skipped}
                )
        except github.LoadError as exc:
            return _failure(exc.code, rev, str(exc))
        except source.ScanCancelled:
            return _failure("cancelled", rev, "Операция отменена.")

        with self._lock:
            if cancelled():
                return _failure("cancelled", rev, "Операция отменена.")
            if action == "dictate":
                if not text:
                    return _failure(
                        "unavailable", rev, "Dictation unavailable. Type your task instead."
                    )
                return {"ok": True, "code": "done", "rev": rev, "data": {"text": text}}
            if action == "load":
                self._projects["github"] = project
                self._spans.pop("github", None)
                self._review = None
            else:
                if not result.summary["eligible"]:
                    self._review = None
                    return _failure("unsupported", rev, "Нет подходящих файлов для проверки.")
                self._projects[mode] = project
                self._spans[mode] = result.spans
                self._review = _Review(payload["run_id"], project, result)
        return {"ok": True, "code": "done", "rev": project.rev, "data": data}

    async def _run_web3(self, payload: dict, emit: Callable, cancelled: github.Cancelled) -> dict:
        recorded = payload["mode"] == "recorded"
        event = {
            "agent": "Web3",
            "action": "interpret" if recorded else "parse",
            "target": "Recorded Fuji" if recorded else "Solidity",
            "total": 1,
        }
        emit(event | {"status": "running", "done": 0})
        if cancelled():
            raise source.ScanCancelled
        try:
            if recorded:
                rev = fuji.TX
                result = source.Scan(await asyncio.to_thread(fuji.recorded), [])
            else:
                rev, result = await asyncio.to_thread(
                    solidity.scan, payload.get("name"), payload.get("body"), cancelled
                )
        except (ValueError, OSError):
            if cancelled():
                raise source.ScanCancelled
            message = (
                "Проверьте сохранённую запись Fuji."
                if recorded
                else "Проверьте синтаксис и формат .sol (UTF-8, до 256 КиБ)."
            )
            return _failure("needs_review", payload["rev"], message)

        if cancelled():
            raise source.ScanCancelled
        emit(event | {"status": "done", "done": 1})
        data = {
            "facts": result.facts,
            "summary": deepcopy(result.summary),
            "skipped": result.skipped,
        }
        with self._lock:
            if cancelled():
                raise source.ScanCancelled
            self._web3 = _Web3(rev, result.summary)
        return {"ok": True, "code": "done", "rev": rev, "data": data}

    async def _card(
        self, action: str, payload: dict, emit: Callable, cancelled: github.Cancelled
    ) -> dict:
        payload = payload.copy()
        rev, finding = payload["rev"], payload.get("id")
        with self._lock:
            if cancelled():
                raise source.ScanCancelled
            run = self._review
            if run is None:
                return _failure("unavailable", rev, "Run a project check first.")
            if rev != run.project.rev or payload["run_id"] != run.run_id:
                return _failure("needs_review", rev, "Select a finding from the current revision.")
            fact = next((f for f in run.scan.facts if f["id"] == finding), None)
            if not fact:
                return _failure("needs_review", rev, "Select a current finding.")
            if error := run.begin(action, payload):
                return error
            candidate = replace(run)

        event = {"agent": _ROLES[action], "action": action, "target": fact["rule"], "total": 1}
        emit(event | {"status": "running", "done": 0})
        if cancelled():
            raise source.ScanCancelled
        try:
            data = await asyncio.to_thread(
                candidate.perform, action, payload, fact, cancelled, self._transport
            )
        except (grok.GrokError, verify.NoPatch) as exc:
            if cancelled():
                raise source.ScanCancelled
            return _failure(exc.code, rev, str(exc))

        if cancelled():
            raise source.ScanCancelled
        emit(event | {"status": "done", "done": 1})
        with self._lock:
            if cancelled():
                raise source.ScanCancelled
            self._review = candidate
        return {"ok": True, "code": "done", "rev": rev, "data": data}

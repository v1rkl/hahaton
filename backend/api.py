"""Python entry point for the dashboard."""

import asyncio
from collections.abc import Callable
from threading import Event, Lock

import httpx

from . import github, source, voice

_PENDING = {"preview", "analyze", "propose", "link", "recheck", "export"}


def _failure(code: str, rev: str, message: str) -> dict:
    return {"ok": False, "code": code, "rev": rev, "data": {"message": message}}


class Engine:
    def __init__(self, *, transport: httpx.BaseTransport | None = None):
        self._transport = transport
        self._lock = Lock()
        self._current_operation = None
        self._projects: dict[str, github.Project] = {}
        self._spans: dict[str, dict[str, source.Span]] = {}

    async def execute(
        self, action: str, payload: dict, emit: Callable[[dict], None], cancel: Event
    ) -> dict:
        """Return a v1 result for one dashboard operation."""
        rev = payload["rev"]
        if cancel.is_set():
            return _failure("cancelled", rev, "Операция отменена.")
        mode = payload.get("mode")
        if action in _PENDING or (action == "run" and mode not in ("github", "local_project")):
            return _failure("unavailable", rev, "Действие пока недоступно.")
        if action not in ("load", "run", "dictate"):
            return _failure("unsupported", rev, "Неизвестное действие.")
        if action != "dictate" and payload["tab"] != "github":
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
                data = {"facts": result.facts, "summary": result.summary, "skipped": result.skipped}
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
            else:
                if not result.summary["eligible"]:
                    return _failure("unsupported", rev, "Нет подходящих файлов для проверки.")
                self._projects[mode] = project
                self._spans[mode] = result.spans
        return {"ok": True, "code": "done", "rev": project.rev, "data": data}

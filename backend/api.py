"""Python entry point for the dashboard."""

import asyncio
from collections.abc import Callable
from threading import Event, Lock

import httpx

from . import github

_PENDING = {"run", "dictate", "preview", "analyze", "propose", "link", "recheck", "export"}


def _failure(code: str, rev: str, message: str) -> dict:
    return {"ok": False, "code": code, "rev": rev, "data": {"message": message}}


class Engine:
    def __init__(self, *, transport: httpx.BaseTransport | None = None):
        self._transport = transport
        self._lock = Lock()
        self._current_load = None
        self._projects: dict[str, github.Project] = {}

    async def execute(
        self, action: str, payload: dict, emit: Callable[[dict], None], cancel: Event
    ) -> dict:
        """Return a v1 result for one dashboard operation."""
        rev = payload["rev"]
        if cancel.is_set():
            return _failure("cancelled", rev, "Операция отменена.")
        if action in _PENDING:
            return _failure("unavailable", rev, "Действие пока недоступно.")
        if action != "load":
            return _failure("unsupported", rev, "Неизвестное действие.")
        if payload["tab"] != "github":
            return _failure("needs_review", rev, "Загрузка доступна во вкладке GitHub.")

        # A previous worker may still be unwinding when the next load starts.
        token = object()
        with self._lock:
            self._current_load = token

        def cancelled() -> bool:
            return cancel.is_set() or self._current_load is not token

        try:
            project = await asyncio.to_thread(
                github.load,
                payload.get("url"),
                payload.get("authorized"),
                emit,
                cancelled,
                self._transport,
            )
        except github.LoadError as exc:
            return _failure(exc.code, rev, str(exc))

        with self._lock:
            if cancelled():
                return _failure("cancelled", rev, "Операция отменена.")
            self._projects["github"] = project
        return {
            "ok": True,
            "code": "done",
            "rev": project.rev,
            "data": {
                "file_count": len(project.files),
                "partial": project.partial,
                "skipped": project.skipped,
            },
        }

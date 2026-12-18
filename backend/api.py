"""Python entry point for the dashboard."""

from collections.abc import Callable
from threading import Event

_PENDING = {"load", "run", "dictate", "preview", "analyze", "propose", "link", "recheck", "export"}


def _failure(code: str, rev: str, message: str) -> dict:
    return {"ok": False, "code": code, "rev": rev, "data": {"message": message}}


class Engine:
    async def execute(
        self, action: str, payload: dict, emit: Callable[[dict], None], cancel: Event
    ) -> dict:
        """Return a v1 result for one dashboard operation."""
        rev = payload["rev"]
        if cancel.is_set():
            return _failure("cancelled", rev, "Операция отменена.")
        if action in _PENDING:
            return _failure("unavailable", rev, "Действие пока недоступно.")
        return _failure("unsupported", rev, "Неизвестное действие.")

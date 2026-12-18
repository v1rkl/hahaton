"""Read one public GitHub revision into memory. No checkout or execution."""

import io
import json
import re
import stat
import struct
import zipfile
import zlib
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import quote

import httpx

Cancelled = Callable[[], bool]
_ENCRYPTION_FLAGS = 0x0001 | 0x0040 | 0x2000
_MAX_DOWNLOAD = 15 * 1024**2
_MAX_DECLARED = 40 * 1024**2
_MAX_ENTRIES = 2_000
_MAX_FILES = 200
MAX_FILE_BYTES = 256 * 1024
_MAX_TOTAL = 5 * 1024**2

_URL = re.compile(
    r"https://github\.com/(?P<project>(?=[a-zA-Z0-9-]{1,39}/)"
    r"[a-zA-Z0-9]+(?:-[a-zA-Z0-9]+)*/(?P<repo>[a-zA-Z0-9_.-]{1,100}))"
)
CONFIG_NAME = "config.production.json"
SAMPLE_NAME = "audit.sample.jsonl"
_SOURCES = {
    "bash",
    "c",
    "cc",
    "cjs",
    "cpp",
    "cs",
    "css",
    "cts",
    "go",
    "h",
    "hpp",
    "html",
    "java",
    "js",
    "jsx",
    "kt",
    "mjs",
    "mts",
    "php",
    "py",
    "pyi",
    "rb",
    "rs",
    "scala",
    "sh",
    "sol",
    "sql",
    "svelte",
    "swift",
    "ts",
    "tsx",
    "vue",
}
_IGNORED = {
    ".cache",
    ".git",
    ".next",
    ".nuxt",
    ".pnpm",
    ".ssh",
    ".tox",
    ".venv",
    ".yarn",
    "__pycache__",
    "artifacts",
    "bower_components",
    "build",
    "cache",
    "coverage",
    "deps",
    "dist",
    "env",
    "node_modules",
    "out",
    "site-packages",
    "target",
    "third_party",
    "vendor",
    "venv",
}
_SECRET = re.compile(
    r"(^|[._-])(env|keys?|private_?key|secrets?|credentials?|id_rsa|id_ed25519|"
    r"id_ecdsa|id_dsa|pem|p12|pfx|keystore)([._-]|$)"
)


@dataclass
class Project:
    rev: str
    files: dict[str, bytes]
    partial: bool
    skipped: list[dict[str, str]]


class LoadError(Exception):
    """Only these public messages cross the dashboard boundary."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


class _NotFound(LoadError):
    """A missing default branch can indicate a new, empty repository."""


def _check_cancel(cancel: Cancelled) -> None:
    if cancel():
        raise LoadError("cancelled", "Загрузка отменена.")


def _check_status(response: httpx.Response, expected: int = 200) -> None:
    status = response.status_code
    if status == expected:
        return
    if status == 404:
        raise _NotFound("needs_review", "Публичный репозиторий или ревизия не найдены.")
    if status in (403, 429):
        raise LoadError("unavailable", "GitHub ограничил доступ. Повторите запрос позже.")
    if response.is_redirect:
        raise LoadError("needs_review", "Переадресация GitHub отклонена.")
    raise LoadError("error", "Не удалось получить данные от GitHub.")


def _fetch(client: httpx.Client, url: str, limit: int, cancel: Cancelled) -> bytes:
    _check_cancel(cancel)
    with client.stream("GET", url) as response:
        _check_cancel(cancel)
        _check_status(response)
        if response.headers.get("content-encoding", "identity").lower() != "identity":
            raise LoadError("needs_review", "Неожиданное кодирование ответа GitHub.")
        size = response.headers.get("content-length")
        if size is not None and (not size.isdecimal() or len(size) > 10 or int(size) > limit):
            raise LoadError("needs_review", "Превышен размер ответа GitHub.")
        body = bytearray()
        for block in response.iter_bytes():
            _check_cancel(cancel)
            if len(body) + len(block) > limit:
                raise LoadError("needs_review", "Превышен размер ответа GitHub.")
            body.extend(block)
        return bytes(body)


def _json(client: httpx.Client, url: str, cancel: Cancelled):
    try:
        return json.loads(_fetch(client, url, 1024**2, cancel))
    except (ValueError, RecursionError) as exc:
        raise LoadError("error", "Некорректный ответ GitHub.") from exc


def _metadata(client: httpx.Client, url: str, cancel: Cancelled) -> dict:
    data = _json(client, url, cancel)
    if not isinstance(data, dict):
        raise LoadError("error", "Некорректный ответ GitHub.")
    return data


def _resolve_revision(
    client: httpx.Client, api: str, project: str, progress: Callable, cancel: Cancelled,
    branch: str | None = None,
) -> str:
    progress("repository", project, 0)
    meta = _metadata(client, api, cancel)
    if (
        meta.get("private") is not False
        or meta.get("visibility", "public") != "public"
        or meta.get("full_name") != project
    ):
        raise LoadError("needs_review", "Нужна точная ссылка на публичный проект.")

    if branch is None:
        branch = meta.get("default_branch")
    if (
        not isinstance(branch, str)
        or not branch.isprintable()
        or any(p in ("", ".", "..") for p in branch.split("/"))
    ):
        raise LoadError("needs_review", "Не определена ветка по умолчанию.")
    progress("branch", branch, 1)
    try:
        head = _metadata(client, f"{api}/branches/{quote(branch, safe='')}", cancel)
    except _NotFound:
        # A README-only repository can also report size 0. Verify no refs exist.
        if meta.get("size") == 0:
            progress("branches", project, 1)
            if _json(client, f"{api}/branches?per_page=1", cancel) == []:
                raise LoadError(
                    "needs_review", "В репозитории нет коммитов. Прочитано исходников — 0."
                )
        raise
    commit = head.get("commit")
    rev = commit.get("sha") if isinstance(commit, dict) else None
    if (
        head.get("name") != branch
        or not isinstance(rev, str)
        or not re.fullmatch("[0-9a-f]{40}", rev)
    ):
        raise LoadError("needs_review", "Не удалось подтвердить SHA ветки.")
    return rev


def _archive_url(client: httpx.Client, api: str, project: str, rev: str, cancel: Cancelled) -> str:
    _check_cancel(cancel)
    with client.stream("GET", f"{api}/zipball/{rev}") as response:
        _check_cancel(cancel)
        _check_status(response, 302)
        # Compare the entire Location before issuing a second, independent GET.
        for endpoint in ("legacy.zip", "zip"):
            expected = f"https://codeload.github.com/{project}/{endpoint}/{rev}"
            if response.headers.get("location") == expected:
                return expected
        raise LoadError("needs_review", "Адрес архива не соответствует проекту и SHA.")


def load(
    url: str,
    authorized: bool,
    emit: Callable[[dict], None],
    cancel: Cancelled,
    transport: httpx.BaseTransport | None = None,
    *,
    branch: str | None = None,
) -> Project:
    _check_cancel(cancel)
    if authorized is not True:
        raise LoadError("declined", "Подтвердите право на загрузку проекта.")
    match = _URL.fullmatch(url) if isinstance(url, str) else None
    if not match or match["repo"] in (".", "..") or url.lower().endswith(".git"):
        raise LoadError("needs_review", "Нужна ссылка https://github.com/owner/repo.")
    if branch is not None and (
        not isinstance(branch, str)
        or not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_./-]{0,239}", branch)
        or ".." in branch
        or any(not part or part.startswith(".") or part.endswith((".", ".lock"))
               for part in branch.split("/"))
    ):
        raise LoadError("needs_review", "Некорректное имя ветки GitHub.")
    project = match["project"]
    api = f"https://api.github.com/repos/{project}"

    def progress(action: str, target: str, done: int, total: int = 4) -> None:
        _check_cancel(cancel)
        emit(
            {
                "agent": "Source",
                "action": action,
                "target": target,
                "status": "running",
                "done": done,
                "total": total,
            }
        )
        _check_cancel(cancel)

    try:
        with httpx.Client(
            transport=transport,
            follow_redirects=False,
            trust_env=False,
            timeout=10,
            headers={"Accept-Encoding": "identity", "User-Agent": "AEGIS"},
        ) as client:
            rev = _resolve_revision(client, api, project, progress, cancel, branch)
            progress("zipball", rev, 2)
            location = _archive_url(client, api, project, rev, cancel)
            progress("download", project, 3)
            body = _fetch(client, location, _MAX_DOWNLOAD, cancel)
    except (httpx.HTTPError, httpx.InvalidURL, UnicodeError) as exc:
        _check_cancel(cancel)
        raise LoadError("error", "Ошибка связи с GitHub.") from exc

    progress("inspect", project, 4)
    try:
        with zipfile.ZipFile(io.BytesIO(body)) as archive:
            entries = _validate(archive, body, cancel)
            return _read_sources(archive, entries, rev, progress, cancel)
    except (
        zipfile.BadZipFile,
        NotImplementedError,
        EOFError,
        ValueError,
        OSError,
        struct.error,
        zlib.error,
    ) as exc:
        raise LoadError("needs_review", "Повреждённый или неподдерживаемый ZIP.") from exc


def _validate(archive: zipfile.ZipFile, body: bytes, cancel: Cancelled) -> list[zipfile.ZipInfo]:
    entries = archive.infolist()
    if len(entries) > _MAX_ENTRIES or sum(e.file_size for e in entries) > _MAX_DECLARED:
        raise LoadError("needs_review", "Архив превышает 2 000 записей или 40 МиБ.")
    seen = set()
    roots = set()
    for entry in entries:
        _check_cancel(cancel)
        name = entry.orig_filename.removesuffix("/")
        if (
            entry.filename != entry.orig_filename
            or not name
            or "\\" in name
            or ":" in name
            or re.search(r"[\x00-\x1f\x7f]", name)
            or any(p in ("", ".", "..") for p in name.split("/"))
            or name in seen
        ):
            raise LoadError("needs_review", "Недопустимый или повторный путь в ZIP.")
        seen.add(name)
        root, sep, _ = entry.filename.partition("/")
        roots.add(root if sep else "")
        # zipfile looks at central directory flags. Check local encryption flags too.
        (local_flags,) = struct.unpack_from("<H", body, entry.header_offset + 6)
        kind = stat.S_IFMT(entry.external_attr >> 16)
        if (
            kind not in (0, stat.S_IFREG, stat.S_IFDIR)
            or (entry.flag_bits | local_flags) & _ENCRYPTION_FLAGS
            or entry.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
        ):
            raise LoadError("needs_review", "Недопустимый тип записи или шифрование ZIP.")
    if len(roots) > 1:
        raise LoadError("needs_review", "Несколько корневых каталогов в ZIP.")
    return [entry for entry in entries if not entry.is_dir()]


def _skip_reason(name: str) -> str | None:
    parts = name.lower().split("/")
    if any(part.startswith(".env") or part in _IGNORED or _SECRET.search(part) for part in parts):
        return "Excluded file"
    if parts[-1].endswith((".min.js", ".min.css", ".bundle.js")):
        return "Excluded file"
    if parts[-1] in (CONFIG_NAME, SAMPLE_NAME):
        return None
    if parts[-1].rpartition(".")[2] not in _SOURCES or "." not in parts[-1]:
        return "Not a source file"
    return None


def _read_sources(
    archive: zipfile.ZipFile,
    entries: list[zipfile.ZipInfo],
    rev: str,
    progress: Callable,
    cancel: Cancelled,
) -> Project:
    files = {}
    skipped = []
    partial = False
    budget = _MAX_TOTAL
    for index, entry in enumerate(entries, 1):
        _check_cancel(cancel)
        # GitHub wraps the repository in one directory named after the revision.
        name = entry.filename.partition("/")[2] or entry.filename
        reason = _skip_reason(name)
        if reason:
            skipped.append({"file": name, "reason": reason})
            continue

        if len(files) >= _MAX_FILES:
            reason = "200 file limit"
        elif entry.file_size > MAX_FILE_BYTES:
            reason = "Larger than 256 KiB"
        elif entry.file_size > budget:
            reason = "5 MiB limit"
        if reason:
            partial = True
            skipped.append({"file": name, "reason": reason})
            continue

        with archive.open(entry) as source:
            body = source.read(entry.file_size)
        if len(body) != entry.file_size:
            raise zipfile.BadZipFile("Truncated entry")
        budget -= len(body)
        reason = content_filter(body)
        if reason:
            skipped.append({"file": name, "reason": reason})
        else:
            files[name] = body
            progress("read", name, index, len(entries))
    return Project(rev, files, partial, skipped)


def content_filter(body: bytes) -> str | None:
    try:
        body.decode("utf-8")
    except UnicodeDecodeError:
        return "Non-UTF-8 file"
    if re.search(rb"[\x00-\x08\x0b\x0e-\x1f\x7f]", body):
        return "Binary file"
    if re.search(rb"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----", body):
        return "Excluded file"
    return None

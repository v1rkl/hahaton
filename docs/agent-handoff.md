# AEGIS · этап 02 · проверка кода, конфигурации и уведомлений

Codex продолжил работу в чистой `feat/agents` от `83dde77`. После `git fetch origin`
локальная и удалённая ветки совпадали. До изменений прошли 87 тестов. Новые
проверки сначала воспроизвели пропуск JSON и JSONL при импорте и ответ
`unavailable` на `run`.

## Что изменилось

- `backend/api.py` запускает `run` во вкладке GitHub. Режим `github` использует
  байты из успешного `load` при точном совпадении `rev`. Новый `run_id` допустим.
  Без подходящих файлов возвращается `unsupported`. Отмена и смена операции
  не публикуют частичный результат. Режим `local_project` доступен без загрузки.
- `backend/github.py` допускает два дополнительных имени в любых разрешённых
  подпапках. На них распространяются прежние фильтры и лимиты.
- `backend/source.py` проверяет Python через AST и JS/JSX/TS/TSX через Tree-sitter.
  LOG-DATA учитывает прямые аргументы. CONFIG проверяет верхний уровень
  `config.production.json`. У каждого файла есть событие Source. ID зависит
  от ревизии, правила, пути и диапазона. Исходники и диапазоны UTF-8
  `[start, end)` остаются в Python в `Engine._projects[mode]` и
  `Engine._spans[mode][id]`. В дашборд передаётся номер строки с единицы.
- `backend/replay.py` извлекает единственный однозначный литерал `ROLE_FIELDS`.
  ALERT-PATH сверяет четыре синтетические выдачи с ролью получателя.
  При неоднозначности `fields` и `actual` равны `null`, правка пути не предлагается.
  LOG-SAMPLE независимо проверяет до 100 физических строк суммарно по
  `audit.sample.jsonl`. Некорректные строки входят в лимит. Изменять историю
  журнала не предлагается. Проверка пути работает и без журнала.
- `summary.eligible` считает подходящие файлы среди переданных сканеру,
  `read` — успешно обработанные, `rules` — выполненные проверки. Лимиты импорта,
  ошибки разбора и неполное чтение журнала отражаются в `partial` и `skipped`.
  Загруженный код не исполняется. Grok API и роли Grok не менялись.
- Учебные данные лежат в `demo_project/alerts.py`, `demo_project/config.production.json`
  и `demo_project/audit.sample.jsonl`. Тесты находятся в `backend/tests/test_github.py`
  и `backend/tests/test_source.py`. Отчёт обновлён в `docs/agent-handoff.md`.

## Проверки

В корне клона выполнены `git status --short --branch`, `git remote get-url origin`,
`git log -3 --oneline` и `git fetch origin`.

```sh
source .venv/bin/activate
python --version
uv pip check
python -m pytest backend/tests -q
python -m pytest -q
python -m compileall -q backend
uvx --offline ruff check --no-cache backend demo_project
uvx --offline ruff format --check --no-cache --line-length 100 backend
```

Python 3.12.16. В обоих запусках pytest прошли 134 теста. Проверки зависимостей,
компиляции и Ruff прошли.

**Живой GitHub.** Для `https://github.com/v1rkl/hahaton` вызов `load` вернул
`done`, `file_count=0` и SHA `49ea0007ff32efa93ebacdcdd36ae080f1a90697`.
В `main` только README. Вызов `run(mode="github")` вернул `unsupported` с тем же
SHA до и после запуска локального примера. В `main` ничего не публиковалось.

**Только на тестовых данных.** Для прямой проверки Engine можно выполнить
из корня клона в активной среде следующую команду.

```sh
python - <<'PYTHON'
import asyncio
from threading import Event
from backend.api import Engine

payload = dict(run_id="demo", tab="github", rev="", mode="local_project", text="")
result = asyncio.run(Engine().execute("run", payload, print, Event()))
print(result["data"]["summary"])
for fact in result["data"]["facts"]:
    print(fact["rule"], fact["file"], fact["line"])
PYTHON
```

Обработано 3 из 3 файлов, пропусков нет. LOG-DATA указывает на `alerts.py:7`,
ALERT-PATH на `alerts.py:3`, CONFIG и LOG-SAMPLE на строку 1 своих файлов.
В копии замена только значения v2 на `subject.role` по сохранённому диапазону
изменила результат с `[1, 0, 0, 0]` на `[1, 1, 0, 0]`. Исчез только ALERT-PATH.
В тестах также проверены эмодзи перед аргументом, CRLF, комментарии, строки,
сложные выражения, чистый файл, неоднозначная схема, отмена и смена ревизии.

На ZIP с учебными файлами через `httpx.MockTransport` проверены `load` и `run`
в цепочке `Bridge.dispatch → Engine.execute → Bridge.poll` с мостом дашборда
из `2076272`. Получены четыре факта с файлами и строками, три события чтения
и выбранный ID. Реальное окно pywebview не запускалось.

## Ограничения и продолжение

В `2076272` интерфейс отправляет `mode="github"`. Мост без предварительной
загрузки возвращает `stale` и отклоняет смену непустой ревизии. Для отдельной
кнопки **Local project** дашборду нужен новый запуск с пустым `rev` без привязки
к URL и SHA GitHub. В ответе Engine возвращает SHA-256 учебных файлов,
`summary.source="demo_project/"` и пути с этим префиксом. Файлы `frontend/`
не менялись. Код дашборда и рабочую ветку не объединяли.

Следующий этап разработки — `03-Mazed.txt`. Сборка M и таймеры не запускались.

---

# AEGIS · этап 01 · Engine и импорт GitHub

Codex работал в `feat/agents` от `origin/main` на `49ea000`. Первый коммит
`ea2ecb6` закрепил контракт и точку входа после 17 успешных тестов интерфейса.
Следующий коммит добавляет загрузку и проверки. Ветка дашборда и файлы
`frontend/` не изменялись.

## Результат

- `backend/__init__.py`, `backend/api.py` и `docs/interface.md` задают интерфейс v1.
  Дашборд создаёт один `Engine()` и передаёт отдельный `threading.Event` каждой
  операции. Отменённая, ошибочная или вытесненная загрузка не заменяет проект.
- `backend/github.py` проверяет согласие, канонический URL и публичность проекта.
  HTTPX получает ветку по умолчанию и SHA, затем проверяет адрес ZIP на
  codeload.github.com для того же проекта и SHA. Исходники и ревизия остаются
  в памяти Python. Нет локального сервера, распаковки на диск, запуска кода
  или установки зависимостей загруженного проекта.
- В `data` передаются `file_count`, `partial` и `skipped`. Каждый пропуск содержит
  относительное имя `file` и причину `reason`. События `Source` описывают
  сетевые шаги, проверку архива и чтение принятых исходников.
- `.gitignore` и `backend/requirements.txt` задают исключения и шесть версий
  зависимостей. Тесты находятся в `backend/tests/test_api.py` и
  `backend/tests/test_github.py`. Итоги этапа записаны в `docs/agent-handoff.md`.

## Проверки

В корне клона выполнены `git status --short --branch`, `git remote get-url origin`,
`git log -3 --oneline`, `git fetch origin` и `git switch -c feat/agents origin/main`.

```sh
uv venv --python 3.12
source .venv/bin/activate
uv pip install -r backend/requirements.txt
uv pip check
python -m pytest backend/tests -q
python -m pytest -q
python -m compileall -q backend
uvx --offline ruff check --no-cache backend
```

Python 3.12.16. Оба запуска pytest дали по 87 пройденных тестов.
Проверки зависимостей, компиляции и Ruff прошли.

**Живой GitHub.** Вызван `await Engine().execute("load", payload, events.append, Event())`
с `tab="github"`, новым `run_id`, пустым `rev`, `authorized=True` и ссылкой
`https://github.com/v1rkl/hahaton`. Получен `done` для `main`, ревизия
`49ea0007ff32efa93ebacdcdd36ae080f1a90697` совпала с `git rev-parse origin/main`.
Прочитано 0 исходников, `partial=false`. Единственный пропуск — `README.md`.
Получены события `repository`, `branch`, `zipball`, `download`, `inspect`.
Событий чтения и подставных файлов нет.

**Только на тестовых данных.** Через `httpx.MockTransport` и ZIP в памяти
проверены загрузка исходников, ветка со слешем, отсутствие коммитов, отказы
без согласия, подмена адреса и SHA, 404, 403/429, сетевые ошибки, отмена,
запоздалый результат, фильтры, лимиты и повреждённые или опасные архивы.
Окно pywebview и совместный запуск с дашбордом не проверялись.

## Ограничения и продолжение

- `authorized=true` — подтверждение права пользователем. Без авторизации
  GitHub нельзя удостоверить владельца. Токены не используются.
- ZIP ограничен 15 МиБ при передаче, 40 МиБ объявленного объёма и 2 000
  записей. Превышение отклоняет загрузку. Лимит чтения — 200 исходников
  UTF-8 по 256 КиБ, до 5 МиБ суммарно. При пропуске из-за этих лимитов
  `partial=true`. Обычные исключения перечисляются в `skipped`.
- Для JSON действует предел 1 МиБ на ответ. Отмена проверяется между
  сетевыми блоками и записями. Ожидающий сетевой вызов может задержать
  отмену до тайм-аута HTTPX в 10 секунд.
- При подтверждённом отсутствии веток нет SHA. Возвращается `needs_review`
  с сообщением о нулевом охвате. Для коммита без исходников возвращается
  `done` с `file_count=0`. В просмотренной версии дашборда нулевое значение
  скрывается в строке охвата, его можно проверить в данных вкладки.
- Остальные действия v1 пока возвращают `unavailable`. Неизвестные команды
  дают `unsupported`. Выбор Grok API и роли Grok сохранены для следующих этапов.

Следующий шаг — новая сессия Codex с файлом `02-Code-Replay.txt`.

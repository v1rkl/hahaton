# ОБЩАЯ ГРАНИЦА МЕЖДУ МОДУЛЯМИ  •  v1

Один процесс Python 3.12. HTML/CSS/JS в окне pywebview. Локальный HTTP-сервер
не нужен. Для GitHub, Grok, живого Fuji и LiveKit нужны исходящие соединения.

JS → frontend/bridge.py → backend/api.py → события и итог → дашборд.
Бэкенд дашборда владеет окнами, состоянием и правами. Бэкенд агентов
владеет данными проекта, анализом, внешними вызовами и проверкой правки.

Единственная точка подключения движка из Python

    from backend.api import Engine
    engine = Engine()
    result = await engine.execute(action, payload, emit, cancel)

action — строка. payload — словарь, всегда включает run_id, tab и rev.
tab = github | web3. rev пуст до загрузки, затем SHA коммита, SHA-256 файла
или хеш транзакции. run_id выдаёт дашборд при новой проверке. Для уточнений,
правок и повторного теста сохраняется тот же run_id.
emit(event) — обычная функция, принимает словарь из любого потока.
При смене вкладки её последний run_id и rev сохраняются. Результат
принимает только запустившая его вкладка. Проверку актуальности выполняет
дашборд по паре run_id и номеру операции, включая команды одной проверки.
cancel — threading.Event для конкретной операции. Проверять is_set().
Одновременно активна одна операция. Новый запуск отсекает поздние ответы.

Пример события от Engine

    {"agent":"Source","action":"read","target":"app.py","status":"running","done":3,"total":8}

Дашборд дописывает seq, run_id, tab, rev и elapsed_ms. Счётчик seq сквозной.
Пример результата, здесь приведён один учебный сигнал

    {"ok":true,"code":"done","rev":"abc","data":{"facts":[{"id":"f1","rule":"LOG-DATA","file":"app.py","line":7,"message":"Review email logging"}],"summary":{"read":8},"skipped":[]}}

При ошибке

    {"ok":false,"code":"needs_review","rev":"abc","data":{"message":"Check input"}}

Другие коды — cancelled, unsupported, declined, unavailable, error.
Операция done может вернуть замечания. Это статус выполнения.

Действия Engine. После стрелки перечислены поля result["data"].

    load      {url, authorized:true}              → file_count, partial, skipped
    run       {mode, text}                        → facts, summary, skipped
              Для связи вкладок нужны summary.fields у GitHub и
              summary.linkable у Fuji. При отсутствии это null и false.
              mode = github | solidity | fuji | recorded | local_project
              Для solidity добавить name, body (bytes только внутри Python).
              Для fuji добавить tx. Для recorded используется запись Fuji.
    dictate   {}                                  → text, только черновик
    preview   {id, text}                          → safe_payload
    analyze   {id, text, consent:true}            → id, reason
    propose   {id, provider, consent}             → id, digest, diff_preview, source
              provider = grok | local. Для Grok требуется согласие.
    link      {project_rev, tx_rev}               → indices, expected, actual
              Вызывается из GitHub после Web3. Хранить обе ревизии.
    recheck   {id, digest}                        → passed, before, after, expected
    export    {id, digest}                        → patch_bytes (только Python)

cancel, poll, share, join и review обрабатывает frontend/. Ключи, исходники,
байты патча и локальные пути в общую комнату не отправлять. Новая ревизия
аннулирует связанную проверку и старое согласование. Изменения этого раздела
сначала согласовываются между разработчиками. Владелец backend/ фиксирует
их в docs/interface.md.

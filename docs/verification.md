# Перевірка перед публікацією

## Автоматичні перевірки

Команди виконуються з кореня репозиторію. Тести використовують тимчасові
каталоги, SQLite та локальні/mock HTTP API; реальні секрети не потрібні.

```bash
docker build --target test -t kpi-meeting-recorder:test .
docker run --rm --network none kpi-meeting-recorder:test
docker run --rm --network none --entrypoint python kpi-meeting-recorder:test -m pip check
.venv/bin/ruff check kpi_recorder tests scripts deploy
.venv/bin/ruff format --check kpi_recorder tests scripts deploy
docker compose config --quiet
python3 scripts/check_secrets.py
```

Остання команда читає Git index, тому локально виконується після `git add`.
CI повторює build, lint, тести, pip check, перевірку секретів і синтаксису
JS/shell. Успішний локальний запуск не означає, що віддалений CI вже завершився.

## Інтеграційні сценарії

BBB: справжні Chromium, Xvfb, PulseAudio та FFmpeg на локальній тестовій
сторінці, без доступу до мережі:

```bash
docker compose build bbb
docker run --rm --init --network none --shm-size=1g \
  -v "$PWD/scripts:/app/scripts:ro" \
  --entrypoint bash kpi-meeting-recorder-bbb /app/bbb-entrypoint.sh python /app/scripts/smoke_bbb.py
```

Vexa: `scripts/smoke_vexa.py` разом із `smoke_vexa_browser.js` перевіряють
локальний Vexa API (план без auto_join, читання й видалення), запуск браузера
та реальний екран/звук/FFmpeg. Стан конференції для захоплення синтетичний.
Запускати лише на вільному worker; тест не входить у зовнішню конференцію.
`scripts/smoke_meet_presence.cjs` перевіряє DOM-лічильник на тестових сторінках.

Контракт розкладу перевіряється з checkout його backend, змонтованим
read-only; API та SQLite запускаються локально в тимчасовому каталозі:

```bash
SCHEDULE_BACKEND_DIR=/path/to/student-schedule/transcription_service
docker run --rm --network none -e PYTHONPATH=/app:/schedule \
  -v "$PWD/scripts:/app/scripts:ro" \
  -v "$SCHEDULE_BACKEND_DIR:/schedule:ro" \
  --entrypoint python kpi-meeting-recorder:test /app/scripts/smoke_schedule_contract.py
```

Сценарій перевіряє resolve коду, збережений occurrence, multipart upload
після прострочення коду, пошук матеріалу та його лічильник. Продакшн БД,
реальний розклад і транскрипція не змінюються.

Для порівняння звичайних діалогів зі знімком до змін:

```bash
.venv/bin/python scripts/compare_refactor.py /path/to/before
```

Порівнюються 15 сценаріїв / 90 updates: payload, entities, кнопки, фото,
сесії, jobs, offset і завершення inbox. Це вибіркова перевірка сумісності.

## Результат цього оновлення

Виконано 06.09.2026:

- **151 тест пройшов** у свіжому Docker test image, без мережі.
- Ruff lint і перевірка форматування пройшли, включно з командами CI
  на read-only mount; `pip check` не знайшов порушених залежностей.
- Compose config, синтаксис shell/JS та перевірка staged diff пройшли.
- Порівняння з кодом до виправлень: ідентичні 15 діалогів / 90 updates.
- Аргументи FFmpeg для BBB і Vexa та налаштування дисплея/звуку Vexa
  збігаються зі знімком до структурного рефакторингу.
- BBB smoke: гостьове ім’я, пароль, consent, відео зі звуком і завершення
  на синтетичній сторінці — успішно.
- Vexa smoke: локальний план/read/delete без входу, реальні браузер,
  екран, звук і MP4 — успішно. Частота тестового звуку 440 Hz.
- Meet DOM: 10 випадків, публікація лічильника в Chromium та ігнорування
  іншої конференції — успішно.
- Контракт backend розкладу: завантаження після expiry короткого коду,
  правильний occurrence, знаходження матеріалу і лічильник 1 — успішно.
- Git index перевірено на типові секрети, runtime-файли й збіги з чинними
  приватними значеннями `.env`; збігів немає.

Реальні конференції під час цих перевірок не запускалися. Результат
синтетичного відео не є вимірюванням якості чи розміру годинної лекції.
Віддалений результат GitHub Actions окремо не підтверджений.

## Оновлення продакшену

Перед оновленням перевірено відсутність активних jobs і реальних Vexa bots,
зупинено polling та створено узгоджену резервну копію SQLite через backup API.
Після canary-перевірки оновлено всі 8 Vexa workers, BBB і бота.

- Усі 10 контейнерів застосунку healthy; PostgreSQL і MinIO також healthy.
- SHA-256 усіх 61 Python/PNG файлів у кожному контейнері збігається з checkout.
- SQLite quick_check: `ok`; міграція схеми 2 застосована, чинні jobs збережені.
- Незавершених jobs, pending outbox і failed inbox/outbox під час перевірки немає.
- Ліміти: 8 загальних/користувацьких завдань, 7200 секунд; фото help збережене.
- У журналах після оновлення не виявлено ERROR, Traceback або перезапусків циклів.

Це перевірка запуску, цілісності стану та локальних інтеграцій. Реальний
наскрізний запис нової конференції після rollout не виконувався.
Межі аудиту й зовнішні обмеження: [audit-2026-09-06.md](audit-2026-09-06.md).

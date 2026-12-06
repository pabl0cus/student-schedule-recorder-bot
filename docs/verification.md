# Локальні перевірки

Тести використовують синтетичні запрошення, HTTP mocks та тимчасові SQLite
і медіафайли. Docker вимикає зовнішню мережу для запуску тестів.

```bash
docker build --target test -t recorder:test .
docker run --rm --network none recorder:test
docker run --rm --network none --entrypoint python recorder:test -m pip check
docker run --rm --network none -v "$PWD:/work:ro" -w /work \
  --entrypoint ruff recorder:test check --no-cache kpi_recorder tests scripts deploy
docker run --rm --network none -v "$PWD:/work:ro" -w /work \
  --entrypoint ruff recorder:test format --no-cache --check kpi_recorder tests scripts deploy
python3 scripts/check_secrets.py
```

Перевірка секретів читає індекс Git. Запускай її після додавання змін до індексу.
CI також перевіряє Compose із синтетичним оточенням та синтаксис JS і shell.
Тести форуму перевіряють підтвердження в особистому чаті, `/hide` після
перезапуску, відкликання маршруту після постановки в чергу та перехід на
посилання за лімітом MP4. HTTP mock для розкладу перевіряє заголовок
`Idempotency-Key` і відповіді 200, 201 та 409.

## Додаткові локальні сценарії

Контракт API можна перевірити з окремим checkout Student Schedule. Python
запускає backend на loopback із тимчасовою БД, синтетичним розкладом та
синтетичним MP4. Перевіряються вибір пари за групою, розв’язання коду, завантаження після його спливу
та поява відео в матеріалах. [Student Schedule](https://github.com/pabl0cus/student-schedule)

```bash
SCHEDULE_BACKEND_DIR=/path/to/student-schedule/transcription_service
docker run --rm --network none -e PYTHONPATH=/app:/schedule \
  -v "$PWD/scripts:/app/scripts:ro" \
  -v "$SCHEDULE_BACKEND_DIR:/schedule:ro" \
  --entrypoint python recorder:test /app/scripts/smoke_schedule_contract.py
```

Синтетичний BBB smoke використовує справжні Chromium, Xvfb, PulseAudio та
FFmpeg. Запускай у середовищі, де Chromium може створити пісочницю.

```bash
docker build -f Dockerfile.bbb -t recorder:bbb-test .
docker run --rm --init --network none --shm-size=1g \
  -v "$PWD/scripts:/app/scripts:ro" \
  --entrypoint bash recorder:bbb-test /app/bbb-entrypoint.sh python /app/scripts/smoke_bbb.py
```

Автоматичні перевірки підтверджують роботу з локальними контрактами.
Допуск, сторінки входу та якість запису реальних конференцій залежать
від провайдера й налаштувань організатора.

"""Read-only integration check. Does not upload a recording or send Telegram messages."""

import asyncio
import sys

import httpx

from kpi_recorder.clients import Schedule
from kpi_recorder.config import Settings
from kpi_recorder.parsing import lesson_code


async def main():
    code = lesson_code(sys.argv[1] if len(sys.argv) > 1 else "8849")
    async with httpx.AsyncClient(timeout=20) as client:
        lesson = await Schedule(Settings.from_env(), client).resolve(code)
    print(f"#{code}: {lesson['lesson_title']}")
    print(f"Дата: {lesson['recorded_at']}; тиждень: {lesson['week_start']}")
    print(f"Постійний ключ: {lesson['upload_fields']['lesson_key']}")
    print("GET /lesson-codes успішний. Завантаження файлу цим тестом не перевіряється.")


if __name__ == "__main__":
    asyncio.run(main())

from __future__ import annotations

import logging
from contextlib import asynccontextmanager, closing

import httpx
from fastapi import FastAPI, HTTPException

from .config import Settings
from .persistence.locking import process_lock
from .service import Service
from .store import Store


def create_app(settings: Settings | None = None, *, run_workers: bool = True) -> FastAPI:
    settings = settings or Settings.from_env()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if run_workers:
            settings.validate()
        settings.data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        # httpx INFO logging includes Telegram tokens in the URL.
        logging.getLogger("httpx").setLevel(logging.WARNING)
        logging.getLogger("httpcore").setLevel(logging.WARNING)
        with process_lock(settings.data_dir, "service.lock"):
            with closing(Store(settings.data_dir / "bot.sqlite3")) as store:
                app.state.store = store
                async with httpx.AsyncClient(timeout=30) as client:
                    service = Service(settings, store, client)
                    app.state.service = service
                    try:
                        if run_workers:
                            service.start()
                        yield
                    finally:
                        await service.close()

    app = FastAPI(title="KPI meeting recorder", lifespan=lifespan, docs_url=None, redoc_url=None)

    @app.get("/healthz")
    async def health():
        if run_workers and (
            app.state.service.background_errors or any(task.done() for task in app.state.service.background)
        ):
            raise HTTPException(503, "Background worker stopped")
        app.state.store.db.execute("SELECT 1")
        return {"status": "ok"}

    return app

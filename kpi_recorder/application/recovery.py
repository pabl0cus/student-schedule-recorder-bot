"""Existing retry and reconciliation policy, isolated from normal job transitions."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable

from ..integrations.errors import RemoteError
from ..parsing import UserError
from ..store import Store

logger = logging.getLogger("kpi_recorder.service")


def handle_job_error(
    job_id: str, original_state: str, exc: Exception, *, store: Store, announce: Callable
) -> None:
    current = store.job(job_id)
    # A concurrent cancellation must not be overwritten by a late response.
    if original_state == "queued" and current["state"] != "creating":
        return
    if original_state == "stop_requested" and current["state"] != "stop_requested":
        return
    if original_state == "queued" and isinstance(exc, RemoteError) and exc.status in (409, 429):
        current.update(state="queued", next_attempt=time.time() + (exc.retry_after or 10))
        store.put_job(current)
        return
    if original_state == "queued":
        if isinstance(exc, UserError) or (
            isinstance(exc, RemoteError) and (400 <= exc.status < 500 or exc.status == 507)
        ):
            current.update(state="failed", error=str(exc))
            announce(
                current,
                "create_failed",
                "Не вдалося підключитися. Перевір посилання, пароль "
                "і налаштування провайдера. Надішли код пари, щоб спробувати знову.",
            )
        else:
            # Reconcile via the worker's persistent job ID after a lost response.
            current.update(state="create_unknown", next_attempt=time.time() + 30)
    elif original_state in ("ready", "stop_requested"):
        current["attempts"] = current.get("attempts", 0) + 1
        current["retry_upload"] = original_state == "ready"
        current["error"] = (
            str(exc) if isinstance(exc, (UserError, RemoteError)) else "Тимчасова помилка обробки."
        )
        if original_state == "stop_requested":
            # A failed leave request does not mean the bot has actually left.
            permanent = isinstance(exc, UserError) or (
                isinstance(exc, RemoteError) and 400 <= exc.status < 500 and exc.status not in (408, 429)
            )
            if permanent and current["attempts"] >= 3:
                current.update(state="needs_review", resume_state=original_state)
                announce(current, "needs_review", "Не вдалося підтвердити вихід. Потрібна перевірка worker.")
            else:
                current.update(state="stop_requested", next_attempt=time.time() + 60)
                announce(current, "stop_retry", "Провайдер ще не підтвердив вихід. Повторюю запит.")
        elif current["attempts"] >= 5 or isinstance(exc, UserError):
            current["state"] = "failed"
            announce(
                current,
                f"failed:{current['attempts']}",
                current["error"],
            )
        else:
            current["state"] = original_state
            current["next_attempt"] = time.time() + min(900, 60 * 2 ** current["attempts"])
            announce(current, "retrying", "Обробка затримується. Автоматично повторю спробу.")
    else:
        failures = current.get("recovery_failures", 0) + 1
        current["recovery_failures"] = failures
        permanent = isinstance(exc, UserError) or (
            isinstance(exc, RemoteError) and 400 <= exc.status < 500 and exc.status not in (408, 429)
        )
        if permanent and failures >= 3:
            current.update(
                state="needs_review",
                resume_state=original_state,
                error="Не вдалося перевірити збережене підключення. Потрібна перевірка worker.",
            )
            announce(current, "needs_review", current["error"])
        else:
            current["next_attempt"] = time.time() + min(900, 30 * 2 ** min(failures - 1, 5))
            if failures == 5:
                announce(
                    current,
                    "recovery_delayed",
                    "Worker тимчасово недоступний. Відновлюю збережене підключення.",
                )
    store.put_job(current)
    logger.warning("Job %s at %s: %s", job_id, original_state, type(exc).__name__)

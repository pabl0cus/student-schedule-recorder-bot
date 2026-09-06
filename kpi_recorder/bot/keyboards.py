"""Inline actions; callback values remain stable across deployments."""

from __future__ import annotations


def button(text: str, callback: str) -> dict:
    return {"text": text, "callback_data": callback}


def navigation(session: dict | None = None) -> list:
    if session and session.get("id"):
        return [[button("✕ Скасувати", f"s:{session['id']}:cancel")]]
    return [[button("🎬 Записати пару", "nav:new")]]


def job_actions(job: dict) -> list:
    code = job["lesson"]["code"]
    if job["state"] == "needs_review":
        return [[button(f"↻ Перевірити стан #{code}", f"recover:{job['id']}")]]
    if job["state"] in ("queued", "active"):
        return [[button(f"⏹ Завершити #{code}", f"stop:{job['id']}")]]
    if job["state"] == "failed" and job.get("retry_upload"):
        return [[button(f"↻ Повторити завантаження #{code}", f"retry:{job['id']}")]]
    return []

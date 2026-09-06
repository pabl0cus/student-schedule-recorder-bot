"""Per-update dialogue state. Persistence belongs to Conversation.handle."""

from __future__ import annotations

from dataclasses import dataclass, field

from ..clients import Schedule
from ..config import Settings
from ..store import Store
from .keyboards import button

Reply = tuple[dict, str, list | None, list[dict]]


@dataclass
class DialogueContext:
    settings: Settings
    store: Store
    schedule: Schedule
    session: dict
    user_id: int
    chat_id: int
    jobs: list[dict] = field(default_factory=list)

    def reply(self, text: str, buttons: list | None = None) -> Reply:
        return self.session, text, buttons, self.jobs

    def controls(self, options: list[tuple[str, str]]) -> list:
        return [[button(label, f"s:{self.session['id']}:{action}")] for label, action in options]

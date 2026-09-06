"""HTTP request contract shared by recording workers."""

from pydantic import BaseModel, Field

from ..config import HARD_RECORDING_LIMIT_SECONDS


class JoinRequest(BaseModel):
    url: str = Field(min_length=10, max_length=8192)
    password: str | None = Field(default=None, max_length=128)
    bot_name: str = Field(min_length=1, max_length=100)
    max_seconds: int = Field(ge=30, le=HARD_RECORDING_LIMIT_SECONDS)

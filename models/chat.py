"""Chat history models (AI assistant conversations saved on this computer)."""

from __future__ import annotations

import datetime as dt
from typing import Any, Literal

from pydantic import Field

from models.base import DomainModel


class ChatTable(DomainModel):
    """A data table shown under an answer ("Data used for this answer")."""

    title: str
    columns: list[str] = Field(default_factory=list)
    rows: list[list[Any]] = Field(default_factory=list)


class ChatReport(DomainModel):
    """An Excel report generated for an answer, kept so it can be downloaded again later."""

    title: str
    filename: str
    content_b64: str


class ChatMessage(DomainModel):
    role: Literal["user", "assistant"]
    content: str = ""
    created_at: dt.datetime = Field(default_factory=dt.datetime.now)
    meta: str | None = None
    warning: str | None = None
    tables: list[ChatTable] = Field(default_factory=list)
    report: ChatReport | None = None


class Conversation(DomainModel):
    id: str
    title: str
    created_at: dt.datetime = Field(default_factory=dt.datetime.now)
    updated_at: dt.datetime = Field(default_factory=dt.datetime.now)
    messages: list[ChatMessage] = Field(default_factory=list)

    @property
    def question_count(self) -> int:
        return sum(1 for m in self.messages if m.role == "user")

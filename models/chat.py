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


class ChatAction(DomainModel):
    """A change the assistant prepared in the HR system (e.g. a manual attendance entry) and its outcome."""
    id: str
    kind: Literal["add_attendance"] = "add_attendance"
    # pending -> saved | cancelled | failed | expired;  invalid = refused by the HR system's checks
    status: Literal["pending", "saved", "cancelled", "failed", "expired", "invalid"] = "pending"
    details: list[list[str]] = Field(default_factory=list)  # [label, value] rows shown to the user
    payload: dict[str, Any] = Field(default_factory=dict)  # the request sent to the HR API
    result: str | None = None
    created_at: dt.datetime = Field(default_factory=dt.datetime.now)


class ChatMessage(DomainModel):
    role: Literal["user", "assistant"]
    content: str = ""
    created_at: dt.datetime = Field(default_factory=dt.datetime.now)
    meta: str | None = None
    warning: str | None = None
    tables: list[ChatTable] = Field(default_factory=list)
    report: ChatReport | None = None
    action: ChatAction | None = None
    clarify_options: list[str] = Field(default_factory=list)  # quick-reply chips for a clarifying question


class Conversation(DomainModel):
    id: str
    title: str
    created_at: dt.datetime = Field(default_factory=dt.datetime.now)
    updated_at: dt.datetime = Field(default_factory=dt.datetime.now)
    messages: list[ChatMessage] = Field(default_factory=list)

    @property
    def question_count(self) -> int:
        return sum(1 for m in self.messages if m.role == "user")

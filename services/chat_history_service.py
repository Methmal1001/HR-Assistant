"""Chat history: create, save, list, group and delete AI assistant conversations."""

from __future__ import annotations

import base64
import datetime as dt
import json
import re
import uuid
from collections.abc import Callable, Iterable

import pandas as pd

from models.chat import ChatMessage, ChatReport, ChatTable, Conversation
from repositories.chat_repository import ChatRepository

TITLE_MAX = 60
DATE_GROUPS = ("Today", "Yesterday", "Previous 7 days", "Previous 30 days", "Older")


def make_title(question: str) -> str:
    """A short conversation title from its first question."""
    text = re.sub(r"\s+", " ", question or "").strip()
    if not text:
        return "New chat"
    text = text[0].upper() + text[1:]
    return text if len(text) <= TITLE_MAX else text[: TITLE_MAX - 1].rstrip() + "…"


def table_to_model(title: str, df: pd.DataFrame) -> ChatTable:
    data = json.loads(df.to_json(orient="split", date_format="iso", default_handler=str))
    return ChatTable(title=title, columns=[str(c) for c in data["columns"]], rows=data["data"])


def table_to_frame(table: ChatTable) -> pd.DataFrame:
    return pd.DataFrame(table.rows, columns=table.columns)


def report_bytes(report: ChatReport) -> bytes:
    return base64.b64decode(report.content_b64)


class ChatHistoryService:
    def __init__(self, repository: ChatRepository, today: Callable[[], dt.date] = dt.date.today) -> None:
        self.repository = repository
        self._today = today

    # --- queries ---------------------------------------------------------------
    def list(self) -> list[Conversation]:
        """All saved conversations, most recently updated first."""
        return sorted(self.repository.list_all(), key=lambda c: c.updated_at, reverse=True)

    def get(self, conversation_id: str) -> Conversation | None:
        return self.repository.get(conversation_id)

    def grouped(self, conversations: Iterable[Conversation] | None = None) -> list[tuple[str, list[Conversation]]]:
        """Conversations grouped by last activity: Today, Yesterday, Previous 7 days, ..."""
        today = self._today()
        groups: dict[str, list[Conversation]] = {name: [] for name in DATE_GROUPS}
        for conv in self.list() if conversations is None else conversations:
            age = (today - conv.updated_at.date()).days
            name = ("Today" if age <= 0 else "Yesterday" if age == 1 else "Previous 7 days" if age <= 7
                    else "Previous 30 days" if age <= 30 else "Older")
            groups[name].append(conv)
        return [(name, items) for name, items in groups.items() if items]

    # --- changes ---------------------------------------------------------------
    def start(self, first_question: str) -> Conversation:
        now = dt.datetime.now()
        return Conversation(id=uuid.uuid4().hex, title=make_title(first_question), created_at=now, updated_at=now)

    def save(self, conversation: Conversation) -> None:
        conversation.updated_at = dt.datetime.now()
        self.repository.save(conversation)

    def delete(self, conversation_id: str) -> bool:
        return self.repository.delete(conversation_id)

    def delete_all(self) -> int:
        count = 0
        for conv in self.repository.list_all():
            count += bool(self.repository.delete(conv.id))
        return count

    # --- message builders --------------------------------------------------------
    @staticmethod
    def user_message(text: str) -> ChatMessage:
        return ChatMessage(role="user", content=text)

    @staticmethod
    def assistant_message(content: str, *, tables=(), report=None, report_data: bytes | None = None,
                          meta: str | None = None, warning: str | None = None,
                          clarify_options: list[str] | None = None) -> ChatMessage:
        """Build an assistant message from an AI answer (tables are `DataTable`s with .title and .data)."""
        saved_report = None
        if report is not None and report_data:
            saved_report = ChatReport(title=report.title, filename=report.filename,
                                      content_b64=base64.b64encode(report_data).decode("ascii"))
        return ChatMessage(
            role="assistant", content=content, meta=meta, warning=warning, report=saved_report,
            tables=[table_to_model(t.title, t.data) for t in tables],
            clarify_options=list(clarify_options or []),
        )

"""Chat history: storage, grouping, round-tripping tables and reports, safety checks."""

import datetime as dt
from types import SimpleNamespace

import pandas as pd
import pytest

from repositories.chat_repository import ChatHistoryError, JsonChatRepository
from services.chat_history_service import (
    ChatHistoryService, make_title, report_bytes, table_to_frame,
)


@pytest.fixture()
def chats(tmp_path):
    return ChatHistoryService(JsonChatRepository(tmp_path / "chats"), today=lambda: dt.date(2026, 12, 11))


def test_make_title():
    assert make_title("  who is   absent\ntoday? ") == "Who is absent today?"
    assert make_title("") == "New chat"
    long = make_title("x" * 200)
    assert len(long) == 60 and long.endswith("…")


def test_save_list_get_delete(chats):
    conv = chats.start("How many employees are on leave?")
    conv.messages.append(chats.user_message("How many employees are on leave?"))
    conv.messages.append(chats.assistant_message("Three employees are on leave.", meta="test"))
    chats.save(conv)

    listed = chats.list()
    assert [c.id for c in listed] == [conv.id]
    loaded = chats.get(conv.id)
    assert loaded.title == "How many employees are on leave?"
    assert [m.role for m in loaded.messages] == ["user", "assistant"]
    assert loaded.question_count == 1

    assert chats.delete(conv.id) is True
    assert chats.list() == [] and chats.get(conv.id) is None
    assert chats.delete(conv.id) is False


def test_list_is_most_recent_first_and_delete_all(chats):
    first, second = chats.start("first"), chats.start("second")
    chats.save(first)
    chats.save(second)
    assert [c.title for c in chats.list()] == ["Second", "First"]
    assert chats.delete_all() == 2
    assert chats.list() == []


def test_grouping_by_last_activity(chats):
    def conv(days_ago):
        c = chats.start(f"{days_ago} days ago")
        c.updated_at = dt.datetime(2026, 12, 11, 9) - dt.timedelta(days=days_ago)
        return c

    groups = chats.grouped([conv(0), conv(1), conv(5), conv(20), conv(90)])
    assert [name for name, _ in groups] == ["Today", "Yesterday", "Previous 7 days", "Previous 30 days", "Older"]


def test_tables_and_reports_survive_a_round_trip(chats):
    df = pd.DataFrame({"Employee": ["A. Perera"], "Date": [dt.date(2026, 12, 10)], "Rate": [96.5]})
    table = SimpleNamespace(title="Absent today", data=df)
    report = SimpleNamespace(title="Daily Attendance Report", filename="daily.xlsx")
    conv = chats.start("report please")
    conv.messages.append(chats.assistant_message("Here it is", tables=[table], report=report,
                                                 report_data=b"PK\x03\x04data"))
    chats.save(conv)

    msg = chats.get(conv.id).messages[0]
    restored = table_to_frame(msg.tables[0])
    assert list(restored.columns) == ["Employee", "Date", "Rate"]
    assert restored.iloc[0]["Employee"] == "A. Perera" and restored.iloc[0]["Rate"] == 96.5
    assert msg.report.filename == "daily.xlsx" and report_bytes(msg.report) == b"PK\x03\x04data"


def test_invalid_ids_are_rejected(chats):
    with pytest.raises(ChatHistoryError):
        chats.get("../../data/employees")
    with pytest.raises(ChatHistoryError):
        chats.delete("..\\secrets")


def test_corrupt_files_are_skipped(chats, tmp_path):
    good = chats.start("good")
    chats.save(good)
    (tmp_path / "chats" / ("0" * 32 + ".json")).write_text("{not json", encoding="utf-8")
    assert [c.id for c in chats.list()] == [good.id]


def test_missing_folder_means_empty_history(tmp_path):
    service = ChatHistoryService(JsonChatRepository(tmp_path / "does-not-exist"))
    assert service.list() == [] and service.grouped() == []

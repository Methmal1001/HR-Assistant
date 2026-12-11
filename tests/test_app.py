"""Application startup and page rendering (Streamlit AppTest, no browser needed)."""

import pytest
from streamlit.testing.v1 import AppTest

from tests.conftest import ROOT

PAGES = [
    "frontend.dashboard:render_dashboard",
    "frontend.ai_assistant:render_ai_assistant",
    "frontend.employees:render_employees",
    "frontend.attendance:render_attendance",
    "frontend.leave_management:render_leave",
    "frontend.reports:render_reports",
    "frontend.settings:render_settings",
]


def _page_script(target, root):
    import importlib
    import sys

    sys.path.insert(0, root)
    module, func = target.split(":")
    getattr(importlib.import_module(module), func)()


@pytest.fixture(autouse=True)
def isolated_env(monkeypatch, data_dir, tmp_path):
    """Point the app at the test data and an unreachable Ollama (no real model calls); restored afterwards."""
    from config.settings import get_settings
    monkeypatch.setenv("DATA_DIR", str(data_dir))
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("CHAT_HISTORY_DIR", str(tmp_path / "chats"))
    monkeypatch.setenv("DEMO_DATA_AUTO_REFRESH", "false")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def run_page(target, data_dir):
    at = AppTest.from_function(_page_script, args=(target, str(ROOT)), default_timeout=90)
    return at.run()


def test_app_starts():
    at = AppTest.from_file(str(ROOT / "app.py"), default_timeout=90).run()
    assert not at.exception
    assert not at.error


def test_app_shows_friendly_error_when_data_missing(monkeypatch, tmp_path):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "missing"))
    from config.settings import get_settings
    get_settings.cache_clear()
    at = AppTest.from_file(str(ROOT / "app.py"), default_timeout=60).run()
    assert not at.exception
    assert at.error and "could not be loaded" in at.error[0].value
    assert "generate_sample_data.py" in at.error[0].value
    get_settings.cache_clear()


@pytest.mark.parametrize("target", PAGES)
def test_page_renders_without_errors(target, data_dir):
    at = run_page(target, data_dir)
    assert not at.exception, at.exception
    assert not at.error, [e.value for e in at.error]


def test_reports_page_generates_preview(data_dir):
    at = run_page("frontend.reports:render_reports", data_dir)
    generate = next(b for b in at.button if b.label == "Generate preview")
    generate.click().run()
    assert not at.exception
    report = at.session_state["report_preview"]
    assert report.row_count > 0
    assert len(at.dataframe[0].value) == report.row_count


def test_report_preview_search_limits_the_table(data_dir):
    at = run_page("frontend.reports:render_reports", data_dir)
    next(b for b in at.button if b.label == "Generate preview").click().run()
    report = at.session_state["report_preview"]
    name = report.data["Employee Name"].iloc[0]
    at.text_input(key="rp_search").set_value(name).run()
    assert not at.exception
    shown = at.dataframe[0].value
    assert 0 < len(shown) < report.row_count
    assert set(shown["Employee Name"]) == {name}


def test_chat_is_saved_and_can_be_reopened(data_dir, tmp_path):
    from config.settings import get_settings
    from repositories.chat_repository import JsonChatRepository
    from services.chat_history_service import ChatHistoryService

    at = run_page("frontend.ai_assistant:render_ai_assistant", data_dir)
    at.chat_input[0].set_value("Who is absent today?").run()
    assert not at.exception

    history = ChatHistoryService(JsonChatRepository(get_settings().chat_history_dir))
    saved = history.list()
    assert len(saved) == 1 and saved[0].title == "Who is absent today?"
    assert [m.role for m in saved[0].messages] == ["user", "assistant"]
    assert at.session_state["chat_active_conversation"].id == saved[0].id

    # "New chat" clears the screen; the conversation stays in history.
    next(b for b in at.button if b.key == "chat_new_top").click().run()
    assert at.session_state["chat_active_conversation"] is None
    assert not at.chat_message
    assert len(history.list()) == 1

    # Re-open it from the history (same callback the sidebar buttons use).
    from frontend.ai_assistant import ACTIVE_KEY
    at.session_state[ACTIVE_KEY] = history.get(saved[0].id)
    at.run()
    assert not at.exception
    assert [m.name for m in at.chat_message] == ["user", "assistant"]


def test_sidebar_lists_saved_conversations(data_dir):
    from config.settings import get_settings
    from repositories.chat_repository import JsonChatRepository
    from services.chat_history_service import ChatHistoryService

    history = ChatHistoryService(JsonChatRepository(get_settings().chat_history_dir))
    conv = history.start("Show December attendance")
    conv.messages.append(history.user_message("Show December attendance"))
    history.save(conv)

    at = run_page("frontend.ai_assistant:render_chat_sidebar", data_dir)
    assert not at.exception
    labels = [b.label for b in at.sidebar.button]
    assert "New chat" in labels and "Show December attendance" in labels
    assert any(m.value == '<div class="hr-chat-group">Today</div>' for m in at.sidebar.markdown)

    # Clicking it opens the conversation.
    next(b for b in at.sidebar.button if b.label == "Show December attendance").click().run()
    assert at.session_state["chat_active_conversation"].id == conv.id


def test_theme_tokens_follow_live_color_scheme():
    from frontend.theme import TOKENS, _token_css
    css = _token_css()
    for name in TOKENS["light"]:
        assert f"--hr-{name}: " in css
    assert css.count("light-dark(") >= len(TOKENS["light"])


def test_chat_works_when_ollama_offline(data_dir):
    at = run_page("frontend.ai_assistant:render_ai_assistant", data_dir)
    at.chat_input[0].set_value("Which employees are absent today?").run()
    assert not at.exception
    assistant = [m for m in at.chat_message if m.name == "assistant"][-1]
    text = "\n".join(md.value for md in assistant.markdown)
    assert "AI model is currently unavailable" in text
    assert "ABSENT on" in text
    assert any("Ollama" in w.value for w in at.warning)

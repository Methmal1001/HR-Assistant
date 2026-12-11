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
def isolated_env(monkeypatch, data_dir):
    """Point the app at the test data and an unreachable Ollama (no real model calls); restored afterwards."""
    from config.settings import get_settings
    monkeypatch.setenv("DATA_DIR", str(data_dir))
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://127.0.0.1:9")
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
    report, content = at.session_state["report_preview"]
    assert report.row_count > 0 and content[:2] == b"PK"


def test_chat_works_when_ollama_offline(data_dir):
    at = run_page("frontend.ai_assistant:render_ai_assistant", data_dir)
    at.chat_input[0].set_value("Which employees are absent today?").run()
    assert not at.exception
    assistant = [m for m in at.chat_message if m.name == "assistant"][-1]
    text = "\n".join(md.value for md in assistant.markdown)
    assert "AI model is currently unavailable" in text
    assert "ABSENT on" in text
    assert any("Ollama" in w.value for w in at.warning)

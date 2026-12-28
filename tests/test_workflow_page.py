"""Workflow Automation page (Streamlit AppTest): disabled mode, n8n offline, manual run, webhook test."""

from pathlib import Path

import httpx
import pytest
from streamlit.testing.v1 import AppTest

import services.automation_service as automation_service
from fake_n8n import API_KEY, WEBHOOK_SECRET, FakeN8n
from services.n8n_client import N8nClient

ROOT = Path(__file__).resolve().parent.parent
PAGE = "frontend.workflow_automation:render_workflow_automation"


def _page_script(root, target):
    import importlib
    import sys

    sys.path.insert(0, root)
    module, func = target.split(":")
    getattr(importlib.import_module(module), func)()


@pytest.fixture
def env(monkeypatch, tmp_path, data_dir):
    from config.settings import get_settings

    monkeypatch.setenv("DATA_SOURCE", "json")
    monkeypatch.setenv("N8N_ENABLED", "false")  # do not inherit the developer's .env
    monkeypatch.setenv("DATA_DIR", str(data_dir))
    monkeypatch.setenv("DEMO_DATA_AUTO_REFRESH", "false")
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("CHAT_HISTORY_DIR", str(tmp_path / "chats"))
    monkeypatch.setenv("AUTOMATION_STATE_DIR", str(tmp_path / "state"))
    get_settings.cache_clear()
    yield monkeypatch
    get_settings.cache_clear()


def _enable(monkeypatch, fake):
    from config.settings import get_settings

    monkeypatch.setenv("N8N_ENABLED", "true")
    monkeypatch.setenv("N8N_BASE_URL", "http://n8n.test")
    monkeypatch.setenv("N8N_API_KEY", API_KEY)
    monkeypatch.setenv("N8N_WEBHOOK_SECRET", WEBHOOK_SECRET)
    get_settings.cache_clear()
    real = N8nClient

    def client(base_url, **kw):
        return real(base_url, **(kw | {"transport": httpx.MockTransport(fake), "backoff": 0}))

    monkeypatch.setattr(automation_service, "N8nClient", client)


def _app():
    return AppTest.from_function(_page_script, args=(str(ROOT), PAGE), default_timeout=120).run()


def _buttons(at, prefix):
    return [b for b in at.button if (b.key or "").startswith(prefix)]


def test_page_works_with_integration_disabled(env):
    at = _app()
    assert not at.exception, at.exception
    assert any("N8N_ENABLED=true" in m.value for m in at.markdown)
    assert all(b.disabled for b in _buttons(at, "card_run_"))
    assert len(at.tabs) == 6


def test_page_shows_offline_n8n_without_errors(env):
    _enable(env, FakeN8n(down=True))
    at = _app()
    assert not at.exception, at.exception
    assert any("n8n: Offline" in m.value for m in at.markdown)
    assert all(b.disabled for b in _buttons(at, "card_run_"))


def test_manual_run_and_webhook_test(env):
    fake = FakeN8n()
    _enable(env, fake)
    at = _app()
    assert not at.exception, at.exception
    assert any("n8n: Connected" in m.value for m in at.markdown)
    run = at.button(key="card_run_attendance_monitor")
    assert not run.disabled
    run.click().run()
    assert not at.exception, at.exception
    assert [h["path"] for h in fake.webhooks] == ["hr-assistant-attendance-monitor"]
    assert at.success and "was sent to n8n" in at.success[0].value
    assert any(len(df.value) == 1 for df in at.dataframe)  # the queued run is in the history

    at.button(key="wf_test_hook").click().run()
    assert not at.exception
    assert any("Webhook test passed" in s.value for s in at.success)
    assert "X-N8N-API-KEY" not in str(at.markdown) and WEBHOOK_SECRET not in str([m.value for m in at.markdown])


def test_main_app_has_workflow_navigation(env):
    at = AppTest.from_file(str(ROOT / "app.py"), default_timeout=120).run()
    assert not at.exception
    from frontend import nav

    assert "workflows" in nav.PAGES and nav.PAGES["workflows"].title == "Workflow Automation"

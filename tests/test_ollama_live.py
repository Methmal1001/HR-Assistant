"""Optional live checks against the real local Ollama. Skipped automatically if it is not running.

Run only these with:  pytest -m live
"""

import pytest

from config.settings import get_settings
from services.ollama_service import OllamaService

pytestmark = pytest.mark.live


@pytest.fixture(scope="module")
def live_service():
    settings = get_settings()
    service = OllamaService(settings.ollama_base_url, settings.ollama_model, timeout=600)
    status = service.check_status()
    if not status.running:
        pytest.skip(f"Ollama not running: {status.message}")
    return service, status


def test_ollama_running_and_model_available(live_service):
    _, status = live_service
    assert status.model_available, status.message


def test_model_answers(live_service):
    service, status = live_service
    if not status.model_available:
        pytest.skip("model not installed")
    reply = service.chat([{"role": "user", "content": "Reply with only the word READY."}])
    assert "ready" in reply.lower()

import datetime as dt
import os
import sys
from pathlib import Path

# Tests always use the generated demo data, whatever the local .env selects (e.g. DATA_SOURCE=api).
# Set before config.settings loads .env (which never overrides variables that are already set).
os.environ["DATA_SOURCE"] = "json"

import pytest

ROOT = Path(__file__).resolve().parent.parent
for _path in (ROOT, ROOT / "tests"):  # project modules + test helpers (fake_hr_api)
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from config.settings import Settings  # noqa: E402
from scripts.generate_sample_data import generate  # noqa: E402
from services.container import build_container  # noqa: E402


@pytest.fixture(scope="session")
def data_dir(tmp_path_factory) -> Path:
    """A freshly generated, deterministic copy of the demo data (tests never touch ./data)."""
    path = tmp_path_factory.mktemp("data")
    generate(path)
    return path


@pytest.fixture()
def settings(data_dir, tmp_path) -> Settings:
    return Settings(data_dir=data_dir, export_dir=tmp_path / "exports", chat_history_dir=tmp_path / "chats", demo_data_auto_refresh=False,
                    ollama_base_url="http://127.0.0.1:9", ollama_timeout=2)


@pytest.fixture()
def container(settings):
    # Fixed clock: the evening of the test data's reference date, so results never depend on today.
    return build_container(settings, clock=lambda: dt.datetime(2026, 12, 10, 19, 0))

"""Login with the HR system's existing accounts (DATA_SOURCE=api), against a fake HR API."""

from pathlib import Path

import httpx
import pytest
from streamlit.testing.v1 import AppTest

import repositories.api_repository as api
from config.settings import Settings
from fake_hr_api import PASSWORD, FakeApi
from repositories.api_repository import AccountLockedError, HRApiError, InvalidCredentialsError
from services.auth_service import AccessDeniedError, sign_in, sign_out
from services.container import chat_dir

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def fake(monkeypatch):
    fake = FakeApi()
    monkeypatch.setattr(api, "DEFAULT_TRANSPORT", httpx.MockTransport(fake))
    for store in (api._cache, api._raw):
        store.clear()
    yield fake
    for store in (api._cache, api._raw):
        store.clear()


def _settings(tmp_path):
    return Settings(data_source="api", hr_api_base_url="https://hr.test", chat_history_dir=tmp_path / "chats",
                    demo_data_auto_refresh=False)


# ---------------------------------------------------------------------------------------- service
def test_hr_staff_can_sign_in(fake, tmp_path):
    user = sign_in(_settings(tmp_path), "  emp0002 ", PASSWORD)
    assert user.username == "emp0002" and user.display_name == "Sanduni de Silva"
    assert user.role_label == "HR Manager" and user.initials == "SD" and user.employee_code == "EMP0002"
    assert user.client.signed_in


def test_admin_account_without_employee_record(fake, tmp_path):
    user = sign_in(_settings(tmp_path), "sysadmin", PASSWORD)
    assert user.display_name == "sysadmin" and user.role_label == "System Administrator"


@pytest.mark.parametrize("username,password,error,text", [
    ("emp0002", "wrong", InvalidCredentialsError, "Invalid username or password"),
    ("nobody", PASSWORD, InvalidCredentialsError, "Invalid username or password"),
    ("hr.temp", PASSWORD, InvalidCredentialsError, "Invalid username or password"),  # disabled
    ("locked.user", PASSWORD, AccountLockedError, "temporarily locked"),
    ("emp0001", PASSWORD, AccessDeniedError, "does not have access"),  # Employee role only
    ("", "", HRApiError, "Enter your username and password"),
])
def test_sign_in_refused(fake, tmp_path, username, password, error, text):
    with pytest.raises(error, match=text) as exc:
        sign_in(_settings(tmp_path), username, password)
    if password:
        assert password not in str(exc.value)


def test_employee_only_account_is_signed_out_again(fake, tmp_path):
    with pytest.raises(AccessDeniedError):
        sign_in(_settings(tmp_path), "emp0001", PASSWORD)
    assert fake.logouts == ["emp0001"] and not fake.sessions


def test_empty_input_never_calls_the_api(fake, tmp_path):
    with pytest.raises(HRApiError):
        sign_in(_settings(tmp_path), "emp0002", "")
    assert fake.calls == []


def test_sign_out_ends_api_session_and_forgets_data(fake, tmp_path):
    settings = _settings(tmp_path)
    user = sign_in(settings, "emp0002", PASSWORD)
    api.load_snapshot(user.client, user.username, 300)
    assert any(k[1] == "emp0002" for k in api._cache)
    sign_out(user)
    assert fake.logouts == ["emp0002"] and not fake.sessions
    assert not any(k[1] == "emp0002" for k in list(api._cache) + list(api._raw))


def test_each_user_has_own_chat_folder(fake, tmp_path):
    settings = _settings(tmp_path)
    a = sign_in(settings, "emp0002", PASSWORD)
    b = sign_in(settings, "sysadmin", PASSWORD)
    assert chat_dir(settings, a) != chat_dir(settings, b)
    assert chat_dir(settings, a).parent == settings.chat_history_dir / "users"


# ---------------------------------------------------------------------------------------- app
@pytest.fixture
def api_env(monkeypatch, tmp_path, fake):
    from config.settings import get_settings

    monkeypatch.setenv("DATA_SOURCE", "api")
    monkeypatch.setenv("HR_API_BASE_URL", "https://hr.test")
    monkeypatch.setenv("CHAT_HISTORY_DIR", str(tmp_path / "chats"))
    get_settings.cache_clear()
    yield fake
    get_settings.cache_clear()


def _app():
    return AppTest.from_file(str(ROOT / "app.py"), default_timeout=60)


def _login(at, username, password):
    at.text_input(key="login_username").input(username)
    at.text_input(key="login_password").input(password)
    next(b for b in at.button if b.label == "Sign in").click().run()


def test_app_opens_on_login_page(api_env):
    at = _app().run()
    assert not at.exception
    assert at.text_input(key="login_username") is not None
    assert "services" not in at.session_state  # no HR data before signing in
    assert api_env.calls == []


def test_app_login_shows_data_and_sign_out_returns_to_login(api_env):
    at = _app().run()
    _login(at, "emp0002", PASSWORD)
    assert not at.exception, at.exception
    assert not at.error, [e.value for e in at.error]
    assert at.session_state["auth_user"].display_name == "Sanduni de Silva"
    assert "services" in at.session_state
    assert any("Sanduni de Silva" in m.value for m in at.markdown)
    next(b for b in at.button if b.label == "Sign out").click().run()
    assert not at.exception
    assert "auth_user" not in at.session_state and "services" not in at.session_state
    assert at.text_input(key="login_username") is not None
    assert api_env.logouts == ["emp0002"]


def test_app_wrong_password_shows_error(api_env):
    at = _app().run()
    _login(at, "emp0002", "not-the-password")
    assert not at.exception
    assert at.error and "Invalid username or password" in at.error[0].value
    assert "auth_user" not in at.session_state


def test_app_expired_session_returns_to_login(api_env):
    at = _app().run()
    _login(at, "sysadmin", PASSWORD)
    assert "services" in at.session_state
    api_env.expire_all()
    at.session_state["services_built_at"] = at.session_state["services_built_at"].replace(year=2000)
    at.run()
    assert not at.exception
    assert "auth_user" not in at.session_state
    assert at.text_input(key="login_username") is not None

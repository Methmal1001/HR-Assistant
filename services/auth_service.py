"""Sign-in with the HR system's existing user accounts (DATA_SOURCE=api).

The username and password are checked by the HR API itself (POST /api/auth/login: hashed passwords, lockout
after 5 failed attempts, LOGIN_SUCCESS / LOGIN_FAILED / LOGOUT audit entries). This app never stores the
password: it keeps only the API's session cookie, inside the user's ``HRApiClient``, for that browser session.

Only accounts with an HR staff role may use the assistant, the same roles the API requires for company-wide
HR data (employees, attendance, leave).
"""

from __future__ import annotations

import datetime as dt
import logging
from dataclasses import dataclass, field

from config.settings import Settings
from repositories.api_repository import HRApiClient, HRApiError, new_client

logger = logging.getLogger(__name__)

# Same as HrStaffRoles in the API (Authorization/Policies.cs)
HR_STAFF_ROLES = ("System Administrator", "HR Manager", "HR Officer", "HR Portal Operating Officer")
MAX_USERNAME = 100  # API limits (LoginRequest)
MAX_PASSWORD = 200


class AccessDeniedError(HRApiError):
    """Valid account, but without a role that may use the HR assistant."""


@dataclass
class UserSession:
    user_id: int
    username: str
    email: str
    roles: list[str]
    display_name: str
    employee_code: str | None
    client: HRApiClient = field(repr=False)
    signed_in_at: dt.datetime = field(default_factory=dt.datetime.now)

    @property
    def role_label(self) -> str:
        """The user's HR role(s), without the base 'Employee' role."""
        hr = [r for r in self.roles if r in HR_STAFF_ROLES]
        return ", ".join(hr or self.roles) or "No role"

    @property
    def initials(self) -> str:
        parts = [p for p in self.display_name.replace(".", " ").split() if p]
        return "".join(p[0] for p in parts[:2]).upper() or "?"


def sign_in(settings: Settings, username: str, password: str) -> UserSession:
    """Check the credentials with the HR API and return the signed-in user's session.

    Raises InvalidCredentialsError / AccountLockedError / AccessDeniedError / HRApiError with user-safe messages.
    """
    username = (username or "").strip()
    if not username or not password:
        raise HRApiError("Enter your username and password.")
    if len(username) > MAX_USERNAME or len(password) > MAX_PASSWORD:
        raise HRApiError("The username or password is too long.")

    client = new_client(settings)
    try:
        info = client.sign_in(username, password)
        roles = [str(r) for r in info.get("roles") or []]
        if not set(roles) & set(HR_STAFF_ROLES):
            client.sign_out()
            raise AccessDeniedError(
                "Your account does not have access to the HR AI Assistant. It is available to HR staff "
                f"({', '.join(HR_STAFF_ROLES)}). Ask a system administrator if you need access.")
        name, code = _employee_name(client, info.get("employeeId"))
    except Exception:
        client.close()
        raise
    user = UserSession(
        user_id=int(info.get("userId") or 0),
        username=str(info.get("username") or username),
        email=str(info.get("email") or ""),
        roles=roles,
        display_name=name or str(info.get("username") or username),
        employee_code=code,
        client=client,
    )
    logger.info("User %s signed in (%s)", user.username, user.role_label)
    return user


def _employee_name(client: HRApiClient, employee_id) -> tuple[str | None, str | None]:
    """The user's own name from the employee record, when the account belongs to an employee."""
    if not employee_id:
        return None, None
    try:
        emp = client.get(f"/api/employees/{int(employee_id)}")
        name = f"{emp.get('firstName', '')} {emp.get('lastName', '')}".strip()
        return name or None, emp.get("employeeCode")
    except (HRApiError, ValueError, TypeError):
        return None, None


def sign_out(user: UserSession) -> None:
    """End the API session (POST /api/auth/logout) and forget the user's downloaded data."""
    from repositories.api_repository import forget_user

    try:
        user.client.sign_out()
    finally:
        user.client.close()
        forget_user(user.username)
    logger.info("User %s signed out", user.username)

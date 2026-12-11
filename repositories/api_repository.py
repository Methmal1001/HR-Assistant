"""HR data from the ASP.NET Core HRManagement.API (DATA_SOURCE=api).

Read-only: the client signs in (cookie authentication) and calls GET endpoints only. Nothing is ever written
to the HR system - leave approve / reject on the Leave page changes this app's in-memory copy only.

The API's records are mapped onto the app's own models, so every page, report and the AI assistant work
unchanged. Every request is made with the signed-in user's own API session (see services/auth_service.py);
the API decides what that user may see. A download is reused by the same user's sessions for HR_API_CACHE_SECONDS.
"""

from __future__ import annotations

import datetime as dt
import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Any

import httpx
from pydantic import ValidationError

from config.settings import Settings
from models import AttendanceRecord, AttendanceStatus, Employee, EmploymentStatus, LeaveRequest, LeaveStatus, LeaveType
from repositories.base import (AttendanceRepository, DataLoadError, EmployeeRepository, LeaveRepository,
                               RepositoryBundle)

logger = logging.getLogger(__name__)

PAGE_SIZE = 100  # the API's maximum
MAX_RATE_WAIT = 60.0  # seconds to wait in total for the API's rate limit before giving up
FULL_RELOAD_EVERY = 3600.0  # seconds: employee details and older attendance are downloaded again after this
RECENT_DAYS = 14  # attendance of the last N days is always downloaded again (it can still change)

# API attendance status code -> (app status, keep the API's own name as detail)
ATTENDANCE_STATUS_MAP: dict[str, AttendanceStatus | None] = {
    "PRESENT": AttendanceStatus.PRESENT,
    "LATE": AttendanceStatus.LATE,
    "ABSENT": AttendanceStatus.ABSENT,
    "LEAVE": AttendanceStatus.ON_LEAVE,
    "HALF_DAY": AttendanceStatus.PRESENT,
    "WEEKEND": AttendanceStatus.PRESENT,
    "MISSING_IN": AttendanceStatus.PRESENT,
    "MISSING_OUT": AttendanceStatus.PRESENT,
    "HOLIDAY": None,  # not a working day: skipped
}

LEAVE_TYPE_MAP = {t.value.lower(): t for t in LeaveType} | {
    "sick leave": LeaveType.SICK, "no pay leave": LeaveType.NO_PAY, "nopay leave": LeaveType.NO_PAY,
}

INACTIVE_EMPLOYMENT = {"resigned", "terminated", "retired", "inactive", "left", "dismissed"}


class HRApiError(DataLoadError):
    """User-safe error while talking to the HR API (never contains credentials)."""


class InvalidCredentialsError(HRApiError):
    """Wrong username or password, or a disabled account (the API does not say which)."""


class AccountLockedError(HRApiError):
    """Too many failed sign-ins: the API locks the account for a while."""


class SessionExpiredError(HRApiError):
    """The user's API session is no longer valid: they must sign in again."""


# Tests can set this to an httpx.MockTransport so the whole app runs against a fake API.
DEFAULT_TRANSPORT: httpx.BaseTransport | None = None


# ------------------------------------------------------------------------------------------ client
class HRApiClient:
    """Small read-only client for one signed-in user: cookie sign-in, GET, paging, sign-out.

    The password is only sent to the API in ``sign_in`` and never stored. After that the API's session
    cookie (HttpOnly, Secure, 8 h sliding) authenticates every request; when it expires the API answers 401
    and ``SessionExpiredError`` is raised so the user can sign in again.
    """

    def __init__(self, base_url: str, *, verify: bool = True, timeout: float = 30.0,
                 transport: httpx.BaseTransport | None = None):
        self.base_url = base_url.rstrip("/")
        self._client = httpx.Client(base_url=self.base_url, verify=verify, timeout=timeout,
                                    follow_redirects=False, transport=transport or DEFAULT_TRANSPORT,
                                    headers={"Accept": "application/json"})
        self.signed_in = False
        self._sleep = time.sleep

    def close(self) -> None:
        self._client.close()
    def _request(self, method: str, path: str, **kwargs) -> httpx.Response:
        """One request; on HTTP 429 (rate limit) waits as the API asks and retries, up to MAX_RATE_WAIT s."""
        waited = 0.0
        while True:
            r = self._send(method, path, **kwargs)
            if r.status_code != 429:
                return r
            try:
                delay = float(r.headers.get("Retry-After", "5"))
            except ValueError:
                delay = 5.0
            delay = min(max(delay, 1.0), 20.0)
            if waited + delay > MAX_RATE_WAIT:
                raise HRApiError("The HR API is limiting the number of requests (rate limit). "
                                 "Wait a minute, then use Reload data in Settings.")
            logger.info("HR API rate limit reached; waiting %.0fs", delay)
            self._sleep(delay)
            waited += delay

    def _send(self, method: str, path: str, **kwargs) -> httpx.Response:
        try:
            return self._client.request(method, path, **kwargs)
        except httpx.ConnectError as exc:
            raise HRApiError(f"Cannot connect to the HR API at {self.base_url}. Is it running?") from exc
        except httpx.TimeoutException as exc:
            raise HRApiError(f"The HR API at {self.base_url} did not answer in time.") from exc
        except httpx.HTTPError as exc:
            raise HRApiError(f"HR API request failed ({type(exc).__name__}).") from exc

    def sign_in(self, username: str, password: str) -> dict:
        """POST /api/auth/login. Returns the API's user info (userId, username, email, employeeId, roles)."""
        r = self._request("POST", "/api/auth/login", json={"username": username, "password": password})
        if r.status_code in (301, 302, 307, 308):
            raise HRApiError("The HR API redirected the sign-in (probably to HTTPS). "
                             "Set HR_API_BASE_URL to the API's https:// address.")
        if r.status_code in (400, 401):
            raise InvalidCredentialsError("Invalid username or password.")
        if r.status_code == 423:
            raise AccountLockedError("This account is temporarily locked after too many failed sign-ins. "
                                     "Try again in 30 minutes or ask a system administrator.")
        if r.status_code != 200:
            raise HRApiError(f"Sign-in failed: the HR API answered HTTP {r.status_code}.")
        if not self._client.cookies:
            raise HRApiError("The HR API did not return a session cookie. Use the API's https:// address.")
        try:
            info = r.json()
        except ValueError as exc:
            raise HRApiError("The HR API sign-in did not return JSON.") from exc
        self.signed_in = True
        return info if isinstance(info, dict) else {}

    def sign_out(self) -> None:
        """POST /api/auth/logout (ends the API session; the API writes a LOGOUT audit entry). Never raises."""
        if self.signed_in:
            try:
                self._send("POST", "/api/auth/logout")
            except HRApiError:
                logger.info("HR API sign-out request failed; the session ends when the cookie expires")
        self.signed_in = False
        self._client.cookies.clear()

    def me(self) -> dict:
        """GET /api/auth/me - checks that the session is still valid."""
        return self.get("/api/auth/me")

    def get(self, path: str, **params: Any) -> Any:
        if not self.signed_in:
            raise SessionExpiredError("You are not signed in.")
        params = {k: v for k, v in params.items() if v is not None}
        r = self._request("GET", path, params=params)
        if r.status_code == 401:
            self.signed_in = False
            raise SessionExpiredError("Your session has expired. Please sign in again.")
        if r.status_code == 403:
            raise HRApiError(f"Your account has no permission for {path}. An HR staff role is needed.")
        if r.status_code != 200:
            raise HRApiError(f"HR API {path} returned HTTP {r.status_code}.")
        try:
            return r.json()
        except ValueError as exc:
            raise HRApiError(f"HR API {path} did not return JSON.") from exc
    def get_all(self, path: str, **params: Any) -> list[dict]:
        """Every item of a paged endpoint."""
        items: list[dict] = []
        page = 1
        while True:
            data = self.get(path, page=page, pageSize=PAGE_SIZE, **params)
            if not isinstance(data, dict) or not isinstance(data.get("items"), list):
                raise HRApiError(f"HR API {path} returned an unexpected format.")
            items.extend(data["items"])
            total = int(data.get("totalCount") or 0)
            if not data["items"] or len(items) >= total:
                return items
            page += 1


# ------------------------------------------------------------------------------------------ mapping
def _date(value: Any) -> dt.date | None:
    if not value:
        return None
    return dt.date.fromisoformat(str(value)[:10])


def _time(value: Any) -> dt.time | None:
    if not value:
        return None
    return dt.time.fromisoformat(str(value)[:8])


def _minutes(t: dt.time) -> int:
    return t.hour * 60 + t.minute


def map_employee(d: dict, codes_by_id: dict[int, str]) -> Employee:
    status = str(d.get("employmentStatus") or "").strip().lower()
    etype = str(d.get("employmentType") or "").strip().lower()
    if status in INACTIVE_EMPLOYMENT:
        emp_status = EmploymentStatus.RESIGNED
    elif "probation" in (status, etype):
        emp_status = EmploymentStatus.PROBATION
    elif etype == "contract" or status == "contract":
        emp_status = EmploymentStatus.CONTRACT
    else:
        emp_status = EmploymentStatus.ACTIVE
    return Employee(
        employee_id=d["employeeCode"],
        first_name=d.get("firstName") or "-",
        last_name=d.get("lastName") or "-",
        department=d.get("department") or "Unassigned",
        designation=d.get("designation") or "-",
        email=d.get("email") or f"{d['employeeCode'].lower()}@unknown.invalid",
        phone=d.get("phoneNumber") or "not recorded",
        employment_status=emp_status,
        joining_date=_date(d.get("dateOfJoining")) or dt.date(2000, 1, 1),
        manager_id=codes_by_id.get(d.get("reportingManagerId")),
        work_location=d.get("workLocation") or "Head Office",
    )


def map_attendance(d: dict, shift_starts: dict[str, int]) -> AttendanceRecord | None:
    code = str(d.get("statusCode") or "").upper()
    status = ATTENDANCE_STATUS_MAP.get(code, AttendanceStatus.PRESENT if d.get("inTime") else AttendanceStatus.ABSENT)
    if status is None:
        return None
    check_in, check_out = _time(d.get("inTime")), _time(d.get("outTime"))
    if status in (AttendanceStatus.ABSENT, AttendanceStatus.ON_LEAVE):
        check_in = check_out = None
    elif check_in is None and check_out is None:
        status = AttendanceStatus.ABSENT  # attended status without any punch: nothing to show
    if check_in and check_out and check_out < check_in:
        check_out = None  # overnight / bad punch: keep the check-in only
    work = d.get("workMinutes")
    minutes_late = None
    if status == AttendanceStatus.LATE and check_in:
        start = shift_starts.get(str(d.get("shift") or ""))
        if start is not None:
            minutes_late = max(_minutes(check_in) - start, 0)
    return AttendanceRecord(
        record_id=f"API-{d['id']}",
        employee_id=d["employee"]["code"],
        date=_date(d["attendanceDate"]),
        status=status,
        check_in=check_in,
        check_out=check_out,
        work_hours=round(min(max(float(work), 0), 24 * 60) / 60, 2) if work is not None and check_in else None,
        minutes_late=minutes_late,
        source_status=d.get("status") if code not in ("PRESENT", "LATE", "ABSENT", "LEAVE") else None,
    )


def map_leave(d: dict) -> LeaveRequest | None:
    status_txt = str(d.get("status") or "").strip().lower()
    status = {"pending": LeaveStatus.PENDING, "approved": LeaveStatus.APPROVED,
              "rejected": LeaveStatus.REJECTED}.get(status_txt)
    if status is None:  # e.g. Cancelled: not a live request
        return None
    days = float(d.get("totalDays") or 0)
    if days <= 0:
        return None
    applied = _date(d.get("appliedAt")) or _date(d["startDate"])
    decided = _date(d.get("decidedAt")) if status != LeaveStatus.PENDING else None
    return LeaveRequest(
        leave_id=f"LV{int(d['id']):04d}",
        employee_id=d["employee"]["code"],
        leave_type=LEAVE_TYPE_MAP.get(str(d.get("leaveType") or "").strip().lower(), LeaveType.OTHER),
        start_date=_date(d["startDate"]),
        end_date=_date(d["endDate"]),
        days=min(days, 365),
        reason=d.get("reason") or "",
        status=status,
        applied_on=applied,
        reviewed_on=decided,
        reviewer_note=f"Decided by {d['approvedBy']}" if d.get("approvedBy") else None,
    )


@dataclass(frozen=True)
class ApiSnapshot:
    employees: list[Employee]
    attendance: list[AttendanceRecord]
    leaves: list[LeaveRequest]
    first_date: dt.date | None
    last_date: dt.date | None
    skipped: int
    fetched_at: dt.datetime
    holidays: frozenset[dt.date] = frozenset()


def _mapped(items: list[dict], fn, what: str) -> tuple[list, int]:
    out, skipped = [], 0
    for item in items:
        try:
            value = fn(item)
        except (KeyError, TypeError, ValueError, ValidationError) as exc:
            skipped += 1
            logger.warning("Skipped an HR API %s record (id %s): %s", what, item.get("id"), exc)
            continue
        if value is not None:
            out.append(value)
    return out, skipped


_STATUS_RANK = {AttendanceStatus.LATE: 0, AttendanceStatus.PRESENT: 1, AttendanceStatus.ON_LEAVE: 2,
                AttendanceStatus.ABSENT: 3}


def merge_duplicate_days(records: list[AttendanceRecord]) -> list[AttendanceRecord]:
    """One record per employee and day (the app counts each employee once a day).

    The HR system can hold two punches for the same day (e.g. a duplicate device punch). They are merged:
    the record with the earliest check-in is kept, with the latest check-out of the group.
    """
    groups: dict[tuple[str, dt.date], list[AttendanceRecord]] = {}
    for r in records:
        groups.setdefault((r.employee_id, r.date), []).append(r)
    merged: list[AttendanceRecord] = []
    for group in groups.values():
        if len(group) == 1:
            merged.append(group[0])
            continue
        attended = [r for r in group if r.check_in or r.check_out]
        if not attended:
            merged.append(min(group, key=lambda r: _STATUS_RANK.get(r.status, 9)))
            continue
        keep = min(attended, key=lambda r: (r.check_in is None, r.check_in or dt.time.max))
        outs = [r.check_out for r in attended if r.check_out]
        check_out = max(outs) if outs else None
        if keep.check_in and check_out and check_out < keep.check_in:
            check_out = keep.check_out
        hours = keep.work_hours
        if keep.check_in and check_out and check_out != keep.check_out:
            hours = None
        merged.append(keep.model_copy(update={"check_out": check_out, "work_hours": hours}))
        logger.debug("Merged %d attendance records for %s on %s", len(group), keep.employee_id, keep.date)
    return merged


@dataclass
class RawCache:
    """Raw API items kept between downloads, so a reload needs only a few requests (the API is rate limited)."""
    details: dict[int, dict] = field(default_factory=dict)  # employee id -> detail
    attendance: dict[int, dict] = field(default_factory=dict)  # attendance id -> record
    full_at: float = float("-inf")  # time.monotonic() of the last full download

    def fresh(self) -> bool:
        return time.monotonic() - self.full_at < FULL_RELOAD_EVERY


def fetch_snapshot(client: HRApiClient, cache: RawCache | None = None) -> ApiSnapshot:
    """Download employees, attendance (whole available range) and leave applications.

    With a fresh ``cache`` only the employee list, new employees' details, the last RECENT_DAYS of attendance
    and the leave applications are downloaded; everything else comes from the cache.
    """
    cache = cache if cache is not None else RawCache()
    full = not cache.fresh()
    if full:
        cache.details.clear()
        cache.attendance.clear()

    listed = client.get_all("/api/employees")
    codes_by_id = {e["id"]: e["employeeCode"] for e in listed if "id" in e and "employeeCode" in e}
    for e in listed:
        if e.get("id") not in cache.details:
            cache.details[e["id"]] = client.get(f"/api/employees/{e['id']}")
    details = [cache.details[e["id"]] for e in listed if e.get("id") in cache.details]
    employees, skipped_e = _mapped(details, lambda d: map_employee(d, codes_by_id), "employee")
    if not employees:
        raise HRApiError("The HR API returned no employees.")

    shifts = client.get("/api/shifts")
    shift_starts = {s["name"]: _minutes(_time(s["startTime"])) + int(s.get("graceMinutes") or 0)
                    for s in shifts if s.get("name") and s.get("startTime")} if isinstance(shifts, list) else {}

    summary = client.get("/api/attendance/summary")
    first, last = _date(summary.get("firstAvailable")), _date(summary.get("lastAvailable"))
    if first and last:
        since = first if full or not cache.attendance else max(first, last - dt.timedelta(days=RECENT_DAYS))
        cache.attendance = {k: v for k, v in cache.attendance.items()
                            if first <= (_date(v.get("attendanceDate")) or first) < since}
        for item in client.get_all("/api/attendance", **{"from": since.isoformat(), "to": last.isoformat()}):
            if "id" in item:
                cache.attendance[item["id"]] = item
    else:
        cache.attendance.clear()
    known = {e.employee_id for e in employees}
    attendance, skipped_a = _mapped(list(cache.attendance.values()), lambda d: map_attendance(d, shift_starts),
                                    "attendance")
    attendance = merge_duplicate_days([a for a in attendance if a.employee_id in known])

    raw_leave = client.get_all("/api/leave/applications")
    leaves, skipped_l = _mapped(raw_leave, map_leave, "leave")
    leaves = [lv for lv in leaves if lv.employee_id in known]

    holidays: set[dt.date] = set()
    year = dt.date.today().year
    for y in {year - 1, year, year + 1}:
        raw_h = client.get("/api/holidays", year=y)
        for h in raw_h if isinstance(raw_h, list) else []:
            day = _date(h.get("holidayDate"))
            if day:
                holidays.add(day)

    if full:
        cache.full_at = time.monotonic()
    return ApiSnapshot(employees, attendance, leaves, first, last, skipped_e + skipped_a + skipped_l,
                       dt.datetime.now(), frozenset(holidays))


# ------------------------------------------------------------------------------------------ cache
_cache: dict[tuple, tuple[float, ApiSnapshot]] = {}
_raw: dict[tuple, RawCache] = {}
_locks: dict[tuple, threading.Lock] = {}
_lock = threading.Lock()

def new_client(settings: Settings, transport: httpx.BaseTransport | None = None) -> HRApiClient:
    """An HR API client (not signed in yet) for the configured API address."""
    if not settings.hr_api_base_url:
        raise HRApiError("DATA_SOURCE=api needs HR_API_BASE_URL in the .env file (e.g. https://localhost:7180).")
    return HRApiClient(settings.hr_api_base_url, verify=settings.hr_api_verify_tls,
                       timeout=settings.hr_api_timeout, transport=transport)


def _key(client: HRApiClient, username: str) -> tuple[str, str]:
    return client.base_url, username.strip().lower()


def load_snapshot(client: HRApiClient, username: str, cache_seconds: int, *, force: bool = False) -> ApiSnapshot:
    """The API data as ``username`` may see it, downloaded with that user's session.

    The result is reused for ``cache_seconds`` by that user's other browser sessions. The session itself is
    always checked first (GET /api/auth/me), so a signed-out or expired session never gets cached data.
    """
    key = _key(client, username)
    with _lock:
        lock = _locks.setdefault(key, threading.Lock())
    with lock:
        hit = _cache.get(key)
        if hit and not force and time.monotonic() - hit[0] < cache_seconds:
            client.me()
            return hit[1]
        started = time.monotonic()
        snap = fetch_snapshot(client, _raw.setdefault(key, RawCache()))
        logger.info("HR API data loaded for %s: %d employees, %d attendance, %d leave records in %.1fs", key[1],
                    len(snap.employees), len(snap.attendance), len(snap.leaves), time.monotonic() - started)
        _cache[key] = (time.monotonic(), snap)
        return snap


def clear_cache(username: str | None = None) -> None:
    """Forget downloaded snapshots (all, or one user's) so the next load downloads again."""
    with _lock:
        for key in list(_cache):
            if username is None or key[1] == username.strip().lower():
                del _cache[key]


def forget_user(username: str) -> None:
    """Drop everything kept for a user (on sign-out)."""
    with _lock:
        for store in (_cache, _raw):
            for key in [k for k in store if k[1] == username.strip().lower()]:
                del store[key]

# ------------------------------------------------------------------------------------------ repositories
class ApiEmployeeRepository(EmployeeRepository):
    def __init__(self, employees: list[Employee]):
        self._employees = list(employees)

    def get_all(self) -> list[Employee]:
        return list(self._employees)


class ApiAttendanceRepository(AttendanceRepository):
    def __init__(self, records: list[AttendanceRecord]):
        self._records = list(records)

    def get_all(self) -> list[AttendanceRecord]:
        return list(self._records)


class ApiLeaveRepository(LeaveRepository):
    """Leave applications from the API. Approve / reject only changes this session's copy (never the API)."""

    def __init__(self, leaves: list[LeaveRequest]):
        self._leaves = list(leaves)

    def get_all(self) -> list[LeaveRequest]:
        return list(self._leaves)

    def update_status(self, leave_id: str, status: LeaveStatus, reviewed_on: dt.date,
                      note: str | None = None) -> LeaveRequest:
        for index, leave in enumerate(self._leaves):
            if leave.leave_id == leave_id:
                updated = leave.model_copy(update={"status": status, "reviewed_on": reviewed_on, "reviewer_note": note})
                self._leaves[index] = updated
                return updated
        raise KeyError(leave_id)


def create_api_repositories(settings: Settings, client: HRApiClient, username: str) -> RepositoryBundle:
    """Repositories holding the API data as seen by the signed-in user ``username``."""
    snap = load_snapshot(client, username, settings.hr_api_cache_seconds)
    return RepositoryBundle(
        employees=ApiEmployeeRepository(snap.employees),
        attendance=ApiAttendanceRepository(snap.attendance),
        leave=ApiLeaveRepository(snap.leaves),
        source_name="HR API (HRManagement.API, test data)",
        reference_date=snap.last_date,
        live_calendar=True,
        holidays=snap.holidays,
    )
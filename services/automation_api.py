"""Automation API: the internal endpoints n8n workflows call (n8n -> Python).

Run it next to the Streamlit app:  python -m services.automation_api   (or run_automation_api.bat)

* Standard library HTTP server - no new dependency. Binds to 127.0.0.1 by default (Docker Desktop's
  host.docker.internal reaches it from the n8n container).
* Every endpoint except /health needs ``Authorization: Bearer <AUTOMATION_API_TOKEN>`` (an n8n "Header Auth"
  credential). Without a configured token the service refuses to start.
* Data endpoints need ``X-HR-Expected-Mode: demo|live``. A workflow configured for live data is refused by a
  demo instance and the other way round, so demo and live data are never mixed.
* The HR data comes from the same ``ServiceContainer`` the app uses. Live mode signs in to the HR API with an
  HR-staff service account (AUTOMATION_HR_USERNAME / AUTOMATION_HR_PASSWORD) through the normal login, so the
  HR API's own role checks apply. Demo data is never used as a fallback for live mode.
* Request bodies are validated with Pydantic; employee data is never written to the log.
"""

from __future__ import annotations

import datetime as dt
import hmac
import ipaddress
import json
import logging
import re
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable
from urllib.parse import parse_qs, urlsplit

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from config.settings import Settings, get_settings
from models.automation import (AttendanceReportRequest, LeaveRequestEvent, OnboardingEvent, RunFinishRequest,
                               RunStartRequest, SummaryRequest)
from repositories.api_repository import HRApiError, SessionExpiredError
from repositories.automation_repository import AutomationRepository
from repositories.base import DataLoadError
from services import automation_catalog as catalog
from services.automation_tasks import AutomationTasks, TaskError
from services.report_service import ReportError

logger = logging.getLogger("automation_api")

PREFIX = "/api/automation"
MAX_BODY = 64 * 1024
CONTAINER_TTL = 60  # seconds before the HR data is read again
MODE_HEADER = "X-HR-Expected-Mode"


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LeaveBody(_Body):
    mode: str = Field(default="scan", pattern="^(scan|event)$")
    event: LeaveRequestEvent | None = None


class OnboardingBody(_Body):
    mode: str = Field(default="scan", pattern="^(scan|event)$")
    event: OnboardingEvent | None = None


class ReleaseBody(_Body):
    keys: list[str] = Field(default_factory=list, max_length=200)


class EmptyBody(_Body):
    pass


class ApiError(Exception):
    def __init__(self, status: int, message: str, details: Any = None):
        super().__init__(message)
        self.status = status
        self.details = details


Response = tuple[int, dict[str, str], bytes]


def _json(status: int, data: Any) -> Response:
    return status, {"Content-Type": "application/json; charset=utf-8"}, json.dumps(data, default=str).encode()


class AutomationApp:
    """Routing, authentication and validation - independent of the HTTP server, so it is easy to test."""

    def __init__(self, settings: Settings, container_factory: Callable[[], Any] | None = None,
                 clock: Callable[[], dt.datetime] = catalog.now):
        self.settings = settings
        self.clock = clock
        self.repo = AutomationRepository(settings.automation_state_dir, settings.data_mode)
        self._factory = container_factory or self._build_container
        self._container = None
        self._built_at = 0.0
        self._user = None
        self._lock = threading.RLock()

    # ------------------------------------------------------------------------------------------ HR data
    def _build_container(self):
        from services.container import build_container

        if self.settings.data_source != "api":
            return build_container(self.settings)
        if not (self.settings.automation_hr_username and self.settings.automation_hr_password):
            raise ApiError(503, "Live mode needs AUTOMATION_HR_USERNAME and AUTOMATION_HR_PASSWORD (an HR staff "
                                "account). Demo data is never used instead.")
        if self._user is None:
            from services.auth_service import sign_in

            self._user = sign_in(self.settings, self.settings.automation_hr_username,
                                 self.settings.automation_hr_password.get_secret_value())
            logger.info("Signed in to the HR API as the automation service account (%s)", self._user.role_label)
        return build_container(self.settings, user=self._user)

    def container(self):
        import time

        with self._lock:
            if self._container is None or time.monotonic() - self._built_at > CONTAINER_TTL:
                try:
                    self._container = self._factory()
                except SessionExpiredError:
                    self._user = None  # sign in again once
                    self._container = self._factory()
                self._built_at = time.monotonic()
            return self._container

    def tasks(self) -> AutomationTasks:
        return AutomationTasks(self.container(), self.repo, self.settings, self.clock)

    # ------------------------------------------------------------------------------------------ checks
    def _authorize(self, headers: dict[str, str]) -> None:
        token = self.settings.automation_api_token
        if token is None:
            raise ApiError(503, "AUTOMATION_API_TOKEN is not configured.")
        given = headers.get("authorization", "")
        expected = "Bearer " + token.get_secret_value()
        if not hmac.compare_digest(given.encode(), expected.encode()):
            raise ApiError(401, "Missing or invalid automation API token.")

    def _check_mode(self, headers: dict[str, str]) -> None:
        wanted = headers.get(MODE_HEADER.lower(), "").strip().lower()
        if wanted not in ("demo", "live"):
            raise ApiError(400, f"The {MODE_HEADER} header (demo or live) is required.")
        if wanted != self.settings.data_mode:
            raise ApiError(409, f"This HR Assistant runs in {self.settings.data_mode} mode but the workflow expects "
                                f"{wanted} data. Demo and live data are never mixed - check HR_ASSISTANT_DATA_MODE "
                                "in n8n and DATA_SOURCE in the app.")

    @staticmethod
    def _parse(model: type[BaseModel], body: bytes):
        try:
            data = json.loads(body or b"{}")
        except ValueError as exc:
            raise ApiError(400, "The request body is not valid JSON.") from exc
        try:
            return model.model_validate(data)
        except ValidationError as exc:
            details = [{"field": ".".join(str(p) for p in e["loc"]), "error": e["msg"]} for e in exc.errors()]
            raise ApiError(422, "The request body is invalid.", details) from exc

    # ------------------------------------------------------------------------------------------ routing
    def handle(self, method: str, raw_path: str, headers: dict[str, str], body: bytes) -> Response:
        headers = {k.lower(): v for k, v in headers.items()}
        path = urlsplit(raw_path).path.rstrip("/")
        query = {k: v[-1] for k, v in parse_qs(urlsplit(raw_path).query).items()}
        try:
            if len(body) > MAX_BODY:
                raise ApiError(413, "The request body is too large.")
            if not path.startswith(PREFIX):
                raise ApiError(404, "Not found.")
            route = path[len(PREFIX):] or "/"
            if method == "GET" and route == "/health":
                return _json(200, {"status": "ok", "service": "hr-assistant-automation",
                                   "data_mode": self.settings.data_mode, "time": self.clock().isoformat()})
            self._authorize(headers)
            return self._route(method, route, query, headers, body)
        except ApiError as exc:
            payload = {"error": str(exc)} | ({"details": exc.details} if exc.details else {})
            return _json(exc.status, payload)
        except TaskError as exc:
            return _json(exc.status, {"error": str(exc)})
        except ReportError as exc:
            return _json(400, {"error": str(exc)})
        except (SessionExpiredError, HRApiError, DataLoadError) as exc:
            logger.warning("HR data unavailable for %s %s: %s", method, path, exc)
            return _json(502, {"error": f"The HR data is not available: {exc}"})
        except Exception:  # noqa: BLE001 - never expose a traceback
            logger.exception("Automation API error on %s %s", method, path)
            return _json(500, {"error": "Internal error in the HR Assistant automation API (see its log)."})

    def _route(self, method: str, route: str, query: dict, headers: dict, body: bytes) -> Response:
        now = self.clock()
        if method == "GET" and route == "/ping":
            return _json(200, {"ok": True, "data_mode": self.settings.data_mode,
                               "environment": self.settings.n8n_environment, "time": now.isoformat()})
        if method == "POST" and route == "/runs/start":
            req = self._parse(RunStartRequest, body)
            if req.workflow not in catalog.WORKFLOW_BY_KEY:
                raise ApiError(422, f"Unknown workflow '{req.workflow}'.")
            if req.data_mode and req.data_mode != self.settings.data_mode:
                raise ApiError(409, f"The app that started this run uses {req.data_mode} data, but this automation "
                                    f"API serves {self.settings.data_mode} data. Demo and live data are never mixed.")
            fresh = self.repo.start_run(req, now)
            return _json(200, {"duplicate": not fresh, "request_id": req.request_id,
                               "data_mode": self.settings.data_mode})
        if method == "POST" and route == "/runs/finish":
            req = self._parse(RunFinishRequest, body)
            req = req.model_copy(update={"error": _clean_error(req.error), "summary": _clean(req.summary)})
            self.repo.finish_run(req, now)
            return _json(200, {"ok": True})
        if method == "POST" and route == "/events/release":
            req = self._parse(ReleaseBody, body)
            return _json(200, {"released": self.tasks().release_events(req.keys)})

        self._check_mode(headers)
        with self._lock:
            if method == "POST" and route == "/attendance/monitor":
                self._parse(EmptyBody, body)
                return _json(200, self.tasks().attendance_monitor())
            if method == "POST" and route == "/reports/attendance":
                return _json(200, self.tasks().attendance_report(self._parse(AttendanceReportRequest, body)))
            m = re.fullmatch(r"/reports/files/([^/]+)", route)
            if method == "GET" and m:
                path = self.tasks().report_file(m.group(1))
                return 200, {"Content-Type": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                             "Content-Disposition": f'attachment; filename="{path.name}"'}, path.read_bytes()
            if method == "POST" and route == "/leave/notifications":
                req = self._parse(LeaveBody, body)
                if req.mode == "event" and req.event is None:
                    raise ApiError(422, "mode 'event' needs an event.")
                return _json(200, self.tasks().leave_notifications(req.event if req.mode == "event" else None))
            if method == "POST" and route == "/onboarding":
                req = self._parse(OnboardingBody, body)
                if req.mode == "event" and req.event is None:
                    raise ApiError(422, "mode 'event' needs an event.")
                return _json(200, self.tasks().onboarding(req.event if req.mode == "event" else None))
            if method == "POST" and route == "/summary":
                return _json(200, self.tasks().summary(self._parse(SummaryRequest, body)))
        raise ApiError(404, "Not found.")


EMAIL = re.compile(r"[^@\s]+@[^@\s]+\.[A-Za-z]{2,}")


def _clean(text: str | None, limit: int = 500) -> str:
    """Remove e-mail addresses and keep messages short before they go into the run log."""
    return EMAIL.sub("[e-mail]", (text or "").strip())[:limit]


N8N_HTTP_ERROR = re.compile(r'^\s*(\d{3})\s*-\s*"?(.*)$', re.S)
INNER_ERROR = re.compile(r'\\*"(?:error|message)\\*"\s*:\s*\\*"(.+?)\\*"\s*[,}]', re.S)


def _clean_error(text: str | None) -> str | None:
    """n8n reports HTTP errors as '404 - "{\\"error\\": \\"...\\"}"'; keep only the readable message."""
    if not text:
        return None
    m = N8N_HTTP_ERROR.match(text)
    if m:
        inner = INNER_ERROR.search(m.group(2))
        text = f"HTTP {m.group(1)}: {inner.group(1) if inner else m.group(2).strip(chr(34))}"
    return _clean(text.replace('\\"', '"'), 600) or None


# ------------------------------------------------------------------------------------------ HTTP server
def make_handler(app: AutomationApp):
    class Handler(BaseHTTPRequestHandler):
        server_version = "HRAssistantAutomation/1.0"
        sys_version = ""

        def _serve(self):
            length = int(self.headers.get("Content-Length") or 0)
            if length > MAX_BODY:
                status, headers, body = _json(413, {"error": "The request body is too large."})
            else:
                data = self.rfile.read(length) if length else b""
                status, headers, body = app.handle(self.command, self.path, dict(self.headers.items()), data)
            self.send_response(status)
            for k, v in headers.items():
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        do_GET = do_POST = _serve

        def log_message(self, fmt, *args):  # method, path and status only - never bodies
            logger.info("%s %s", self.address_string(), fmt % args)

    return Handler


def create_server(app: AutomationApp, host: str, port: int) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer((host, port), make_handler(app))
    server.daemon_threads = True
    return server


def main() -> None:
    from utils.helpers import setup_logging

    settings = get_settings()
    setup_logging(settings.log_level)
    if settings.automation_api_token is None or len(settings.automation_api_token.get_secret_value()) < 24:
        raise SystemExit("Set AUTOMATION_API_TOKEN in .env (at least 24 characters) before starting the automation "
                         "API. n8n uses it in its 'HR Assistant Automation API' Header Auth credential.")
    host = settings.automation_api_host
    try:
        if not ipaddress.ip_address(host).is_loopback:
            logger.warning("The automation API listens on %s - make sure the firewall only allows n8n.", host)
    except ValueError:
        pass
    app = AutomationApp(settings)
    server = create_server(app, host, settings.automation_api_port)
    logger.info("HR Assistant automation API on http://%s:%d%s (%s data)", host, settings.automation_api_port,
                PREFIX, settings.data_mode)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()

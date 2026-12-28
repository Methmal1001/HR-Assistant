"""Composition root: wires repositories and services together.

The UI only talks to `ServiceContainer`. Swapping the data source in Phase 2
happens in `repositories.factory.create_repositories`, nowhere else.
"""

from __future__ import annotations

import datetime as dt
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass

from config.constants import NOT_CHECKED_IN
from config.settings import Settings
from models import LeaveStatus
from repositories.base import RepositoryBundle
from repositories.chat_repository import JsonChatRepository
from repositories.factory import create_repositories
from services.api_tools import ApiTools
from services.attendance_action import AttendanceActionService
from services.attendance_service import AttendanceService
from services.automation_service import AutomationService, build_automation
from services.chat_history_service import ChatHistoryService
from services.dashboard_service import DashboardService
from services.demo_data import refresh_if_stale
from services.employee_service import EmployeeService
from services.hr_ai_service import HRAIService
from services.hr_api_service import HRApiGateway
from services.leave_service import LeaveService
from services.ollama_service import OllamaService
from services.report_service import ReportService


@dataclass
class ServiceContainer:
    settings: Settings
    repositories: RepositoryBundle
    employees: EmployeeService
    attendance: AttendanceService
    leave: LeaveService
    reports: ReportService
    dashboard: DashboardService
    ollama: OllamaService
    ai: HRAIService
    chats: ChatHistoryService
    user: object | None = None  # services.auth_service.UserSession when signed in (DATA_SOURCE=api)
    api: HRApiGateway | None = None  # every HR API endpoint, with the user's session (DATA_SOURCE=api)
    actions: AttendanceActionService | None = None  # AI actions that change HR data (confirmed by the user)
    automation: AutomationService | None = None  # n8n workflow automation (optional; N8N_ENABLED)


def build_container(settings: Settings, repositories: RepositoryBundle | None = None,
                    clock: Callable[[], dt.datetime] = dt.datetime.now, user=None) -> ServiceContainer:
    if repositories is None and settings.data_source == "json" and settings.demo_data_auto_refresh:
        try:
            refresh_if_stale(settings.data_dir, clock().date())
        except Exception:  # noqa: BLE001 - keep the existing data if the refresh fails
            logging.getLogger(__name__).exception("Demo data refresh failed; using existing data")
    repos = repositories or create_repositories(settings, user)
    employees = EmployeeService(repos.employees)
    attendance = AttendanceService(repos.attendance, employees, clock=clock,
                                   expected_today=expected_today(repos, employees) if repos.live_calendar else None)
    leave = LeaveService(repos.leave, employees, attendance.reference_date)
    reports = ReportService(employees, attendance, leave, settings.company_name)
    dashboard = DashboardService(employees, attendance, leave)
    ollama = OllamaService(
        base_url=settings.ollama_base_url,
        model=settings.ollama_model,
        timeout=settings.ollama_timeout,
        temperature=settings.ollama_temperature,
        num_ctx=settings.ollama_num_ctx,
    )
    ai = HRAIService(ollama, employees, attendance, leave, reports, settings.app_name, settings.company_name)
    ai.late_rule_local = settings.data_source != "api"  # the HR API decides Late itself
    gateway = actions = None
    if user is not None:
        gateway = HRApiGateway(user.client, user.roles)
        ai.api_tools = ApiTools(gateway, employees, attendance.reference_date())
        actions = AttendanceActionService(gateway, employees, ollama, attendance.reference_date())
    chats = ChatHistoryService(JsonChatRepository(chat_dir(settings, user)))
    return ServiceContainer(settings, repos, employees, attendance, leave, reports, dashboard, ollama, ai, chats, user,
                            gateway, actions, build_automation(settings))


def expected_today(repos: RepositoryBundle, employees: EmployeeService):
    """Who is expected at work on a day (live calendar): current employees on working days, except holidays.

    Approved leave covering the day gives "On Leave"; everyone else without a record is "Not Checked In".
    """
    def expected(day: dt.date) -> dict[str, str]:
        if day.weekday() >= 5 or day in repos.holidays:
            return {}
        on_leave = {lv.employee_id for lv in repos.leave.get_all()
                    if lv.status == LeaveStatus.APPROVED and lv.start_date <= day <= lv.end_date}
        return {e.employee_id: ("On Leave" if e.employee_id in on_leave else NOT_CHECKED_IN)
                for e in employees.all() if e.is_current and e.joining_date <= day}
    return expected


def chat_dir(settings: Settings, user=None):
    """Signed-in users each get their own chat folder, so nobody sees another user's conversations."""
    if user is None:
        return settings.chat_history_dir
    safe = re.sub(r"[^a-z0-9._-]", "_", user.username.strip().lower())[:64] or "user"
    return settings.chat_history_dir / "users" / safe

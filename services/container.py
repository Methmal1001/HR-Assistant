"""Composition root: wires repositories and services together.

The UI only talks to `ServiceContainer`. Swapping the data source in Phase 2
happens in `repositories.factory.create_repositories`, nowhere else.
"""

from __future__ import annotations

import datetime as dt
import logging
from collections.abc import Callable
from dataclasses import dataclass

from config.settings import Settings
from repositories.base import RepositoryBundle
from repositories.chat_repository import JsonChatRepository
from repositories.factory import create_repositories
from services.attendance_service import AttendanceService
from services.chat_history_service import ChatHistoryService
from services.dashboard_service import DashboardService
from services.demo_data import refresh_if_stale
from services.employee_service import EmployeeService
from services.hr_ai_service import HRAIService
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


def build_container(settings: Settings, repositories: RepositoryBundle | None = None,
                    clock: Callable[[], dt.datetime] = dt.datetime.now) -> ServiceContainer:
    if repositories is None and settings.data_source == "json" and settings.demo_data_auto_refresh:
        try:
            refresh_if_stale(settings.data_dir, clock().date())
        except Exception:  # noqa: BLE001 - keep the existing data if the refresh fails
            logging.getLogger(__name__).exception("Demo data refresh failed; using existing data")
    repos = repositories or create_repositories(settings)
    employees = EmployeeService(repos.employees)
    attendance = AttendanceService(repos.attendance, employees, clock=clock)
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
    chats = ChatHistoryService(JsonChatRepository(settings.chat_history_dir))
    return ServiceContainer(settings, repos, employees, attendance, leave, reports, dashboard, ollama, ai, chats)

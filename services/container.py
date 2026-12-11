"""Composition root: wires repositories and services together.

The UI only talks to `ServiceContainer`. Swapping the data source in Phase 2
happens in `repositories.factory.create_repositories`, nowhere else.
"""

from __future__ import annotations

from dataclasses import dataclass

from config.settings import Settings
from repositories.base import RepositoryBundle
from repositories.chat_repository import JsonChatRepository
from repositories.factory import create_repositories
from services.attendance_service import AttendanceService
from services.chat_history_service import ChatHistoryService
from services.dashboard_service import DashboardService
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


def build_container(settings: Settings, repositories: RepositoryBundle | None = None) -> ServiceContainer:
    repos = repositories or create_repositories(settings)
    employees = EmployeeService(repos.employees)
    attendance = AttendanceService(repos.attendance, employees)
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

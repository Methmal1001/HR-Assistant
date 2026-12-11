"""Builds the repository set for the configured data source."""

from __future__ import annotations

from config.settings import Settings
from repositories.attendance_repository import JsonAttendanceRepository
from repositories.base import DataLoadError, RepositoryBundle
from repositories.employee_repository import JsonEmployeeRepository
from repositories.json_store import meta_reference_date
from repositories.leave_repository import JsonLeaveRepository


def create_repositories(settings: Settings, user=None) -> RepositoryBundle:
    """``user`` (services.auth_service.UserSession) is required for DATA_SOURCE=api: data is read with their session."""
    if settings.data_source == "json":
        data_dir = settings.data_dir
        employees = JsonEmployeeRepository(data_dir / "employees.json")
        attendance = JsonAttendanceRepository(data_dir / "attendance.json")
        leave = JsonLeaveRepository(data_dir / "leave_requests.json")
        return RepositoryBundle(
            employees=employees,
            attendance=attendance,
            leave=leave,
            source_name="Local demonstration data (JSON)",
            reference_date=meta_reference_date(attendance.meta),
        )

    if settings.data_source == "api":
        from repositories.api_repository import create_api_repositories

        if user is None:
            raise DataLoadError("Sign in to load the HR data.")
        return create_api_repositories(settings, user.client, user.username)

    raise DataLoadError(f"Unknown DATA_SOURCE '{settings.data_source}'.")

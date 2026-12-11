"""Employee repository implementations."""

from __future__ import annotations

from pathlib import Path

from models import Employee
from repositories.base import DataLoadError, EmployeeRepository
from repositories.json_store import load_records


class JsonEmployeeRepository(EmployeeRepository):
    """Reads employees from data/employees.json (Phase 1 demonstration data)."""

    def __init__(self, path: Path):
        self._employees, self.meta = load_records(path, Employee)
        ids = [e.employee_id for e in self._employees]
        if len(ids) != len(set(ids)):
            raise DataLoadError(f"'{path.name}' contains duplicate employee IDs.")
        if not self._employees:
            raise DataLoadError(f"'{path.name}' contains no employees.")

    def get_all(self) -> list[Employee]:
        return list(self._employees)

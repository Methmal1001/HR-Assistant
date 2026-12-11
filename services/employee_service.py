"""Employee business logic."""

from __future__ import annotations

import re

import pandas as pd

from models import Employee, EmploymentStatus
from repositories.base import EmployeeRepository

EMPLOYEE_COLUMNS = [
    "employee_id", "employee_name", "first_name", "last_name", "department", "designation",
    "email", "phone", "employment_status", "joining_date", "manager_id", "manager_name", "work_location",
]


class EmployeeService:
    def __init__(self, repository: EmployeeRepository):
        self._repo = repository
        self._employees: list[Employee] = []
        self._df = pd.DataFrame(columns=EMPLOYEE_COLUMNS)
        self.refresh()

    def refresh(self) -> None:
        self._employees = self._repo.get_all()
        by_id = {e.employee_id: e for e in self._employees}
        rows = []
        for e in self._employees:
            manager = by_id.get(e.manager_id) if e.manager_id else None
            rows.append({
                "employee_id": e.employee_id,
                "employee_name": e.full_name,
                "first_name": e.first_name,
                "last_name": e.last_name,
                "department": e.department,
                "designation": e.designation,
                "email": e.email,
                "phone": e.phone,
                "employment_status": e.employment_status.value,
                "joining_date": pd.Timestamp(e.joining_date),
                "manager_id": e.manager_id,
                "manager_name": manager.full_name if manager else None,
                "work_location": e.work_location,
            })
        self._df = pd.DataFrame(rows, columns=EMPLOYEE_COLUMNS).sort_values("employee_id", ignore_index=True)

    # --- Queries --------------------------------------------------------------
    def dataframe(self, include_resigned: bool = True) -> pd.DataFrame:
        df = self._df
        if not include_resigned:
            df = df[df["employment_status"] != EmploymentStatus.RESIGNED.value]
        return df.copy()

    def current(self) -> pd.DataFrame:
        return self.dataframe(include_resigned=False)

    def all(self) -> list[Employee]:
        return list(self._employees)

    def get(self, employee_id: str) -> Employee | None:
        return next((e for e in self._employees if e.employee_id == employee_id), None)

    def departments(self) -> list[str]:
        return sorted(self._df["department"].unique().tolist())

    def statuses(self) -> list[str]:
        order = [s.value for s in EmploymentStatus]
        present = set(self._df["employment_status"])
        return [s for s in order if s in present]

    def headcount(self) -> dict:
        counts = self._df["employment_status"].value_counts().to_dict()
        current = int(sum(v for k, v in counts.items() if k != EmploymentStatus.RESIGNED.value))
        return {
            "current": current,
            "total_records": int(len(self._df)),
            "resigned": int(counts.get(EmploymentStatus.RESIGNED.value, 0)),
            "by_status": {s: int(counts.get(s, 0)) for s in self.statuses()},
        }

    def department_distribution(self) -> pd.DataFrame:
        """Current employees per department, largest first."""
        df = self.current()
        out = df.groupby("department").size().reset_index(name="employees")
        return out.sort_values(["employees", "department"], ascending=[False, True], ignore_index=True)

    def by_department(self, department: str, include_resigned: bool = False) -> pd.DataFrame:
        df = self.dataframe(include_resigned=include_resigned)
        return df[df["department"] == department].reset_index(drop=True)

    def search(
        self,
        query: str = "",
        departments: list[str] | None = None,
        statuses: list[str] | None = None,
    ) -> pd.DataFrame:
        df = self._df
        if departments:
            df = df[df["department"].isin(departments)]
        if statuses:
            df = df[df["employment_status"].isin(statuses)]
        query = (query or "").strip().lower()
        if query:
            haystack = (
                df["employee_id"] + " " + df["employee_name"] + " " + df["designation"] + " "
                + df["email"] + " " + df["phone"] + " " + df["department"]
            ).str.lower()
            mask = pd.Series(True, index=df.index)
            for token in query.split():
                mask &= haystack.str.contains(token, regex=False)
            df = df[mask]
        return df.reset_index(drop=True)

    def find_in_text(self, text: str) -> list[Employee]:
        """Find employees referenced in free text by ID, full name, or a unique first/last name."""
        found: dict[str, Employee] = {}
        for emp_id in re.findall(r"\bemp\s?-?(\d{3,})\b", text, flags=re.IGNORECASE):
            emp = self.get(f"EMP{emp_id}")
            if emp:
                found[emp.employee_id] = emp
        lower = text.lower()
        for emp in self._employees:
            if re.search(rf"\b{re.escape(emp.full_name.lower())}\b", lower):
                found[emp.employee_id] = emp
        if not found:
            for attr in ("first_name", "last_name"):
                values = [getattr(e, attr).lower() for e in self._employees]
                for emp in self._employees:
                    name = getattr(emp, attr).lower()
                    if len(name) >= 4 and values.count(name) == 1 and re.search(rf"\b{re.escape(name)}\b", lower):
                        found[emp.employee_id] = emp
        return list(found.values())

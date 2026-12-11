import json
import shutil

import pytest

from config.settings import Settings
from models import Employee
from repositories import DataLoadError, create_repositories
from repositories.employee_repository import JsonEmployeeRepository
from repositories.leave_repository import JsonLeaveRepository
from models import LeaveStatus
import datetime as dt


def test_loads_all_repositories(settings):
    repos = create_repositories(settings)
    assert len(repos.employees.get_all()) >= 50
    assert repos.employees.get_by_id("EMP001") is not None
    assert repos.employees.get_by_id("EMP999") is None
    assert repos.reference_date == dt.date(2026, 12, 10)


def test_missing_file_gives_friendly_error(tmp_path):
    with pytest.raises(DataLoadError, match="not found"):
        JsonEmployeeRepository(tmp_path / "employees.json")


def test_invalid_json(tmp_path):
    path = tmp_path / "employees.json"
    path.write_text("{ not json", encoding="utf-8")
    with pytest.raises(DataLoadError, match="not valid JSON"):
        JsonEmployeeRepository(path)


def test_invalid_record_reports_field(tmp_path, data_dir):
    records = json.loads((data_dir / "employees.json").read_text())["records"]
    records[3]["email"] = "not-an-email"
    path = tmp_path / "employees.json"
    path.write_text(json.dumps({"records": records}))
    with pytest.raises(DataLoadError, match=r"record #4.*email"):
        JsonEmployeeRepository(path)


def test_duplicate_ids_rejected(tmp_path, data_dir):
    records = json.loads((data_dir / "employees.json").read_text())["records"]
    records.append(records[0])
    path = tmp_path / "employees.json"
    path.write_text(json.dumps(records))  # bare list is also accepted
    with pytest.raises(DataLoadError, match="duplicate"):
        JsonEmployeeRepository(path)


def test_wrong_shape_rejected(tmp_path):
    path = tmp_path / "employees.json"
    path.write_text(json.dumps({"items": []}))
    with pytest.raises(DataLoadError):
        JsonEmployeeRepository(path)


def test_models_accept_camel_case_for_phase2_api():
    emp = Employee.model_validate({
        "employeeId": "EMP100", "firstName": "Test", "lastName": "User", "department": "Finance",
        "designation": "Accountant", "email": "t.u@example.com", "phone": "+94 77 123 4567",
        "employmentStatus": "Active", "joiningDate": "2024-01-15",
    })
    assert emp.full_name == "Test User" and emp.is_current


def test_api_source_not_available_in_phase1(data_dir):
    with pytest.raises(DataLoadError, match="Phase 2"):
        create_repositories(Settings(data_dir=data_dir, data_source="api"))


def test_missing_data_dir(tmp_path):
    with pytest.raises(DataLoadError):
        create_repositories(Settings(data_dir=tmp_path / "nowhere"))


def test_leave_update_is_in_memory_only(data_dir, tmp_path):
    shutil.copy(data_dir / "leave_requests.json", tmp_path / "leave_requests.json")
    before = (tmp_path / "leave_requests.json").read_text()
    repo = JsonLeaveRepository(tmp_path / "leave_requests.json")
    pending = next(l for l in repo.get_all() if l.status == LeaveStatus.PENDING)
    updated = repo.update_status(pending.leave_id, LeaveStatus.APPROVED, dt.date(2026, 12, 10), "ok")
    assert updated.status == LeaveStatus.APPROVED
    assert repo.get_by_id(pending.leave_id).status == LeaveStatus.APPROVED
    assert (tmp_path / "leave_requests.json").read_text() == before

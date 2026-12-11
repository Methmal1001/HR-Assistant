"""The demo data must be realistic and internally consistent."""

import datetime as dt
import json
from collections import defaultdict

from utils.helpers import working_days


def _load(data_dir, name):
    return json.loads((data_dir / f"{name}.json").read_text(encoding="utf-8"))["records"]


def test_volume_requirements(data_dir):
    employees = _load(data_dir, "employees")
    attendance = _load(data_dir, "attendance")
    leaves = _load(data_dir, "leave_requests")
    assert len(employees) >= 50
    assert len({e["department"] for e in employees}) >= 5
    assert len({e["designation"] for e in employees}) >= 15
    assert len({a["date"] for a in attendance}) >= 30
    assert {a["status"] for a in attendance} == {"Present", "Late", "Absent", "On Leave"}
    assert {l["status"] for l in leaves} == {"Pending", "Approved", "Rejected"}
    assert len({l["leave_type"] for l in leaves}) >= 4


def test_on_leave_matches_approved_leave(data_dir):
    attendance = _load(data_dir, "attendance")
    leaves = _load(data_dir, "leave_requests")
    dates = {a["date"] for a in attendance}
    approved = set()
    for l in leaves:
        if l["status"] == "Approved":
            for d in working_days(dt.date.fromisoformat(l["start_date"]), dt.date.fromisoformat(l["end_date"])):
                if d.isoformat() in dates:
                    approved.add((l["employee_id"], d.isoformat()))
    on_leave = {(a["employee_id"], a["date"]) for a in attendance if a["status"] == "On Leave"}
    assert on_leave == approved


def test_pending_leave_is_in_the_future_and_no_overlaps(data_dir):
    attendance = _load(data_dir, "attendance")
    leaves = _load(data_dir, "leave_requests")
    ref = max(a["date"] for a in attendance)
    assert all(l["start_date"] > ref for l in leaves if l["status"] == "Pending")
    by_emp = defaultdict(list)
    for l in leaves:
        by_emp[l["employee_id"]].append((l["start_date"], l["end_date"]))
    for spans in by_emp.values():
        spans.sort()
        for (s1, e1), (s2, _) in zip(spans, spans[1:]):
            assert e1 < s2


def test_attendance_rules(data_dir):
    employees = {e["employee_id"]: e for e in _load(data_dir, "employees")}
    for a in _load(data_dir, "attendance"):
        emp = employees[a["employee_id"]]
        assert emp["employment_status"] != "Resigned"
        assert a["date"] >= emp["joining_date"]
        assert dt.date.fromisoformat(a["date"]).weekday() < 5
        if a["status"] == "Late":
            assert a["check_in"] > "08:45"
        elif a["status"] == "Present":
            assert a["check_in"] <= "08:45"
        else:
            assert a["check_in"] is None and a["check_out"] is None


def test_every_current_employee_scheduled_on_reference_day(data_dir):
    employees = _load(data_dir, "employees")
    attendance = _load(data_dir, "attendance")
    ref = max(a["date"] for a in attendance)
    current = {e["employee_id"] for e in employees if e["employment_status"] != "Resigned"}
    assert {a["employee_id"] for a in attendance if a["date"] == ref} == current


def test_generator_is_deterministic(tmp_path, data_dir):
    from scripts.generate_sample_data import generate
    generate(tmp_path)
    assert _load(tmp_path, "attendance") == _load(data_dir, "attendance")

"""Generate internally consistent, fictional HR demonstration data.

Usage (from the project root):
    python scripts/generate_sample_data.py                 # reference date = latest working day (today)
    python scripts/generate_sample_data.py --as-of 2027-01-15

The app also regenerates this data automatically each day (DEMO_DATA_AUTO_REFRESH=true), so the
data always runs up to the real current date. Today's records plan the whole day; the app hides
check-ins and check-outs that are later than the current time.

Consistency rules guaranteed by this generator:
* Attendance exists only for current (non-resigned) employees, on weekdays,
  from their joining date onwards.
* Every working day covered by an APPROVED leave request is an "On Leave"
  attendance record; no other record is "On Leave".
* Pending leave requests always start after the reference date.
* An employee's leave requests never overlap.
* "Late" means check-in after 08:45; "Present" means check-in at or before 08:45.
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from datetime import date, datetime, time, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_AS_OF = date(2026, 12, 10)  # fixed date used by the automated tests
SEED = 2026

FIRST_NAMES = [
    "Nimal", "Kasun", "Dilani", "Tharindu", "Sanduni", "Ruwan", "Ishara", "Chamari",
    "Pradeep", "Malsha", "Hasitha", "Nadeesha", "Lahiru", "Gayani", "Dinesh", "Anjali",
    "Sachin", "Kavindi", "Ravindu", "Shehani", "Asela", "Thilini", "Janaka", "Upeksha",
    "Mohamed", "Fathima", "Arjun", "Priya", "Suresh", "Lakshmi", "Chathura", "Hiruni",
    "Buddhika", "Nethmi", "Isuru", "Sewwandi", "Kamal", "Rashmi", "Yasas", "Dulani",
    "Amila", "Piumi", "Sajith", "Erandi", "Roshan", "Madhavi", "Nuwan", "Tharushi",
    "Vihanga", "Oshadi", "Ramesh", "Kumari", "Dasun", "Imasha", "Gihan", "Senuri",
]
LAST_NAMES = [
    "Perera", "Fernando", "Silva", "Jayasinghe", "Wickramasinghe", "Bandara", "Dissanayake",
    "Rathnayake", "Gunawardena", "Herath", "Karunaratne", "Wijesinghe", "Senanayake",
    "Amarasinghe", "Rajapaksha", "Ekanayake", "Kumara", "Weerasinghe", "Abeysekera",
    "Samarawickrama", "Liyanage", "Nanayakkara", "Hettiarachchi", "Mendis", "Rodrigo",
    "Cooray", "Jayawardena", "Ranasinghe", "Pathirana", "Munasinghe", "Ismail", "Nadarajah",
]

DEPARTMENT_ROLES = {
    "Human Resources": ["HR Manager", "Senior HR Executive", "HR Executive", "Payroll Officer",
                        "Recruitment Specialist", "HR Assistant"],
    "Information Technology": ["IT Manager", "Senior Software Engineer", "Senior Software Engineer",
                               "Software Engineer", "Software Engineer", "Software Engineer",
                               "QA Engineer", "Systems Administrator", "Network Engineer",
                               "IT Support Technician"],
    "Finance": ["Finance Manager", "Senior Accountant", "Accountant", "Accountant",
                "Accounts Executive", "Accounts Executive", "Financial Analyst"],
    "Sales & Marketing": ["Sales & Marketing Manager", "Marketing Lead", "Sales Executive",
                          "Sales Executive", "Sales Executive", "Sales Executive",
                          "Digital Marketing Executive", "Brand Executive",
                          "Business Development Executive"],
    "Operations": ["Operations Manager", "Operations Supervisor", "Operations Supervisor",
                   "Logistics Coordinator", "Logistics Coordinator", "Operations Executive",
                   "Operations Executive", "Operations Executive", "Procurement Officer"],
    "Customer Service": ["Customer Service Manager", "Customer Service Team Lead",
                         "Customer Service Agent", "Customer Service Agent", "Customer Service Agent",
                         "Customer Service Agent", "Customer Service Agent", "Quality Analyst"],
    "Administration": ["Administration Manager", "Office Administrator", "Admin Executive",
                       "Admin Executive", "Receptionist", "Facilities Coordinator", "Transport Officer"],
}

LOCATIONS = ["Head Office - Colombo", "Head Office - Colombo", "Head Office - Colombo", "Kandy Branch", "Galle Branch"]

LEAVE_RULES = {
    # type: (min working days, max working days, weight)
    "Annual Leave": (2, 5, 30),
    "Sick Leave": (1, 3, 28),
    "Casual Leave": (1, 2, 26),
    "Study Leave": (1, 3, 8),
    "No-Pay Leave": (1, 3, 8),
}
LEAVE_REASONS = {
    "Annual Leave": ["Family vacation", "Personal travel", "Family wedding", "Year-end holiday", "Home renovation"],
    "Sick Leave": ["Fever and flu", "Medical appointment", "Dental treatment", "Recovering from illness", "Migraine"],
    "Casual Leave": ["Personal matter", "Bank and documentation work", "Child's school event", "Family obligation"],
    "Study Leave": ["Professional examination", "University examination", "Certification exam preparation"],
    "No-Pay Leave": ["Extended personal matter", "Family emergency", "Exhausted paid leave balance"],
}


def working_days(start: date, end: date) -> list[date]:
    days, cur = [], start
    while cur <= end:
        if cur.weekday() < 5:
            days.append(cur)
        cur += timedelta(days=1)
    return days


def add_working_days(start: date, count: int) -> date:
    """Return the date of the `count`-th working day starting at `start` (inclusive)."""
    cur, seen = start, 0
    while True:
        if cur.weekday() < 5:
            seen += 1
            if seen == count:
                return cur
        cur += timedelta(days=1)


def latest_working_day(day: date) -> date:
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    return day


def next_weekday(day: date) -> date:
    while day.weekday() >= 5:
        day += timedelta(days=1)
    return day


def fmt_time(t: time) -> str:
    return t.strftime("%H:%M")


def build_employees(rng: random.Random, as_of: date) -> list[dict]:
    names: set[tuple[str, str]] = set()
    firsts = FIRST_NAMES[:]
    rng.shuffle(firsts)
    employees: list[dict] = []
    counter = 1
    managers: dict[str, str] = {}

    for dept, roles in DEPARTMENT_ROLES.items():
        for idx, role in enumerate(roles):
            first = firsts.pop()
            last = rng.choice(LAST_NAMES)
            while (first, last) in names:
                last = rng.choice(LAST_NAMES)
            names.add((first, last))
            emp_id = f"EMP{counter:03d}"
            counter += 1
            is_manager = idx == 0
            if is_manager:
                joining = date(rng.randint(2012, 2018), rng.randint(1, 12), rng.randint(1, 28))
            else:
                joining = date(rng.randint(2016, 2025), rng.randint(1, 12), rng.randint(1, 28))
            employees.append({
                "employee_id": emp_id,
                "first_name": first,
                "last_name": last,
                "department": dept,
                "designation": role,
                "email": f"{first.lower()}.{last.lower()}@democompany.example",
                "phone": f"+94 7{rng.choice([0, 1, 2, 5, 6, 7, 8])} {rng.randint(100, 999)} {rng.randint(1000, 9999)}",
                "employment_status": "Active",
                "joining_date": next_weekday(joining).isoformat(),
                "manager_id": None if is_manager else managers.get(dept),
                "work_location": "Head Office - Colombo" if is_manager else rng.choice(LOCATIONS),
            })
            if is_manager:
                managers[dept] = emp_id

    non_managers = [e for e in employees if e["manager_id"] is not None]
    rng.shuffle(non_managers)
    # 4 recent joiners on probation (two inside the attendance window)
    probation_dates = [as_of - timedelta(days=d) for d in (95, 70, 38, 23)]
    for emp, joined in zip(non_managers[0:4], probation_dates):
        emp["employment_status"] = "Probation"
        emp["joining_date"] = next_weekday(joined).isoformat()
    for emp in non_managers[4:9]:
        emp["employment_status"] = "Contract"
    for emp in non_managers[9:12]:
        emp["employment_status"] = "Resigned"
    return employees


def build_leaves(rng: random.Random, employees: list[dict], as_of: date) -> list[dict]:
    window_start = date(as_of.year, as_of.month, 1) - timedelta(days=170)
    window_end = as_of + timedelta(days=50)
    types = list(LEAVE_RULES)
    weights = [LEAVE_RULES[t][2] for t in types]
    booked: dict[str, list[tuple[date, date]]] = {}
    leaves: list[dict] = []

    def overlaps(emp_id: str, start: date, end: date) -> bool:
        return any(not (end < s or start > e) for s, e in booked.get(emp_id, []))

    def add(emp: dict, ltype: str, start: date, n_days: int, status: str) -> bool:
        end = add_working_days(start, n_days)
        if overlaps(emp["employee_id"], start - timedelta(days=1), end + timedelta(days=1)):
            return False
        if start < date.fromisoformat(emp["joining_date"]) + timedelta(days=30):
            return False
        if ltype == "Sick Leave":
            applied = min(start + timedelta(days=rng.randint(0, 2)), as_of)
        else:
            applied = start - timedelta(days=rng.randint(3, 21))
        applied = min(applied, as_of)
        reviewed = None
        note = None
        if status != "Pending":
            reviewed = min(max(applied + timedelta(days=rng.randint(1, 3)), applied), as_of)
            if status == "Rejected":
                note = rng.choice([
                    "Insufficient team cover during this period",
                    "Overlaps with month-end closing",
                    "Please reschedule after the project release",
                    "Leave balance insufficient",
                ])
            else:
                note = "Approved"
        booked.setdefault(emp["employee_id"], []).append((start, end))
        leaves.append({
            "employee_id": emp["employee_id"],
            "leave_type": ltype,
            "start_date": start.isoformat(),
            "end_date": end.isoformat(),
            "days": float(len(working_days(start, end))),
            "reason": rng.choice(LEAVE_REASONS[ltype]),
            "status": status,
            "applied_on": applied.isoformat(),
            "reviewed_on": reviewed.isoformat() if reviewed else None,
            "reviewer_note": note,
        })
        return True

    current = [e for e in employees if e["employment_status"] != "Resigned"]

    # Guarantee a realistic "on leave today" group (approved leave covering as_of).
    today_group = rng.sample(current, 3)
    for emp in today_group:
        start = next_weekday(as_of - timedelta(days=rng.randint(0, 2)))
        if start > as_of:
            start = as_of
        add(emp, rng.choice(["Annual Leave", "Sick Leave", "Casual Leave"]), start,
            max(1, len(working_days(start, as_of)) + rng.randint(0, 2)), "Approved")

    # Guarantee pending requests (all in the future).
    for emp in rng.sample(current, 9):
        start = next_weekday(as_of + timedelta(days=rng.randint(3, 40)))
        ltype = rng.choices(["Annual Leave", "Casual Leave", "Study Leave"], weights=[5, 3, 1])[0]
        lo, hi, _ = LEAVE_RULES[ltype]
        add(emp, ltype, start, rng.randint(lo, hi), "Pending")

    # General history.
    for emp in current:
        for _ in range(rng.randint(1, 3)):
            ltype = rng.choices(types, weights=weights)[0]
            lo, hi, _ = LEAVE_RULES[ltype]
            start = next_weekday(window_start + timedelta(days=rng.randint(0, (window_end - window_start).days)))
            if start > as_of:
                status = "Pending" if rng.random() < 0.6 else "Approved"
            else:
                status = "Approved" if rng.random() < 0.8 else "Rejected"
            if start <= as_of < add_working_days(start, hi) + timedelta(days=1):
                continue  # keep "on leave today" limited to the guaranteed group
            add(emp, ltype, start, rng.randint(lo, hi), status)

    leaves.sort(key=lambda l: (l["applied_on"], l["employee_id"]))
    for i, leave in enumerate(leaves, start=1):
        leave["leave_id"] = f"LV{i:04d}"
    return [{"leave_id": l.pop("leave_id"), **l} for l in leaves]


def build_attendance(rng: random.Random, employees: list[dict], leaves: list[dict], as_of: date) -> list[dict]:
    start = date(as_of.year, as_of.month, 1) - timedelta(days=61)
    start = date(start.year, start.month, 1)  # first day of the month two months back
    days = working_days(start, as_of)
    approved = {}
    for lv in leaves:
        if lv["status"] == "Approved":
            for d in working_days(date.fromisoformat(lv["start_date"]), date.fromisoformat(lv["end_date"])):
                approved[(lv["employee_id"], d)] = True

    records: list[dict] = []
    for emp in employees:
        if emp["employment_status"] == "Resigned":
            continue
        joined = date.fromisoformat(emp["joining_date"])
        absent_rate = rng.uniform(0.01, 0.05)
        late_rate = rng.choice([rng.uniform(0.03, 0.10)] * 4 + [rng.uniform(0.18, 0.30)])
        for d in days:
            if d < joined:
                continue
            rec = {"employee_id": emp["employee_id"], "date": d.isoformat(), "status": None,
                   "check_in": None, "check_out": None, "work_hours": None}
            if approved.get((emp["employee_id"], d)):
                rec["status"] = "On Leave"
            else:
                roll = rng.random()
                if roll < absent_rate:
                    rec["status"] = "Absent"
                else:
                    if roll < absent_rate + late_rate:
                        rec["status"] = "Late"
                        minutes = rng.randint(8 * 60 + 46, 10 * 60 + 5)
                    else:
                        rec["status"] = "Present"
                        minutes = rng.randint(7 * 60 + 50, 8 * 60 + 45)
                    check_in = time(minutes // 60, minutes % 60)
                    out_minutes = rng.randint(17 * 60, 18 * 60 + 40)
                    check_out = time(out_minutes // 60, out_minutes % 60)
                    rec["check_in"] = fmt_time(check_in)
                    rec["check_out"] = fmt_time(check_out)
                    rec["work_hours"] = round((out_minutes - minutes) / 60, 2)
            records.append(rec)

    records.sort(key=lambda r: (r["date"], r["employee_id"]))
    return [{"record_id": f"ATT{i:05d}", **r} for i, r in enumerate(records, start=1)]


def generate(out_dir: Path, as_of: date = DEFAULT_AS_OF, seed: int = SEED) -> dict[str, int]:
    rng = random.Random(seed)
    employees = build_employees(rng, as_of)
    leaves = build_leaves(rng, employees, as_of)
    attendance = build_attendance(rng, employees, leaves, as_of)
    meta = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "reference_date": as_of.isoformat(),
        "note": "Fictional demonstration data. Not real employee information.",
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    for name, payload in (("employees", employees), ("attendance", attendance), ("leave_requests", leaves)):
        (out_dir / f"{name}.json").write_text(
            json.dumps({"meta": meta, "records": payload}, indent=2), encoding="utf-8"
        )
    return {"employees": len(employees), "attendance": len(attendance), "leave_requests": len(leaves)}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--as-of", type=date.fromisoformat, default=latest_working_day(date.today()),
                        help="Reference ('today') date, YYYY-MM-DD. Default: latest working day (%(default)s)")
    parser.add_argument("--out", type=Path, default=ROOT / "data", help="Output folder")
    parser.add_argument("--seed", type=int, default=SEED)
    args = parser.parse_args()
    counts = generate(args.out, args.as_of, args.seed)
    print(f"Generated demo data in {args.out} (as of {args.as_of}): {counts}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

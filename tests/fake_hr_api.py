"""A fake HRManagement.API for tests: cookie sign-in with users and roles, sign-out, paging, rate limit.

No network: used through ``httpx.MockTransport(FakeApi())``.
"""

import datetime as dt
import json

import httpx

PASSWORD = "Sample@HR2026"
# username -> (userId, employeeId, roles, state)
USERS = {
    "sysadmin": (1, None, ["System Administrator"], "active"),
    "emp0002": (12, 2, ["Employee", "HR Manager"], "active"),
    "emp0001": (11, 1, ["Employee"], "active"),
    "locked.user": (90, None, ["HR Officer"], "locked"),
    "hr.temp": (91, None, ["HR Officer"], "disabled"),
}
EMPLOYEES = [
    {"id": 1, "employeeCode": "EMP0001", "firstName": "Kasun", "lastName": "Perera", "email": "kasun@sample-hr.test",
     "phoneNumber": "+94 77 000 0001", "dateOfJoining": "2015-09-23", "department": "Management",
     "designation": "General Manager", "employmentType": "Permanent", "employmentStatus": "Active",
     "reportingManagerId": None, "workLocation": "Head Office"},
    {"id": 2, "employeeCode": "EMP0002", "firstName": "Sanduni", "lastName": "de Silva", "email": "sanduni@sample-hr.test",
     "phoneNumber": "+94 77 000 0002", "dateOfJoining": "2020-01-06", "department": "Sales and Marketing",
     "designation": "Sales Executive", "employmentType": "Contract", "employmentStatus": "Active",
     "reportingManagerId": 1, "workLocation": "Head Office"},
    {"id": 3, "employeeCode": "EMP0003", "firstName": "Ruwan", "lastName": "Bandara", "email": "ruwan@sample-hr.test",
     "phoneNumber": "+94 77 000 0003", "dateOfJoining": "2019-03-01", "department": "Procurement",
     "designation": "Procurement Executive", "employmentType": "Permanent", "employmentStatus": "Resigned",
     "reportingManagerId": 1, "workLocation": "Head Office"},
]
REF = lambda i: {"id": i, "code": f"EMP000{i}", "name": "x", "department": "x"}  # noqa: E731


def _att(i, day, emp, code, status, tin=None, tout=None, work=None, shift="Standard Day"):
    return {"id": i, "attendanceDate": day, "employee": REF(emp), "inTime": tin, "outTime": tout, "breakMinutes": 60,
            "workMinutes": work, "statusCode": code, "status": status, "shift": shift, "source": "Device",
            "isSuspicious": False, "remarks": None}


ATTENDANCE = [
    _att(1, "2026-12-07", 1, "PRESENT", "Present", "08:40:00", "17:40:00", 480),
    _att(2, "2026-12-07", 2, "LATE", "Late", "09:25:00", "18:00:00", 455),
    _att(3, "2026-12-08", 1, "MISSING_OUT", "Missing Out-Time", "08:50:00"),
    _att(4, "2026-12-08", 2, "ABSENT", "Absent"),
    _att(5, "2026-12-09", 1, "HOLIDAY", "Holiday"),
    _att(6, "2026-12-09", 2, "LEAVE", "On Leave"),
    _att(7, "2026-12-08", 3, "PRESENT", "Present", "08:30:00", "17:00:00", 450),
    # duplicate punch for the same day
    _att(8, "2026-12-07", 1, "PRESENT", "Present", "08:42:00", "18:10:00", 508),
    # only one record on the last day: not a full sheet
    _att(9, "2026-12-10", 1, "MISSING_OUT", "Missing Out-Time", "08:20:00"),
]
LEAVES = [
    {"id": 5, "employee": REF(2), "leaveType": "Medical Leave", "startDate": "2026-12-09", "endDate": "2026-12-09",
     "totalDays": 1.0, "reason": "Flu", "status": "Approved", "approvedBy": "Kasun Perera",
     "appliedAt": "2026-12-08T10:00:00+05:30", "decidedAt": "2026-12-08T12:00:00+05:30"},
    {"id": 6, "employee": REF(1), "leaveType": "Annual Leave", "startDate": "2026-12-28", "endDate": "2026-12-29",
     "totalDays": 2.0, "reason": None, "status": "Pending", "approvedBy": None,
     "appliedAt": "2026-12-07T11:00:00+05:30", "decidedAt": None},
    {"id": 7, "employee": REF(1), "leaveType": "Casual Leave", "startDate": "2026-11-02", "endDate": "2026-11-02",
     "totalDays": 1.0, "reason": None, "status": "Cancelled", "approvedBy": None,
     "appliedAt": "2026-10-30T11:00:00+05:30", "decidedAt": None},
]



HOLIDAYS = [{"id": 1, "holidayDate": "2026-12-25", "name": "Christmas Day", "holidayType": "Public",
             "description": None}]
PAYROLL = [
    {"id": 1, "employee": {"id": 1, "code": "EMP0001", "name": "Kasun Perera", "department": "Management"},
     "payYear": 2026, "payMonth": 11, "basicSalary": 300000.0, "allowances": 50000.0, "overtimePay": 0.0,
     "grossSalary": 350000.0, "epfEmployee": 24000.0, "epfEmployer": 36000.0, "etf": 9000.0,
     "otherDeductions": 0.0, "netSalary": 326000.0},
    {"id": 2, "employee": {"id": 2, "code": "EMP0002", "name": "Sanduni de Silva", "department": "Sales and Marketing"},
     "payYear": 2026, "payMonth": 11, "basicSalary": 120000.0, "allowances": 10000.0, "overtimePay": 5000.0,
     "grossSalary": 135000.0, "epfEmployee": 9600.0, "epfEmployer": 14400.0, "etf": 3600.0,
     "otherDeductions": 0.0, "netSalary": 125400.0},
]
POLICIES = [
    {"id": 1, "policyCode": "POL-LV-01", "title": "Leave Policy", "category": "Leave", "currentVersion": "1.0",
     "effectiveDate": "2026-01-01", "approvalStatus": "Approved", "isSample": True,
     "content": "Employees receive 14 days of annual leave each year."},
    {"id": 2, "policyCode": "POL-RW-01", "title": "Remote Work Policy", "category": "Work", "currentVersion": "0.1",
     "effectiveDate": "2027-01-01", "approvalStatus": "Draft", "isSample": True, "content": "SECRET DRAFT TEXT"},
]
ROLES = [{"id": 1, "name": "System Administrator", "users": 1}, {"id": 2, "name": "HR Manager", "users": 1}]
ACCOUNTS = [{"id": u[0], "username": name, "email": f"{name}@sample-hr.test", "roles": u[2], "isActive": True}
            for name, u in USERS.items()]


def _classify(tin, tout, day):
    if day.weekday() >= 5:
        return "WEEKEND", "Weekend Work"
    if tin and not tout:
        return "MISSING_OUT", "Missing Out-Time"
    if tout and not tin:
        return "MISSING_IN", "Missing In-Time"
    return ("LATE", "Late") if tin > "09:00:00" else ("PRESENT", "Present")


class FakeApi:
    """Minimal stand-in for HRManagement.API."""

    def __init__(self, rate_limit_first=0):
        self.calls: list[str] = []
        self.rate_limit_left = rate_limit_first
        self.writes = 0
        self.sessions: dict[str, str] = {}  # cookie value -> username
        self.logins: list[str] = []
        self.logouts: list[str] = []
        self.created: list[dict] = []  # attendance records saved through POST /api/attendance

    def expire_all(self):
        self.sessions.clear()

    def page(self, items, request):
        p = int(request.url.params.get("page", 1))
        size = int(request.url.params.get("pageSize", 20))
        return {"items": items[(p - 1) * size:p * size], "page": p, "pageSize": size, "totalCount": len(items)}

    def _session_user(self, request):
        cookie = request.headers.get("cookie", "")
        for part in cookie.split(";"):
            name, _, value = part.strip().partition("=")
            if name == "hr.portal.auth" and value in self.sessions:
                return self.sessions[value]
        return None

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.calls.append(f"{request.method} {path}")
        if self.rate_limit_left > 0:
            self.rate_limit_left -= 1
            return httpx.Response(429, headers={"Retry-After": "1"})
        if path == "/api/auth/login" and request.method == "POST":
            body = json.loads(request.content)
            name = body.get("username", "")
            user = USERS.get(name)
            if user is None or user[3] == "disabled":
                return httpx.Response(401, json={"title": "Invalid username or password."})
            if user[3] == "locked":
                return httpx.Response(423, json={"title": "The account is temporarily locked."})
            if body.get("password") != PASSWORD:
                return httpx.Response(401, json={"title": "Invalid username or password."})
            token = f"sess{len(self.logins)}"
            self.sessions[token] = name
            self.logins.append(name)
            return httpx.Response(200, json={"userId": user[0], "username": name, "email": f"{name}@sample-hr.test",
                                             "employeeId": user[1], "roles": user[2]},
                                  headers={"Set-Cookie": f"hr.portal.auth={token}; Path=/; HttpOnly"})
        who = self._session_user(request)
        if path == "/api/auth/logout" and request.method == "POST":
            if who is None:
                return httpx.Response(401)
            self.logouts.append(who)
            self.sessions = {k: v for k, v in self.sessions.items() if v != who}
            return httpx.Response(204)
        if path in ("/api/attendance", "/api/attendance/preview") and request.method == "POST":
            if who is None:
                return httpx.Response(401)
            if len(USERS[who][2]) == 1 and "Employee" in USERS[who][2]:
                return httpx.Response(403)
            return self._attendance_write(json.loads(request.content), save=path == "/api/attendance")
        if request.method != "GET":
            self.writes += 1
            return httpx.Response(405)
        if who is None:
            return httpx.Response(401)
        if path == "/api/auth/me":
            u = USERS[who]
            return httpx.Response(200, json={"userId": u[0], "username": who, "roles": u[2]})
        if "Employee" in USERS[who][2] and len(USERS[who][2]) == 1:
            return httpx.Response(403)  # HrStaff policy
        if path == "/api/employees":
            listed = [{"id": e["id"], "employeeCode": e["employeeCode"]} for e in EMPLOYEES]
            return httpx.Response(200, json=self.page(listed, request))
        if path.startswith("/api/employees/"):
            emp = next(e for e in EMPLOYEES if e["id"] == int(path.rsplit("/", 1)[1]))
            return httpx.Response(200, json=emp)
        if path == "/api/shifts":
            return httpx.Response(200, json=[{"id": 1, "name": "Standard Day", "startTime": "09:00:00",
                                              "endTime": "17:30:00", "graceMinutes": 0}])
        if path == "/api/attendance/summary":
            return httpx.Response(200, json={"firstAvailable": "2026-12-07", "lastAvailable": "2026-12-10"})
        if path == "/api/attendance":
            lo, hi = request.url.params["from"], request.url.params["to"]
            items = [a for a in ATTENDANCE + self.created if lo <= a["attendanceDate"] <= hi]
            return httpx.Response(200, json=self.page(items, request))
        if path == "/api/leave/applications":
            return httpx.Response(200, json=self.page(LEAVES, request))
        if path == "/api/payroll/summary":
            return httpx.Response(200, json={
                "year": 2026, "month": 11, "employees": len(PAYROLL), "totalGross": 485000.0, "totalNet": 451400.0,
                "totalEpfEmployee": 33600.0, "totalEpfEmployer": 50400.0, "totalEtf": 12600.0,
                "totalOvertime": 5000.0, "periods": [{"year": 2026, "month": 11}]})
        if path == "/api/payroll":
            return httpx.Response(200, json=self.page(PAYROLL, request))
        if path == "/api/policies":
            return httpx.Response(200, json=[{k: v for k, v in p.items() if k != "content"} for p in POLICIES])
        if path.startswith("/api/policies/"):
            return httpx.Response(200, json=next(p for p in POLICIES if p["id"] == int(path.rsplit("/", 1)[1])))
        if path in ("/api/users", "/api/roles", "/api/audit-logs", "/api/settings"):
            if "System Administrator" not in USERS[who][2]:
                return httpx.Response(403)
            if path == "/api/users":
                return httpx.Response(200, json=self.page(ACCOUNTS, request))
            return httpx.Response(200, json=ROLES if path == "/api/roles" else [])
        if path == "/api/holidays":
            year = request.url.params.get("year", "2026")
            return httpx.Response(200, json=[h for h in HOLIDAYS if h["holidayDate"].startswith(year)])
        return httpx.Response(404)

    # --- POST /api/attendance(/preview): the same rules as AttendanceController -----------------------
    def _attendance_write(self, body, save):
        errors = []
        key = str(body.get("employee") or "").strip().lower()
        emp = next((e for e in EMPLOYEES if key in (e["employeeCode"].lower(),
                                                    f"{e['firstName']} {e['lastName']}".lower())), None)
        if emp is None:
            errors.append("No employee matches the given code or name.")
        day = dt.date.fromisoformat(body["attendanceDate"])
        tin, tout = body.get("inTime"), body.get("outTime")
        if day > dt.date.today():
            errors.append("The date is in the future.")
        if not tin and not tout:
            errors.append("Give at least an in-time or an out-time.")
        if tin and tout and tout <= tin:
            errors.append("The out-time must be after the in-time.")
        if emp and any(a["employee"]["id"] == emp["id"] and a["attendanceDate"] == body["attendanceDate"]
                       for a in ATTENDANCE + self.created):
            errors.append("This employee already has an attendance record for that day.")
        code, status = _classify(tin, tout, day)
        work = None
        if tin and tout:
            h1, m1 = map(int, tin.split(":")[:2])
            h2, m2 = map(int, tout.split(":")[:2])
            work = max(0, (h2 * 60 + m2) - (h1 * 60 + m1) - 60)
        ref = ({"id": emp["id"], "code": emp["employeeCode"], "name": f"{emp['firstName']} {emp['lastName']}",
                "department": emp["department"]} if emp else None)
        record = {"attendanceDate": body["attendanceDate"], "employee": ref, "inTime": tin, "outTime": tout,
                  "workMinutes": work, "statusCode": code, "status": status, "shift": "Standard Day",
                  "remarks": body.get("remarks")}
        if not save:
            return httpx.Response(200, json={**record, "errors": errors})
        if errors:
            return httpx.Response(400, json={"title": "One or more validation errors occurred.",
                                             "errors": {"entry": errors}})
        record = {**record, "id": 1000 + len(self.created), "breakMinutes": 60, "source": "Manual",
                  "isSuspicious": False}
        self.created.append(record)
        return httpx.Response(201, json=record)
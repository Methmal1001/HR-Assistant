"""Live HR API look-ups for the AI assistant.

When a question is about something the app does not keep locally (payroll, leave balances, policies, performance,
training, disciplinary cases, documents, holidays, designations, shifts, user accounts, the audit log, ...), the
matching HR API endpoint is read with the signed-in user's session. The rows become FACTS and a "Data used for
this answer" table; the language model only explains them. The API decides what each role may see.
"""

from __future__ import annotations

import datetime as dt
import logging
import re
from dataclasses import dataclass, field

import pandas as pd

from repositories.api_repository import HRApiError, SessionExpiredError
from services.hr_api_service import HRApiGateway, PermissionDeniedError
from utils.formatters import fmt_date

logger = logging.getLogger(__name__)

MAX_FACT_ROWS = 40

# tool -> question pattern
TOOL_PATTERNS: dict[str, str] = {
    "payroll": r"\b(payroll|salar(y|ies)|net pay|gross pay|basic pay|epf|etf|overtime pay|pay ?slip|wages?)\b",
    "leave_balances": r"\b(leave balances?|balance of leave|remaining leave|entitle(d|ment)s?|days left|"
                      r"(leave|days)\b.{0,40}\b(left|remaining|balance))\b",
    "leave_types": r"\b(leave types?|types of leave|kinds of leave)\b",
    "policies": r"\b(polic(y|ies)|rules? (on|for|about)|handbook|guidelines?)\b",
    "performance": r"\b(performance|appraisals?|ratings?|performance reviews?)\b",
    "training": r"\b(training|courses?|certificat(e|ion)s?|workshops?)\b",
    "disciplinary": r"\b(disciplinar(y|ies)|misconduct|warning letters?|written warnings?|cases?)\b",
    "documents": r"\b(documents?|files? (of|for)|uploaded|nic copy|cv)\b",
    "holidays": r"\b(holidays?|poya|public holiday|mercantile)\b",
    "designations": r"\b(designations?|job titles?|grades?|positions?)\b",
    "shifts": r"\b(shifts?|working hours|shift times?|grace (time|minutes))\b",
    "departments": r"\b(list of departments|all departments|how many departments|department heads?)\b",
    "headcount": r"\b(employment types?|permanent|contract employees|work locations?|headcount report)\b",
    "late_report": r"\b(late arrivals? report|punctuality report|most late|late (ranking|leaders))\b",
    "users": r"\b(user accounts?|users?|login accounts?|locked accounts?|accounts?)\b",
    "roles": r"\b(roles?|permissions?|system administrators?|admins?|hr officers?|hr managers?|"
             r"operating officers?)\b",
    "audit": r"\b(audit|activity log|login history|who (logged|signed) in|sign-?ins?|log ?ins?|logins)\b",
    "settings": r"\b(system settings?|configuration|config)\b",
}
# Ambiguous words that need extra context before a tool runs
NEEDS_CONTEXT = {
    "users": r"\b(user accounts?|system users|users? list|list (of )?(all )?users|login accounts?|locked (user )?accounts?|disabled (user )?accounts?|usernames?)\b",
    "disciplinary": r"\b(disciplinar(y|ies)|misconduct|warning letters?|written warnings?|disciplinary cases?)\b",
    "documents": r"\b(employee documents?|documents? (of|for|uploaded)|uploaded documents?|document list)\b",
}


@dataclass
class ToolResult:
    title: str
    facts: str
    table: pd.DataFrame | None = None
    notes: list[str] = field(default_factory=list)


def detect_tools(question: str) -> list[str]:
    q = question.lower()
    tools = []
    for name, pattern in TOOL_PATTERNS.items():
        check = NEEDS_CONTEXT.get(name, pattern)
        if re.search(check, q):
            tools.append(name)
    return tools


def flatten(rows: list[dict]) -> pd.DataFrame:
    """API rows -> a readable table (nested employee -> name/code/department, lists joined, ids dropped)."""
    out = []
    for r in rows:
        flat: dict = {}
        for k, v in r.items():
            if k in ("id", "categoryId", "departmentId", "isSample"):
                continue
            if isinstance(v, dict) and {"code", "name"} <= set(v):
                flat["Employee"] = v.get("name")
                flat["Code"] = v.get("code")
                if v.get("department"):
                    flat["Department"] = v.get("department")
            elif isinstance(v, list):
                flat[_label(k)] = ", ".join(str(x) for x in v)
            else:
                flat[_label(k)] = v
        out.append(flat)
    df = pd.DataFrame(out)
    for col in df.columns:
        if df[col].dtype == object or pd.api.types.is_string_dtype(df[col]):
            sample = df[col].dropna().astype(str)
            if len(sample) and sample.str.match(r"^\d{4}-\d{2}-\d{2}T").all():
                df[col] = pd.to_datetime(df[col], errors="coerce", utc=True).dt.tz_convert(None).dt.strftime(
                    "%d %b %Y %I:%M %p")
            elif len(sample) and sample.str.match(r"^\d{4}-\d{2}-\d{2}$").all():
                df[col] = pd.to_datetime(df[col], errors="coerce").dt.strftime("%d %b %Y")
    return df


def _label(key: str) -> str:
    words = re.sub(r"([a-z])([A-Z])", r"\1 \2", key).replace("_", " ")
    words = words[0].upper() + words[1:] if words else words
    return (words.replace("Epf", "EPF").replace("Etf", "ETF").replace("Nic", "NIC")
            .replace("Is Active", "Active").replace("Ip Address", "IP address"))


def _table_text(df: pd.DataFrame, limit: int = MAX_FACT_ROWS) -> str:
    if df.empty:
        return "(no rows)"
    head = df.head(limit)
    lines = ["| " + " | ".join(map(str, head.columns)) + " |", "|" + "---|" * len(head.columns)]
    for row in head.itertuples(index=False):
        lines.append("| " + " | ".join("" if pd.isna(v) else str(v) for v in row) + " |")
    if len(df) > limit:
        lines.append(f"(+{len(df) - limit} more rows not shown; the full list is in the data table)")
    return "\n".join(lines)


class ApiTools:
    """Runs the HR API look-ups that a question needs."""

    def __init__(self, gateway: HRApiGateway, employees, today: dt.date):
        self.gateway = gateway
        self.employees = employees
        self.today = today

    def run(self, question: str, department: str | None = None, employee_codes: list[str] | None = None,
            month: tuple[int, int] | None = None) -> list[ToolResult]:
        results = []
        for tool in detect_tools(question)[:3]:  # at most three look-ups per question
            try:
                result = getattr(self, f"_{tool}")(question, department, employee_codes or [], month)
            except SessionExpiredError:
                raise
            except PermissionDeniedError as exc:
                result = ToolResult(tool, f"ACCESS: {exc} Tell the user their role cannot see this.")
            except HRApiError as exc:
                logger.warning("HR API look-up %s failed: %s", tool, exc)
                result = ToolResult(tool, f"The HR system could not provide {tool.replace('_', ' ')}: {exc}")
            if result:
                results.append(result)
        return results

    # --- helpers -----------------------------------------------------------------------
    def _rows(self, key: str, department: str | None, codes: list[str], **params) -> pd.DataFrame:
        df = flatten(self.gateway.read(key, **params))
        if department and "Department" in df.columns:
            df = df[df["Department"] == department]
        if codes and "Code" in df.columns:
            df = df[df["Code"].isin(codes)]
        return df.reset_index(drop=True)

    def _result(self, title: str, df: pd.DataFrame, intro: str = "") -> ToolResult:
        return ToolResult(title, f"{title.upper()} (live from the HR system, {len(df)} row(s)):\n"
                                 + (intro + "\n" if intro else "") + _table_text(df), df)

    # --- tools -------------------------------------------------------------------------
    def _payroll(self, q, dept, codes, month):
        year, mon = month or (None, None)
        summary = self.gateway.payroll_summary(year, mon)
        periods = summary.get("periods") or []
        if not year and periods:
            year, mon = periods[0]["year"], periods[0]["month"]
            summary = self.gateway.payroll_summary(year, mon)
        df = self._rows("payroll", dept, codes, year=year, month=mon)
        keep = [c for c in ["Employee", "Code", "Department", "Pay Year", "Pay Month", "Basic Salary", "Allowances",
                            "Overtime Pay", "Gross Salary", "EPF Employee", "EPF Employer", "ETF",
                            "Other Deductions", "Net Salary"] if c in df.columns]
        df = df[keep].sort_values("Net Salary", ascending=False) if "Net Salary" in df.columns else df
        intro = (f"Period {summary.get('year')}-{summary.get('month'):02d}: {summary.get('employees')} employees, "
                 f"total gross LKR {summary.get('totalGross'):,.2f}, total net LKR {summary.get('totalNet'):,.2f}, "
                 f"EPF employee {summary.get('totalEpfEmployee'):,.2f}, EPF employer "
                 f"{summary.get('totalEpfEmployer'):,.2f}, ETF {summary.get('totalEtf'):,.2f}, overtime "
                 f"{summary.get('totalOvertime'):,.2f}. Available periods: "
                 + ", ".join(f"{p['year']}-{p['month']:02d}" for p in periods[:12]) + ". Amounts are LKR."
                 if summary.get("month") else "")
        return self._result(f"Payroll {year}-{mon:02d}" if mon else "Payroll", df, intro)

    def _leave_balances(self, q, dept, codes, month):
        df = self._rows("leave_balances", dept, codes, year=self.today.year)
        m = re.search(r"\b(annual|casual|medical|maternity|paternity|no-?pay)\b", q.lower())
        if m and "Leave Type" in df.columns:
            df = df[df["Leave Type"].str.lower().str.startswith(m.group(1).replace("nopay", "no-pay"))]
        return self._result(f"Leave balances {self.today.year}", df)

    def _leave_types(self, q, dept, codes, month):
        return self._result("Leave types", flatten(self.gateway.read("leave_types")))

    def _policies(self, q, dept, codes, month):
        raw = self.gateway.read("policies")
        df = flatten(raw)
        stop = {"policy", "policies", "what", "is", "the", "our", "about", "for", "on", "of", "a", "an", "rules",
                "rule", "tell", "me", "show", "give", "company", "hr", "explain", "does", "say", "says", "do", "we",
                "have", "any", "and", "in", "how", "many", "list", "all"}
        words = [w for w in re.findall(r"[a-z]+", q.lower()) if w not in stop and len(w) > 2]
        if words and "Title" in df.columns:
            score = df.apply(lambda r: sum(w in f"{r.get('Title', '')} {r.get('Category', '')}".lower()
                                           for w in words), axis=1)
            best = df[score == score.max()] if score.max() > 0 else df.iloc[0:0]
        else:
            best = df.iloc[0:0]
        if 1 <= len(best) <= 2:
            parts = []
            for _, row in best.iterrows():
                pid = raw[int(row.name)]["id"]
                detail = self.gateway.policy(pid)
                approved = str(detail.get("approvalStatus", "")).lower() == "approved"
                content = str(detail.get("content") or "")[:1500]
                parts.append(f"POLICY {detail.get('policyCode')} \"{detail.get('title')}\" (category "
                             f"{detail.get('category')}, version {detail.get('currentVersion')}, effective "
                             f"{detail.get('effectiveDate')}, status {detail.get('approvalStatus')}"
                             f"{', SAMPLE text' if detail.get('isSample') else ''}):\n"
                             + (content if approved else "(not approved - do not quote its text, only name it)"))
            return ToolResult("HR policy", "\n\n".join(parts), best)
        return self._result("HR policies", df)

    def _performance(self, q, dept, codes, month):
        df = self._rows("performance", dept, codes)
        if "Rating" in df.columns:
            df = df.sort_values("Rating", ascending=False)
        avg = f"Average rating {df['Rating'].astype(float).mean():.2f} (1-5 scale)." if len(df) and "Rating" in df else ""
        return self._result("Performance reviews", df, avg)

    def _training(self, q, dept, codes, month):
        return self._result("Training records", self._rows("training", dept, codes))

    def _disciplinary(self, q, dept, codes, month):
        return self._result("Disciplinary cases", self._rows("disciplinary", dept, codes))

    def _documents(self, q, dept, codes, month):
        return self._result("Employee documents", self._rows("documents", dept, codes))

    def _holidays(self, q, dept, codes, month):
        raw = self.gateway.read("holidays", year=self.today.year)
        df = flatten(raw)
        upcoming = [h for h in raw
                    if h.get("holidayDate", "") >= self.today.isoformat()]
        intro = (f"Today is {fmt_date(self.today)}. Next holiday: {upcoming[0]['name']} on "
                 f"{fmt_date(dt.date.fromisoformat(upcoming[0]['holidayDate']))}." if upcoming else "")
        return self._result(f"Holidays {self.today.year}", df, intro)

    def _designations(self, q, dept, codes, month):
        return self._result("Designations", self._rows("designations", dept, []))

    def _shifts(self, q, dept, codes, month):
        return self._result("Shifts", flatten(self.gateway.read("shifts")))

    def _departments(self, q, dept, codes, month):
        return self._result("Departments", flatten(self.gateway.read("departments")))

    def _headcount(self, q, dept, codes, month):
        return self._result("Headcount by department, employment type and location",
                            self._rows("headcount", dept, []))

    def _late_report(self, q, dept, codes, month):
        params = {}
        if month:
            import calendar
            params = {"from": dt.date(month[0], month[1], 1).isoformat(),
                      "to": dt.date(month[0], month[1], calendar.monthrange(*month)[1]).isoformat()}
        return self._result("Late arrivals ranking (HR system report)", self._rows("late_report", dept, [], **params))

    def _users(self, q, dept, codes, month):
        df = self._rows("users", None, [])
        return self._result("User accounts", df.drop(columns=[c for c in ("Email",) if c in df.columns]))

    def _roles(self, q, dept, codes, month):
        return self._result("Roles", flatten(self.gateway.read("roles")))

    def _audit(self, q, dept, codes, month):
        params = {}
        for action in ("LOGIN_FAILED", "LOGIN_SUCCESS", "LOGOUT", "ATTENDANCE_MANUAL_ENTRY"):
            if action.lower().replace("_", " ") in q.lower().replace("-", " ") or \
                    (action == "LOGIN_FAILED" and re.search(r"failed (log ?ins?|sign-?ins?)", q.lower())) or \
                    (action == "ATTENDANCE_MANUAL_ENTRY" and "manual" in q.lower()):
                params["action"] = action
        rows = self.gateway._list("/api/audit-logs", limit=60, sortDir="desc", **params)
        return self._result("Audit log (latest first)", flatten(rows))

    def _settings(self, q, dept, codes, month):
        return self._result("System settings", flatten(self.gateway.read("settings")))

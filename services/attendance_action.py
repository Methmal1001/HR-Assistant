"""AI action: add a manual attendance record to the HR system from a chat request.

1. ``wants_add_attendance`` recognises the request ("Add attendance for EMP0012 today, in 08:30 out 17:30").
2. ``plan`` reads employee, date, clock-in / clock-out and remarks from the text (rules first; the local model
   fills gaps when the wording is unusual). Anything missing is asked for.
3. The entry is checked by the HR API (``POST /api/attendance/preview`` - same rules as the save, nothing saved).
4. The user sees exactly what will be stored and must click **Confirm**; only then ``POST /api/attendance`` saves
   it (the API checks again and writes an ATTENDANCE_MANUAL_ENTRY audit entry under the user's own account).
"""

from __future__ import annotations

import datetime as dt
import logging
import re
from dataclasses import dataclass, field

from services.hr_api_service import AttendanceEntry, AttendancePreview, HRApiGateway
from services.ollama_service import OllamaError, OllamaService
from utils.helpers import MONTH_ABBR, MONTH_NAMES, parse_date

logger = logging.getLogger(__name__)

ADD_VERBS = r"(add|record|enter|mark|log|create|insert|register|save|put|update|submit|key in|capture)"
ADD_OBJECTS = r"(attendance|check-?ins?|clock-?ins?|in-?time|punch(es)?|arrival|time ?sheet|manual entry)"
WANTS_ADD = [
    rf"\b{ADD_VERBS}\b.{{0,80}}\b{ADD_OBJECTS}\b",
    rf"\b{ADD_OBJECTS}\b.{{0,40}}\b(add|record|entry|enter)\b",
    r"\bmark\b.{0,60}\b(present|late)\b",
]
CANCEL_WORDS = r"^\s*(cancel|stop|never ?mind|forget it|no|abort)\b"

_T = r"(\d{1,2})(?:[:.](\d{2}))?\s*(a\.?\s?m\.?|p\.?\s?m\.?)?"
TIME_TOKEN = re.compile(rf"(?<![\d/-])(\d{{1,2}})(?:([:.])(\d{{2}}))?\s*(a\.?\s?m\.?|p\.?\s?m\.?)?(?![\d/-])", re.I)
IN_WORDS = r"(?:in|clock(?:ed)?[- ]?in|check(?:ed)?[- ]?in|in[- ]?time|arriv\w*|came(?: in)?|from|start\w*|at)"
OUT_WORDS = r"(?:out|clock(?:ed)?[- ]?out|check(?:ed)?[- ]?out|out[- ]?time|left|leav\w*|to|until|till|end\w*)"


def wants_add_attendance(text: str) -> bool:
    q = text.lower()
    return any(re.search(p, q) for p in WANTS_ADD)


def is_cancel(text: str) -> bool:
    return bool(re.search(CANCEL_WORDS, text.lower()))


@dataclass
class AttendancePlan:
    entry: AttendanceEntry | None = None
    preview: AttendancePreview | None = None
    missing: list[str] = field(default_factory=list)
    message: str = ""

    @property
    def ready(self) -> bool:
        return self.preview is not None and self.preview.ok


# ------------------------------------------------------------------------------------------- parsing
def _times(text: str) -> list[tuple[int, dt.time, bool]]:
    """(position, time, has_am_pm) for each clock time in the text (needs ':'/'.' minutes or am/pm)."""
    found = []
    for m in TIME_TOKEN.finditer(text):
        hour, sep, minute, ampm = int(m.group(1)), m.group(2), m.group(3), m.group(4)
        if not sep and not ampm:
            continue  # a bare number ("11 Dec", "3 days") is not a time
        minute = int(minute or 0)
        if ampm:
            if hour < 1 or hour > 12:
                continue
            pm = ampm.lower().startswith("p")
            hour = (hour % 12) + (12 if pm else 0)
        if hour > 23 or minute > 59:
            continue
        found.append((m.start(), dt.time(hour, minute), bool(ampm)))
    return found


def _labelled(text: str, words: str) -> tuple[dt.time, bool] | None:
    m = re.search(rf"\b{words}\b[^\d]{{0,14}}{_T}", text, re.I)
    if not m:
        return None
    for pos, t, has_ampm in _times(text[m.start():]):
        return t, has_ampm
    return None


def parse_times(text: str) -> tuple[dt.time | None, dt.time | None]:
    """Clock-in and clock-out from text such as 'in 8:30 out 5:30pm', 'from 08.15 to 17.40', '9:05am'."""
    t_in = _labelled(text, IN_WORDS)
    t_out = _labelled(text, OUT_WORDS)
    times = _times(text)
    if t_in is None and t_out is None and times:
        t_in = (times[0][1], times[0][2])
        if len(times) > 1:
            t_out = (times[1][1], times[1][2])
    if t_in and t_out and t_in[0] == t_out[0] and len(times) > 1:  # same token matched twice
        t_out = (times[1][1], times[1][2])
    cin = t_in[0] if t_in else None
    cout = t_out[0] if t_out else None
    # 12-hour times without am/pm: a clock-out earlier than the clock-in (or before 8) is in the afternoon
    if cout and t_out and not t_out[1] and cout.hour < 12 and (cout.hour <= 7 or (cin and cout <= cin)):
        cout = cout.replace(hour=cout.hour + 12)
    if cin and t_in and not t_in[1] and cin.hour <= 5:
        cin = cin.replace(hour=cin.hour + 12)
    return cin, cout


def parse_any_date(text: str, today: dt.date) -> dt.date | None:
    """Dates incl. '11 Dec', 'Dec 11 2026', '11/12/2026' (day first), 'today', 'yesterday'."""
    q = text.lower()
    m = re.search(r"\b(\d{1,2})[/-](\d{1,2})[/-](\d{4})\b", q)
    if m:
        try:
            return dt.date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
        except ValueError:
            return None
    abbr = "|".join(a for a in MONTH_ABBR if a != "may")
    m = re.search(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+({abbr})\.?(?:\s+(\d{{4}}))?\b", q) or None
    if m:
        try:
            return dt.date(int(m.group(3) or today.year), MONTH_ABBR[m.group(2)], int(m.group(1)))
        except ValueError:
            return None
    m = re.search(rf"\b({abbr})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?(?:,?\s+(\d{{4}}))?\b", q)
    if m:
        try:
            return dt.date(int(m.group(3) or today.year), MONTH_ABBR[m.group(1)], int(m.group(2)))
        except ValueError:
            return None
    if "yesterday" in q:
        return today - dt.timedelta(days=1)  # the calendar day before (weekend work can be recorded too)
    if "tomorrow" in q:
        return today + dt.timedelta(days=1)  # the HR system refuses future dates; it explains why
    return parse_date(text, today)


def parse_remarks(text: str) -> str | None:
    m = re.search(r"\b(?:remarks?|reason|note|comment)s?\s*[:=\-]\s*(.+)$", text, re.I)
    return m.group(1).strip().strip("\"'")[:300] if m else None


# ------------------------------------------------------------------------------------------- service
class AttendanceActionService:
    def __init__(self, gateway: HRApiGateway, employees, ollama: OllamaService | None, today: dt.date):
        self.gateway = gateway
        self.employees = employees
        self.ollama = ollama
        self.today = today

    def _employee(self, text: str) -> tuple[str | None, str | None]:
        """(employee code, problem) from the text."""
        codes = [f"EMP{d}" for d in re.findall(r"\bemp\s?-?(\d{3,})\b", text, re.I)]
        for code in codes:
            emp = self.employees.get(code) or self.employees.get(f"EMP{int(code[3:]):04d}")
            if emp:
                return emp.employee_id, None
        if codes:
            return None, f"I couldn't find employee {codes[0]}."
        matches = self.employees.find_in_text(text)
        if len(matches) == 1:
            return matches[0].employee_id, None
        if len(matches) > 1:
            names = ", ".join(f"{e.full_name} ({e.employee_id})" for e in matches[:5])
            return None, f"Several employees match: {names}. Please give the employee code."
        return None, None

    def _llm_extract(self, text: str) -> dict:
        if self.ollama is None:
            return {}
        schema = {
            "type": "object",
            "properties": {
                "employee": {"type": "string", "description": "employee code like EMP0012 or the person's name"},
                "date": {"type": "string", "description": "YYYY-MM-DD, empty if not given"},
                "clock_in": {"type": "string", "description": "HH:MM 24-hour, empty if not given"},
                "clock_out": {"type": "string", "description": "HH:MM 24-hour, empty if not given"},
                "remarks": {"type": "string"},
            },
            "required": ["employee", "date", "clock_in", "clock_out", "remarks"],
        }
        messages = [
            {"role": "system", "content": "Extract a manual attendance entry from the HR officer's message. "
                                          f"Today is {self.today.isoformat()} ({self.today:%A}). Use empty strings "
                                          "for anything not stated. Never invent values."},
            {"role": "user", "content": text},
        ]
        try:
            return self.ollama.chat_json(messages, schema)
        except OllamaError as exc:
            logger.info("Attendance extraction by the model failed: %s", exc)
            return {}

    def plan(self, text: str) -> AttendancePlan:
        code, problem = self._employee(text)
        day = parse_any_date(text, self.today)
        cin, cout = parse_times(text)
        remarks = parse_remarks(text)

        if (code is None and problem is None) or (cin is None and cout is None):
            data = self._llm_extract(text)
            if (code is None and problem is None and data.get("employee")
                    and str(data["employee"]).strip().lower() in text.lower()):
                code, problem = self._employee(data["employee"])
                if code is None and problem is None:
                    code = data["employee"].strip()[:100] or None  # the API matches names itself
            # Only accept what is really in the user's words - the model must not invent values.
            if cin is None and cout is None:
                cin, cout = _hhmm(data.get("clock_in")), _hhmm(data.get("clock_out"))
                cin = cin if _mentioned(cin, text) else None
                cout = cout if _mentioned(cout, text) else None
            if day is None and data.get("date"):
                try:
                    day = dt.date.fromisoformat(data["date"])
                except ValueError:
                    day = None
                if day and not re.search(rf"\b0?{day.day}(st|nd|rd|th)?\b", text):
                    day = None
            llm_remarks = (data.get("remarks") or "").strip()
            if not remarks and llm_remarks and llm_remarks.lower() in text.lower():
                remarks = llm_remarks

        missing = []
        if problem:
            return AttendancePlan(message=problem, missing=["employee"])
        if not code:
            missing.append("the employee (name or code, e.g. EMP0012)")
        if cin is None and cout is None:
            missing.append("the clock-in and/or clock-out time (e.g. in 08:30 out 17:30)")
        if missing:
            return AttendancePlan(missing=missing, message="To add the attendance record I still need "
                                                           + " and ".join(missing) + ".")
        entry = AttendanceEntry(employee=code, attendance_date=day or self.today, in_time=cin, out_time=cout,
                                remarks=remarks)
        preview = self.gateway.preview_attendance(entry)
        if preview.errors:
            msg = "The HR system will not accept this entry:\n" + "\n".join(f"- {e}" for e in preview.errors)
        else:
            msg = ("Please check this attendance entry. It has been validated by the HR system but **not saved "
                   "yet** - click **Confirm and save** to add it, or **Cancel**.")
        return AttendancePlan(entry=entry, preview=preview, message=msg)

    def save(self, entry: AttendanceEntry) -> dict:
        return self.gateway.create_attendance(entry)


def _mentioned(t: dt.time | None, text: str) -> bool:
    """True if the hour of ``t`` appears as a number in the text (in 24- or 12-hour form)."""
    if t is None:
        return False
    hours = {t.hour, t.hour % 12 or 12}
    return any(re.search(rf"(?<!\d)0?{h}(?!\d)", text) for h in hours)


def _hhmm(value) -> dt.time | None:
    m = re.match(r"^\s*(\d{1,2})[:.](\d{2})", str(value or ""))
    if not m:
        return None
    h, mi = int(m.group(1)), int(m.group(2))
    return dt.time(h, mi) if h < 24 and mi < 60 else None

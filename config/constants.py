"""Application-wide constants (business rules, labels, palette)."""

from __future__ import annotations

from datetime import time

APP_VERSION = "1.0.0"
APP_PHASE = "Phase 1 - Standalone (local demonstration data)"
APP_TAGLINE = "Workforce insights powered by local AI"

# --- Attendance business rules -----------------------------------------------
SHIFT_START = time(8, 30)
LATE_AFTER = time(8, 45)  # check-in strictly after this time counts as "Late"
SHIFT_END = time(17, 0)
# Today's attendance follows the clock: until this time, employees without a check-in are
# "Not Checked In" (they may still arrive); after it they count as "Absent".
ABSENT_CUTOFF = time(12, 0)
NOT_CHECKED_IN = "Not Checked In"

ATTENDANCE_RATE_DEFINITION = (
    "Attendance rate = (Present + Late) / (Scheduled employees - On approved leave)."
)

DEPARTMENTS = [
    "Human Resources",
    "Information Technology",
    "Finance",
    "Sales & Marketing",
    "Operations",
    "Customer Service",
    "Administration",
]

DEPARTMENT_SHORT = {
    "Human Resources": "HR",
    "Information Technology": "IT",
    "Finance": "Finance",
    "Sales & Marketing": "Sales & Mkt",
    "Operations": "Operations",
    "Customer Service": "Customer Svc",
    "Administration": "Admin",
}

# Regex patterns used by the AI assistant to recognise departments in questions.
# Short, ambiguous aliases ("it", "hr", "admin") require extra context.
DEPARTMENT_PATTERNS = {
    "Human Resources": [r"human resources?", r"\bhr (department|dept|team|division|staff|employees)\b", r"\bin hr\b"],
    "Information Technology": [r"information technology", r"\bit (department|dept|team|division|staff|employees)\b", r"\bin it\b"],
    "Finance": [r"\bfinance\b", r"\baccounts? (department|dept|team)\b", r"\baccounting\b"],
    "Sales & Marketing": [r"\bsales\b", r"\bmarketing\b"],
    "Operations": [r"\boperations?\b", r"\bops\b", r"\blogistics\b"],
    "Customer Service": [r"customer (service|support|care)", r"call cent(er|re)"],
    "Administration": [r"\badministration\b", r"\badmin (department|dept|team|staff)\b"],
}

# --- Navigation ---------------------------------------------------------------
NAV_ICONS = {
    "Dashboard": ":material/space_dashboard:",
    "AI HR Assistant": ":material/smart_toy:",
    "Employee Management": ":material/badge:",
    "Attendance Management": ":material/event_available:",
    "Leave Management": ":material/beach_access:",
    "Reports & Analytics": ":material/analytics:",
    "Workflow Automation": ":material/account_tree:",
    "Settings": ":material/settings:",
}

SUGGESTED_QUESTIONS = [
    "How many employees are currently working in the company?",
    "Give me today's attendance summary.",
    "Which employees are absent today?",
    "Which employees arrived late today?",
    "Show me the employees in the IT department.",
    "How many employees are currently on leave?",
    "Give me a monthly attendance summary.",
    "Generate an attendance report.",
]

# --- Chart palette (validated reference palette, light / dark) ---------------
SERIES_LIGHT = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"]
SERIES_DARK = ["#338ced", "#e76624", "#00a888", "#d28e05", "#e24d8b", "#0aac23", "#9887ef", "#eb6263"]

STATUS_COLORS = {
    "good": "#0aac23",
    "warning": "#fbb315",
    "serious": "#f18a59",
    "critical": "#dc3c3d",
}

ATTENDANCE_STATUS_ORDER = ["Present", "Late", "Absent", "On Leave", "Not Checked In"]
LEAVE_STATUS_ORDER = ["Pending", "Approved", "Rejected"]

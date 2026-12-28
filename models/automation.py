"""Workflow automation (n8n) models.

* Incoming requests from n8n to the automation API are validated strictly (unknown fields refused).
* Responses from n8n are validated leniently (unknown fields ignored), so newer n8n versions keep working.
* ``WorkflowRun`` is one execution in the local run log. It never holds employee records - only counts,
  a short summary and a cleaned-up error text.
"""

from __future__ import annotations

import datetime as dt
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

RunStatus = Literal["queued", "running", "success", "failed", "skipped"]
TriggerKind = Literal["manual", "schedule", "webhook", "test"]
REQUEST_ID = r"^[A-Za-z0-9][A-Za-z0-9._:-]{5,99}$"
WORKFLOW_KEY = r"^[a-z][a-z0-9_]{2,40}$"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class _Lenient(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)


# --------------------------------------------------------------------------- n8n -> automation API
class RunStartRequest(_Strict):
    request_id: str = Field(pattern=REQUEST_ID)
    workflow: str = Field(pattern=WORKFLOW_KEY)
    trigger: TriggerKind = "schedule"
    n8n_execution_id: str | None = Field(default=None, max_length=40)
    data_mode: Literal["demo", "live"] | None = None  # from the app's trigger; must match the automation API


class RunFinishRequest(_Strict):
    request_id: str = Field(pattern=REQUEST_ID)
    workflow: str = Field(pattern=WORKFLOW_KEY)
    status: Literal["success", "failed", "skipped"]
    summary: str = Field(default="", max_length=500)
    error: str | None = Field(default=None, max_length=2000)
    n8n_execution_id: str | None = Field(default=None, max_length=40)


class AttendanceReportRequest(_Strict):
    period: Literal["daily", "weekly", "monthly"] = "daily"
    date: dt.date | None = None  # the day the period ends on (default: today)
    days_back: int = Field(default=0, ge=0, le=31)  # e.g. 1 on the 1st of the month = the previous month


class LeaveRequestEvent(_Strict):
    """A leave request was submitted. Only the id is trusted - the details are read from the HR data."""

    event_type: Literal["leave.submitted"] = "leave.submitted"
    leave_id: str = Field(pattern=r"^LV\d{3,}$")
    occurred_at: dt.datetime | None = None
    source: str = Field(default="external", max_length=60)


class OnboardingEvent(_Strict):
    """A new employee starts. The employee must already exist in the HR data (nothing is created)."""

    event_type: Literal["employee.onboarding"] = "employee.onboarding"
    employee_id: str = Field(pattern=r"^EMP\d{3,}$")
    start_date: dt.date | None = None
    source: str = Field(default="external", max_length=60)


class SummaryRequest(_Strict):
    kind: Literal["daily", "weekly", "monthly", "leave"] = "daily"
    explain: bool = False  # add a short explanation by the local AI model (figures come from Python)
    date: dt.date | None = None
    days_back: int = Field(default=0, ge=0, le=31)


class TaskUpdate(_Strict):
    task_id: int = Field(gt=0)
    done: bool = True


# --------------------------------------------------------------------------- app -> n8n
class WebhookTrigger(_Strict):
    """Body the app sends to an n8n webhook. Contains no employee data."""

    request_id: str = Field(pattern=REQUEST_ID)
    workflow: str = Field(pattern=WORKFLOW_KEY)
    trigger: TriggerKind = "manual"
    triggered_by: str = Field(max_length=80)
    data_mode: Literal["demo", "live"]
    environment: Literal["development", "production"]
    params: dict[str, Any] = Field(default_factory=dict)
    sent_at: dt.datetime


# --------------------------------------------------------------------------- n8n responses
class N8nHealth(_Lenient):
    status: str


class N8nTag(_Lenient):
    name: str


class N8nWorkflow(_Lenient):
    id: str
    name: str
    active: bool = False
    created_at: dt.datetime | None = Field(default=None, alias="createdAt")
    updated_at: dt.datetime | None = Field(default=None, alias="updatedAt")
    tags: list[N8nTag] = Field(default_factory=list)

    @field_validator("id", mode="before")
    @classmethod
    def _str_id(cls, v):
        return str(v)


class N8nWorkflowList(_Lenient):
    data: list[N8nWorkflow]
    next_cursor: str | None = Field(default=None, alias="nextCursor")


class N8nExecution(_Lenient):
    id: str
    workflow_id: str | None = Field(default=None, alias="workflowId")
    status: str | None = None  # success, error, crashed, running, waiting, canceled, new
    finished: bool | None = None
    mode: str | None = None  # trigger, webhook, manual, ...
    started_at: dt.datetime | None = Field(default=None, alias="startedAt")
    stopped_at: dt.datetime | None = Field(default=None, alias="stoppedAt")

    @field_validator("id", "workflow_id", mode="before")
    @classmethod
    def _str_id(cls, v):
        return None if v is None else str(v)

    @property
    def run_status(self) -> RunStatus:
        if self.status in ("success",) or (self.status is None and self.finished):
            return "success"
        if self.status in ("error", "crashed", "canceled"):
            return "failed"
        if self.status in ("running", "waiting", "new"):
            return "running"
        return "failed" if self.stopped_at else "running"


class N8nExecutionList(_Lenient):
    data: list[N8nExecution]
    next_cursor: str | None = Field(default=None, alias="nextCursor")


class WebhookAck(_Lenient):
    """n8n answers a webhook with {"message": "Workflow was started"} (or the Respond-to-Webhook body)."""

    message: str | None = None
    ok: bool | None = None


class PingResponse(_Lenient):
    ok: bool
    request_id: str | None = None
    n8n_to_app: bool | None = None  # n8n could call the automation API back


# --------------------------------------------------------------------------- run log
class WorkflowRun(BaseModel):
    request_id: str
    workflow: str
    trigger: str
    status: RunStatus
    data_mode: str
    triggered_by: str | None = None
    n8n_execution_id: str | None = None
    started_at: dt.datetime
    finished_at: dt.datetime | None = None
    summary: str = ""
    error: str | None = None
    source: Literal["app", "n8n"] = "app"  # "n8n": only known from the n8n execution list

    @property
    def duration_seconds(self) -> float | None:
        if self.finished_at is None:
            return None
        return max(0.0, (self.finished_at - self.started_at).total_seconds())


class OnboardingTask(BaseModel):
    id: int
    employee_id: str
    title: str
    owner: str
    due_date: dt.date
    done: bool = False
    done_at: dt.datetime | None = None
    done_by: str | None = None

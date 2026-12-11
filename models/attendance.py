"""Attendance domain model."""

from __future__ import annotations

import datetime as dt
from enum import Enum

from pydantic import Field, model_validator

from models.base import DomainModel


class AttendanceStatus(str, Enum):
    PRESENT = "Present"
    LATE = "Late"
    ABSENT = "Absent"
    ON_LEAVE = "On Leave"


class AttendanceRecord(DomainModel):
    record_id: str = Field(min_length=1)
    employee_id: str = Field(pattern=r"^EMP\d{3,}$")
    date: dt.date
    status: AttendanceStatus
    check_in: dt.time | None = None
    check_out: dt.time | None = None
    work_hours: float | None = Field(default=None, ge=0, le=24)

    @model_validator(mode="after")
    def _check_times(self) -> "AttendanceRecord":
        attended = self.status in (AttendanceStatus.PRESENT, AttendanceStatus.LATE)
        if attended and self.check_in is None:
            raise ValueError(f"{self.record_id}: '{self.status.value}' requires a check-in time")
        if not attended and (self.check_in or self.check_out):
            raise ValueError(f"{self.record_id}: '{self.status.value}' must not have check-in/out times")
        if self.check_in and self.check_out and self.check_out < self.check_in:
            raise ValueError(f"{self.record_id}: check-out is earlier than check-in")
        return self

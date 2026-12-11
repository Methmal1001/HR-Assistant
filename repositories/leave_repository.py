"""Leave repository implementations."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

from models import LeaveRequest, LeaveStatus
from repositories.base import LeaveRepository
from repositories.json_store import load_records


class JsonLeaveRepository(LeaveRepository):
    """Reads leave requests from data/leave_requests.json.

    `update_status` changes the in-memory copy only (demonstration feature).
    The JSON file on disk is never modified.
    """

    def __init__(self, path: Path):
        self._leaves, self.meta = load_records(path, LeaveRequest)

    def get_all(self) -> list[LeaveRequest]:
        return list(self._leaves)

    def update_status(
        self, leave_id: str, status: LeaveStatus, reviewed_on: dt.date, note: str | None = None
    ) -> LeaveRequest:
        for index, leave in enumerate(self._leaves):
            if leave.leave_id == leave_id:
                updated = leave.model_copy(
                    update={"status": status, "reviewed_on": reviewed_on, "reviewer_note": note}
                )
                self._leaves[index] = updated
                return updated
        raise KeyError(leave_id)

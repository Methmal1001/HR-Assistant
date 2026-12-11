"""Attendance repository implementations."""

from __future__ import annotations

from pathlib import Path

from models import AttendanceRecord
from repositories.base import AttendanceRepository
from repositories.json_store import load_records


class JsonAttendanceRepository(AttendanceRepository):
    """Reads attendance records from data/attendance.json (Phase 1 demonstration data)."""

    def __init__(self, path: Path):
        self._records, self.meta = load_records(path, AttendanceRecord)

    def get_all(self) -> list[AttendanceRecord]:
        return list(self._records)

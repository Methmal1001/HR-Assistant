"""Shared helper for reading and validating the local JSON demonstration files."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import TypeVar

from pydantic import BaseModel, ValidationError

from repositories.base import DataLoadError

T = TypeVar("T", bound=BaseModel)


def load_records(path: Path, model: type[T]) -> tuple[list[T], dict]:
    """Load `{"meta": {...}, "records": [...]}` (or a bare list) and validate each record."""
    if not path.exists():
        raise DataLoadError(
            f"Sample data file '{path.name}' was not found in '{path.parent}'. "
            "Run: python scripts/generate_sample_data.py"
        )
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as exc:
        raise DataLoadError(f"Could not read '{path.name}': {exc}") from exc
    except json.JSONDecodeError as exc:
        raise DataLoadError(
            f"'{path.name}' is not valid JSON (line {exc.lineno}, column {exc.colno})."
        ) from exc

    if isinstance(payload, list):
        raw, meta = payload, {}
    elif isinstance(payload, dict) and isinstance(payload.get("records"), list):
        raw, meta = payload["records"], payload.get("meta") or {}
    else:
        raise DataLoadError(f"'{path.name}' must contain a list of records or a 'records' list.")

    records: list[T] = []
    for index, item in enumerate(raw, start=1):
        try:
            records.append(model.model_validate(item))
        except ValidationError as exc:
            first = exc.errors()[0]
            field = ".".join(str(p) for p in first.get("loc", ())) or "record"
            raise DataLoadError(
                f"Invalid record #{index} in '{path.name}' (field '{field}'): {first.get('msg')}"
            ) from exc
    return records, meta


def meta_reference_date(meta: dict) -> dt.date | None:
    try:
        return dt.date.fromisoformat(meta["reference_date"])
    except (KeyError, TypeError, ValueError):
        return None

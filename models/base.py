"""Shared base model.

Accepts both snake_case (local JSON) and camelCase (typical ASP.NET Core JSON)
field names, so the same models can validate Phase 2 API payloads.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict
from pydantic.alias_generators import to_camel


class DomainModel(BaseModel):
    model_config = ConfigDict(
        alias_generator=to_camel,
        validate_by_name=True,
        validate_by_alias=True,
        str_strip_whitespace=True,
        use_enum_values=False,
    )

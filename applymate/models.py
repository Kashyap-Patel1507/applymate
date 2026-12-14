"""Data passed from adapters to the pipeline."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class RawJob:
    source: str                      # adapter name
    company: str
    board_key: str                   # "<ats>:<company_key>:<board id>"
    external_id: str
    title: str
    url: str                         # direct apply / posting URL on the employer's system
    locations: list[str] = field(default_factory=list)
    country: str | None = None       # ISO2 or name when the ATS gives it
    description_html: str | None = None
    description_text: str | None = None
    posted_at: str | None = None
    updated_at: str | None = None
    deadline: str | None = None
    employment_type: str | None = None   # raw ATS hint ("FullTime", "Intern", "Part time"...)
    workplace: str | None = None         # raw ATS hint ("remote", "hybrid", "onsite")
    pay: dict | None = None              # {min, max, period, currency, text}
    req_id: str | None = None
    department: str | None = None
    experience_level: str | None = None  # raw ATS hint
    is_employer_ats: bool = True
    needs_detail: bool = False           # description must be fetched separately
    detail_ref: Any = None
    extra: dict = field(default_factory=dict)

    @property
    def has_description(self) -> bool:
        return bool((self.description_html or self.description_text or "").strip())

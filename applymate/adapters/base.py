"""Adapter interface shared by every source module."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Iterator

from ..http import HttpClient
from ..logging_setup import get_logger
from ..models import RawJob


@dataclass
class FetchContext:
    http: HttpClient
    settings: object
    keywords: list[str] = field(default_factory=list)     # union of profiles' target titles
    countries: list[str] = field(default_factory=list)    # empty: every country
    # (board_key, external_id) -> True when we already have this job's description stored
    have_detail: Callable[[str, str], bool] = lambda b, e: False
    dry_run: bool = False
    max_jobs: int | None = None                           # debugging cap per board


    @property
    def worldwide(self) -> bool:
        return self.countries != ["Canada"]


class AdapterError(Exception):
    pass


class Adapter:
    name: str = "base"
    employer_ats: bool = True        # False for aggregators (discovery only)
    newest_abroad: bool = False      # reads all Canadian jobs, but only the newest ones elsewhere
    required: tuple[str, ...] = ()   # board config keys that must be present

    def __init__(self) -> None:
        self.log = get_logger(f"adapter.{self.name}")

    def board_id(self, board: dict) -> str:
        return str(board.get("token") or board.get("site") or board.get("tenant")
                   or board.get("host") or board.get("list_url") or "default")

    def board_key(self, company: dict, board: dict) -> str:
        ident = self.board_id(board)
        return f"{self.name}:{company['key']}:{ident}"

    def check_config(self, board: dict) -> None:
        missing = [k for k in self.required if not board.get(k)]
        if missing:
            raise AdapterError(f"{self.name}: board config missing {missing}")

    def fetch(self, ctx: FetchContext, company: dict, board: dict) -> Iterator[RawJob]:
        raise NotImplementedError

    def fetch_detail(self, ctx: FetchContext, job: RawJob) -> RawJob:
        return job

    def verify(self, ctx: FetchContext, company: dict, board: dict) -> tuple[bool, str]:
        """One live request proving the identifiers work. Returns (ok, note)."""
        n = 0
        for _ in self.fetch(ctx, company, board):
            n += 1
            if n >= 1:
                break
        return True, f"endpoint answered ({n} sample job{'s' if n != 1 else ''})"


def text_matches_any(text: str, keywords: list[str]) -> bool:
    low = (text or "").lower()
    return any(k.lower() in low for k in keywords)

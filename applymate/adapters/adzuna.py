"""Adzuna job-search API (official, keyed). OFF by default: config.yaml -> aggregators -> adzuna.

Credentials come only from the environment, never config files or logs:
  ADZUNA_APP_ID, ADZUNA_APP_KEY      (from developer.adzuna.com)

Adzuna aggregates many Canadian boards. It returns a short description snippet and a redirect
link, so jobs are stored with is_employer_ats = False. Each search page counts as one API call,
so a run is capped by `max_calls` (default 20) to stay well inside the plan's daily limit.
"""
from __future__ import annotations

import os
import re

from ..models import RawJob
from .base import AdapterError
from .aggregators import _Aggregator

API = "https://api.adzuna.com/v1/api/jobs/ca/search/{page}"
CONTRACT_TIME = {"full_time": "full-time", "part_time": "part-time"}


def credentials() -> tuple[str, str]:
    app_id, app_key = os.environ.get("ADZUNA_APP_ID", "").strip(), os.environ.get("ADZUNA_APP_KEY", "").strip()
    if not app_id or not app_key:
        raise AdapterError("adzuna: set ADZUNA_APP_ID and ADZUNA_APP_KEY in the environment")
    return app_id, app_key


def to_raw(r: dict, board_key: str) -> RawJob:
    loc = r.get("location") or {}
    area = loc.get("area") or []          # ["Canada", "Ontario", "Toronto"]
    city = area[-1] if len(area) >= 3 else ""
    prov = area[1] if len(area) >= 2 else ""
    where = ", ".join(x for x in (city, prov) if x) or loc.get("display_name") or "Canada"
    pay = None
    if r.get("salary_min") or r.get("salary_max"):
        lo, hi = r.get("salary_min"), r.get("salary_max")
        pay = {"min": lo, "max": hi, "currency": "CAD",
               "period": "hour" if (hi or lo or 0) < 200 else "year",
               "text": "estimated" if str(r.get("salary_is_predicted")) == "1" else None}
    etype = CONTRACT_TIME.get(r.get("contract_time") or "")
    if (r.get("contract_type") or "") == "contract":
        etype = "contract"
    title = re.sub(r"<[^>]+>", "", r.get("title") or "").strip()
    return RawJob(source="adzuna", company=((r.get("company") or {}).get("display_name") or "Unknown employer").strip(),
                  board_key=board_key, external_id=str(r.get("id")), title=title,
                  url=r.get("redirect_url") or "", locations=[where], country="Canada",
                  description_text=re.sub(r"<[^>]+>", "", r.get("description") or ""),
                  posted_at=(r.get("created") or "")[:10] or None, employment_type=etype, pay=pay,
                  department=(r.get("category") or {}).get("label"), is_employer_ats=False,
                  extra={"aggregator": "adzuna"})


class AdzunaAdapter(_Aggregator):
    name = "adzuna"

    def fetch(self, ctx, company, board):
        self.guard(ctx)
        app_id, app_key = credentials()
        cfg = lambda k, d: ctx.settings.get("aggregators", "adzuna", k, default=d)
        max_calls, per_page = int(cfg("max_calls", 20)), min(50, int(cfg("results_per_page", 50)))
        max_days, pages = int(cfg("max_days_old", 7)), int(cfg("pages_per_keyword", 2))
        board_key = self.board_key(company, board)
        calls, seen = 0, set()
        for kw in (ctx.keywords or [""]):
            for page in range(1, pages + 1):
                if calls >= max_calls:
                    self.log.info("adzuna call budget reached", extra={"data": {"calls": calls}})
                    return
                params = {"app_id": app_id, "app_key": app_key, "results_per_page": per_page,
                          "max_days_old": max_days, "sort_by": "date", "content-type": "application/json"}
                if kw:
                    params["what"] = kw
                data = ctx.http.get_json(API.format(page=page), params=params, check_robots=False)
                calls += 1
                results = data.get("results") or []
                for r in results:
                    if str(r.get("id")) in seen:
                        continue
                    seen.add(str(r.get("id")))
                    yield to_raw(r, board_key)
                if len(results) < per_page:
                    break

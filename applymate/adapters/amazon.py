"""amazon.jobs: Amazon's own careers site search (www.amazon.jobs/en/search.json).

Board config: {ats: amazon, country: CAN}
Returns full descriptions and qualifications, so no per-job page requests are needed.
The apply link is the job's own page on amazon.jobs.
"""
from __future__ import annotations

from datetime import datetime

from ..models import RawJob
from .base import Adapter

API = "https://www.amazon.jobs/en/search.json"
SITE = "https://www.amazon.jobs"


def _date(s: str | None) -> str | None:
    if not s:
        return None
    try:
        return datetime.strptime(" ".join(s.split()), "%B %d, %Y").date().isoformat()
    except ValueError:
        return None


class AmazonAdapter(Adapter):
    name = "amazon"
    newest_abroad = True

    def board_id(self, board):
        return board.get("country", "CAN")

    def fetch(self, ctx, company, board):
        for country in [board.get("country", "CAN")] + ([None] if ctx.worldwide else []):
            yield from self._list(ctx, company, board, country, ctx.max_jobs or (3000 if country else 2000))

    def _list(self, ctx, company, board, country, cap):
        offset, per = 0, 100
        while offset < cap:
            data = ctx.http.get_json(API, params={**({"normalized_country_code[]": country} if country else {}), "result_limit": per,
                                                  "offset": offset, "sort": "recent"})
            jobs = data.get("jobs") or []
            for j in jobs:
                quals = "".join(f"<h3>{h}</h3>{j.get(k)}" for h, k in
                                (("Basic qualifications", "basic_qualifications"),
                                 ("Preferred qualifications", "preferred_qualifications")) if j.get(k))
                loc = ", ".join(x for x in (j.get("city"), j.get("state")) if x) or j.get("normalized_location") or ""
                yield RawJob(
                    source=self.name, company=company["name"], board_key=self.board_key(company, board),
                    external_id=str(j.get("id_icims") or j.get("id")), title=(j.get("title") or "").strip(),
                    url=SITE + (j.get("job_path") or ""), locations=[loc] if loc else [],
                    country="Canada" if j.get("country_code") == "CAN" else j.get("country_code"),
                    description_html=(j.get("description") or "") + quals, posted_at=_date(j.get("posted_date")),
                    employment_type="intern" if j.get("is_intern") else j.get("job_schedule_type"),
                    req_id=str(j.get("id_icims") or "") or None, department=j.get("job_category"))
            offset += per
            if len(jobs) < per or offset >= int(data.get("hits") or 0):
                break

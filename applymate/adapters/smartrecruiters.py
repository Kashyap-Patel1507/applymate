"""SmartRecruiters public postings API.

https://api.smartrecruiters.com/v1/companies/{id}/postings?country=ca
NOTE: as of this writing api.smartrecruiters.com/robots.txt only allows LinkedInBot, so with
robots checking on (the default) this adapter is skipped and the reason is logged.
"""
from __future__ import annotations

from ..models import RawJob
from .base import Adapter


class SmartRecruitersAdapter(Adapter):
    name = "smartrecruiters"
    required = ("token",)
    API = "https://api.smartrecruiters.com/v1/companies/{token}/postings"

    def fetch(self, ctx, company, board):
        self.check_config(board)
        offset, limit = 0, 100
        while True:
            data = ctx.http.get_json(self.API.format(token=board["token"]),
                                     params={"country": "ca", "limit": limit, "offset": offset})
            content = data.get("content", [])
            for j in content:
                yield self.parse(j, company, board)
            offset += limit
            if not content or offset >= int(data.get("totalFound", 0)):
                break

    def parse(self, j, company, board) -> RawJob:
        loc = j.get("location") or {}
        city = ", ".join(x for x in [loc.get("city"), loc.get("region"), loc.get("country")] if x)
        return RawJob(
            source=self.name, company=company["name"], board_key=self.board_key(company, board),
            external_id=str(j["id"]), title=j.get("name", "").strip(),
            url=f"https://jobs.smartrecruiters.com/{board['token']}/{j['id']}",
            locations=[city] if city else [], country=(loc.get("country") or "").upper() or None,
            posted_at=j.get("releasedDate"),
            employment_type=(j.get("typeOfEmployment") or {}).get("label"),
            experience_level=(j.get("experienceLevel") or {}).get("label"),
            workplace="remote" if loc.get("remote") else None, req_id=j.get("refNumber"),
            needs_detail=True, detail_ref=j.get("ref"),
        )

    def fetch_detail(self, ctx, job):
        ref = job.detail_ref or f"{self.API.format(token=job.board_key.split(':')[-1])}/{job.external_id}"
        d = ctx.http.get_json(ref)
        secs = ((d.get("jobAd") or {}).get("sections") or {})
        parts = []
        for key in ("jobDescription", "qualifications", "additionalInformation"):
            s = secs.get(key) or {}
            if s.get("text"):
                parts.append(f"<h3>{s.get('title', '')}</h3>{s['text']}")
        job.description_html = "\n".join(parts)
        job.url = d.get("applyUrl") or d.get("postingUrl") or job.url
        return job

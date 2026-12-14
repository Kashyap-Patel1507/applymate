"""Ashby posting API: https://api.ashbyhq.com/posting-api/job-board/{org}?includeCompensation=true"""
from __future__ import annotations

from ..models import RawJob
from .base import Adapter


class AshbyAdapter(Adapter):
    name = "ashby"
    required = ("token",)
    API = "https://api.ashbyhq.com/posting-api/job-board/{token}"

    def fetch(self, ctx, company, board):
        self.check_config(board)
        data = ctx.http.get_json(self.API.format(token=board["token"]),
                                 params={"includeCompensation": "true"}, conditional=True)
        for j in data.get("jobs", []):
            if j.get("isListed") is False:
                continue
            yield self.parse(j, company, board)

    def parse(self, j: dict, company: dict, board: dict) -> RawJob:
        locs = [j.get("location")] if j.get("location") else []
        for s in j.get("secondaryLocations") or []:
            loc = s.get("location") if isinstance(s, dict) else s
            if loc and loc not in locs:
                locs.append(loc)
        addr = ((j.get("address") or {}).get("postalAddress") or {})
        pay = None
        comp = j.get("compensation") or {}
        for c in comp.get("summaryComponents") or []:
            if c.get("compensationType") in ("Salary", "Hourly") and (c.get("minValue") or c.get("maxValue")):
                interval = (c.get("interval") or "").upper()
                period = "hour" if "HOUR" in interval else "year" if "YEAR" in interval else \
                    "month" if "MONTH" in interval else None
                pay = {"min": c.get("minValue"), "max": c.get("maxValue"), "period": period,
                       "currency": c.get("currencyCode"), "text": comp.get("compensationTierSummary")}
                break
        return RawJob(
            source=self.name, company=company["name"], board_key=self.board_key(company, board),
            external_id=str(j.get("id") or j.get("jobUrl")), title=(j.get("title") or "").strip(),
            url=j.get("jobUrl") or j.get("applyUrl") or "", locations=locs,
            country=addr.get("addressCountry"), description_html=j.get("descriptionHtml"),
            description_text=j.get("descriptionPlain"), posted_at=j.get("publishedAt"),
            employment_type=j.get("employmentType"),
            workplace=j.get("workplaceType") or ("remote" if j.get("isRemote") else None),
            pay=pay, department=j.get("department") or j.get("team"),
        )

"""Greenhouse job board API: https://boards-api.greenhouse.io/v1/boards/{token}/jobs?content=true"""
from __future__ import annotations

import html

from ..models import RawJob
from .base import Adapter


class GreenhouseAdapter(Adapter):
    name = "greenhouse"
    required = ("token",)
    API = "https://boards-api.greenhouse.io/v1/boards/{token}/jobs"

    def fetch(self, ctx, company, board):
        self.check_config(board)
        url = self.API.format(token=board["token"])
        data = ctx.http.get_json(url, params={"content": "true"}, conditional=True)
        for j in data.get("jobs", []):
            yield self.parse(j, company, board)

    def parse(self, j: dict, company: dict, board: dict) -> RawJob:
        locs = []
        if (j.get("location") or {}).get("name"):
            locs.append(j["location"]["name"])
        for o in j.get("offices") or []:
            if o.get("location") and o["location"] not in locs:
                locs.append(o["location"])
        meta = {m.get("name", ""): m.get("value") for m in j.get("metadata") or []}
        emp = None
        for k, v in meta.items():
            if isinstance(v, str) and any(w in k.lower() for w in ("employment", "job type", "time type")):
                emp = v
        return RawJob(
            source=self.name, company=company["name"], board_key=self.board_key(company, board),
            external_id=str(j["id"]), title=(j.get("title") or "").strip(),
            url=j.get("absolute_url") or "", locations=locs,
            description_html=html.unescape(j.get("content") or ""),
            posted_at=j.get("first_published") or j.get("updated_at"),
            updated_at=j.get("updated_at"), deadline=j.get("application_deadline"),
            employment_type=emp, req_id=j.get("requisition_id"),
            department=", ".join(d.get("name", "") for d in j.get("departments") or []) or None,
            extra={"company_name": j.get("company_name")},
        )

    def verify(self, ctx, company, board):
        data = ctx.http.get_json(self.API.format(token=board["token"]))
        jobs = data.get("jobs", [])
        names = {j.get("company_name") for j in jobs if j.get("company_name")}
        return True, f"{len(jobs)} jobs; company_name={sorted(names)[:2]}"

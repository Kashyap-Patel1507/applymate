"""BambooHR careers: https://{sub}.bamboohr.com/careers/list and /careers/{id}/detail"""
from __future__ import annotations

from ..models import RawJob
from .base import Adapter


class BambooHRAdapter(Adapter):
    name = "bamboohr"
    required = ("token",)

    def fetch(self, ctx, company, board):
        self.check_config(board)
        data = ctx.http.get_json(f"https://{board['token']}.bamboohr.com/careers/list")
        for j in data.get("result") or []:
            loc = j.get("atsLocation") or j.get("location") or {}
            s = ", ".join(x for x in [loc.get("city"), loc.get("state") or loc.get("province"),
                                       loc.get("country")] if x)
            yield RawJob(
                source=self.name, company=company["name"], board_key=self.board_key(company, board),
                external_id=str(j["id"]), title=(j.get("jobOpeningName") or "").strip(),
                url=f"https://{board['token']}.bamboohr.com/careers/{j['id']}",
                locations=[s] if s else [], country=loc.get("country"),
                employment_type=j.get("employmentStatusLabel"),
                workplace="remote" if j.get("isRemote") else j.get("locationType"),
                department=j.get("departmentLabel"), needs_detail=True)

    def fetch_detail(self, ctx, job):
        token = job.url.split("//")[1].split(".")[0]
        d = ctx.http.get_json(f"https://{token}.bamboohr.com/careers/{job.external_id}/detail")
        jo = ((d.get("result") or {}).get("jobOpening") or {})
        job.description_html = jo.get("description") or ""
        job.posted_at = jo.get("datePosted") or job.posted_at
        if jo.get("compensation"):
            job.extra["pay_text"] = jo["compensation"]
        return job

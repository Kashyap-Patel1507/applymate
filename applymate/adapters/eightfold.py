"""Eightfold AI career sites: /api/apply/v2/jobs

Board config: {ats: eightfold, host: careers.example.com, domain: example.com}
"""
from __future__ import annotations

from ..models import RawJob
from .base import Adapter


class EightfoldAdapter(Adapter):
    name = "eightfold"
    newest_abroad = True
    required = ("host", "domain")

    def fetch(self, ctx, company, board):
        self.check_config(board)
        for place in [board.get("location", "Canada")] + ([""] if ctx.worldwide else []):
            yield from self._list(ctx, company, board, place, 3000 if place else 300)

    def _list(self, ctx, company, board, place, most):
        start, num = 0, 10
        url = f"https://{board['host']}/api/apply/v2/jobs"
        while True:
            data = ctx.http.get_json(url, params={"domain": board["domain"], "start": start,
                                                  "num": num, "location": place,
                                                  "sort_by": "relevance"})
            positions = data.get("positions") or []
            for p in positions:
                yield self.parse(p, company, board)
            start += num
            if not positions or start >= int(data.get("count") or 0) or start >= most:
                break

    def parse(self, p, company, board):
        locs = p.get("locations") or ([p["location"]] if p.get("location") else [])
        return RawJob(
            source=self.name, company=company["name"], board_key=self.board_key(company, board),
            external_id=str(p["id"]), title=(p.get("name") or "").strip(),
            url=p.get("canonicalPositionUrl") or f"https://{board['host']}/careers/job/{p['id']}",
            locations=locs, posted_at=p.get("t_create"), updated_at=p.get("t_update"),
            department=p.get("department"), employment_type=p.get("type"),
            workplace=p.get("work_location_option"), req_id=p.get("display_job_id") or p.get("ats_job_id"),
            description_html=p.get("job_description"),
            needs_detail=not p.get("job_description"), detail_ref=board,
        )

    def fetch_detail(self, ctx, job):
        b = job.detail_ref
        d = ctx.http.get_json(f"https://{b['host']}/api/apply/v2/jobs/{job.external_id}",
                              params={"domain": b["domain"]})
        job.description_html = d.get("job_description") or job.description_html
        return job

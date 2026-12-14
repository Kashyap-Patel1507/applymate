"""iCIMS career portals (best effort, public HTML only).

Board config: {ats: icims, host: careers-acme.icims.com}
List:   https://{host}/jobs/search?ss=1&searchKeyword=&searchLocation=&pr={page}&in_iframe=1
Detail: https://{host}/jobs/{id}/job?in_iframe=1  (schema.org JobPosting JSON-LD)
"""
from __future__ import annotations

import re

from ..models import RawJob
from .base import Adapter
from .html_jsonld import posting_from_jsonld
from .jsonld import harvest_links


class IcimsAdapter(Adapter):
    name = "icims"
    required = ("host",)

    def fetch(self, ctx, company, board):
        self.check_config(board)
        host = board["host"]
        seen = set()
        for page in range(0, int(board.get("max_pages", 20))):
            url = f"https://{host}/jobs/search?ss=1&in_iframe=1&pr={page}"
            if board.get("search_location"):
                url += f"&searchLocation={board['search_location']}"
            html = ctx.http.get(url).text
            links = harvest_links(html, url, r"/jobs/\d+/[^/]+/job")
            fresh = [u for u in links if u not in seen]
            if not fresh:
                break
            for u in fresh:
                seen.add(u)
                m = re.search(r"/jobs/(\d+)/", u)
                yield RawJob(source=self.name, company=company["name"],
                             board_key=self.board_key(company, board), external_id=m.group(1),
                             title="", url=u.split("?")[0], needs_detail=True,
                             detail_ref=u.split("?")[0] + "?in_iframe=1")

    def fetch_detail(self, ctx, job):
        html = ctx.http.get(job.detail_ref).text
        full = posting_from_jsonld(self, ctx, {"name": job.company, "key": job.board_key.split(":")[1]},
                                   {}, job.url, html, ext_id=job.external_id)
        if full:
            full.board_key, full.url, full.needs_detail = job.board_key, job.url, False
            return full
        return job

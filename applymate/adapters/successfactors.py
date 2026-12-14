"""SAP SuccessFactors Recruiting Marketing (jobs2web) career sites (best effort, public HTML).

Board config: {ats: successfactors, host: jobs.example.com, location: Canada}
List:   https://{host}/search/?q=&locationsearch=Canada&startrow={n}
Detail: https://{host}/job/<slug>/<id>/   (JSON-LD or itemprop markup)
"""
from __future__ import annotations

import re
from urllib.parse import quote_plus

from ..models import RawJob
from .base import Adapter
from .html_jsonld import posting_from_jsonld
from .jsonld import harvest_links, text_of


class SuccessFactorsAdapter(Adapter):
    name = "successfactors"
    required = ("host",)

    def fetch(self, ctx, company, board):
        self.check_config(board)
        host = board["host"]
        loc = quote_plus(board.get("location", "Canada"))
        queries = [""] if not board.get("keyword_search") else (ctx.keywords or [""])
        seen = set()
        for q in queries:
            for start in range(0, int(board.get("max_rows", 1000)), 25):
                url = f"https://{host}/search/?q={quote_plus(q)}&locationsearch={loc}&startrow={start}"
                html = ctx.http.get(url).text
                links = [u for u in harvest_links(html, url, r"/job/[^\"']+/\d+/?$") if u not in seen]
                if not links:
                    break
                for u in links:
                    seen.add(u)
                    m = re.search(r"/(\d+)/?$", u)
                    yield RawJob(source=self.name, company=company["name"],
                                 board_key=self.board_key(company, board), external_id=m.group(1),
                                 title="", url=u, needs_detail=True, detail_ref=u)

    def fetch_detail(self, ctx, job):
        html = ctx.http.get(job.detail_ref).text
        full = posting_from_jsonld(self, ctx, {"name": job.company, "key": job.board_key.split(":")[1]},
                                   {}, job.url, html, ext_id=job.external_id)
        if full and not full.locations:
            m = re.search(r'itemprop="jobLocation"[^>]*>(.*?)</', html, re.S)
            if m:
                full.locations = [text_of(m.group(1))]
        if full and (not full.description_html or len(full.description_html) < 50):
            m = re.search(r'itemprop="description"[^>]*>(.*?)</span>\s*</div>', html, re.S)
            if m:
                full.description_html = m.group(1)
        if full:
            full.board_key, full.url, full.needs_detail = job.board_key, job.url, False
            return full
        return job

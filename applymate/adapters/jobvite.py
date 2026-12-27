"""Jobvite hosted career pages (best effort, public HTML): https://jobs.jobvite.com/{company}/jobs"""
from __future__ import annotations

import re

from ..models import RawJob
from .base import Adapter
from .html_jsonld import posting_from_jsonld
from .jsonld import text_of


class JobviteAdapter(Adapter):
    name = "jobvite"
    required = ("token",)

    def fetch(self, ctx, company, board):
        self.check_config(board)
        base = f"https://jobs.jobvite.com/{board['token']}"
        html = ctx.http.get(base + "/jobs").text
        rows = re.findall(r'<a[^>]+href="(/' + re.escape(board["token"]) +
                          r'/job/([A-Za-z0-9]+))"[^>]*>(.*?)</a>(.*?)</tr>', html, re.S)
        if not rows:
            rows = [(m.group(1), m.group(2), m.group(3), "") for m in re.finditer(
                r'href="(/' + re.escape(board["token"]) + r'/job/([A-Za-z0-9]+))"[^>]*>(.*?)</a>', html, re.S)]
        seen = set()
        for href, jid, title, rest in rows:
            if jid in seen:
                continue
            seen.add(jid)
            loc = text_of(rest)
            yield RawJob(source=self.name, company=company["name"],
                         board_key=self.board_key(company, board), external_id=jid,
                         title=text_of(title), url="https://jobs.jobvite.com" + href,
                         locations=[loc] if loc else [], needs_detail=True)

    def fetch_detail(self, ctx, job):
        html = ctx.http.get(job.url).text
        full = posting_from_jsonld(self, ctx, {"name": job.company, "key": job.board_key.split(":")[1]},
                                   {}, job.url, html, ext_id=job.external_id)
        if full and full.description_html:
            job.description_html = full.description_html
            job.locations = full.locations or job.locations
            job.country = full.country
            job.posted_at = full.posted_at
            job.deadline = full.deadline
        else:
            m = re.search(r'class="jv-job-detail-description"[^>]*>(.*?)</div>\s*<div class="jv-job-detail-', html, re.S)
            if m:
                job.description_html = m.group(1)
        return job

"""Government of Canada (GC Jobs / jobs.gc.ca, incl. FSWEP student inventory) — best effort.

GC Jobs is a server-rendered site. Board config:
  ats: gc_jobs
  results_url: <a GC Jobs search-results URL copied from your browser>
  link_pattern: 'page1800\\?poster=\\d+'     (default)
Posting pages are parsed for title, department, location, closing date and body text.
If robots.txt is unreachable or disallows, the board is skipped and the reason is logged.
"""
from __future__ import annotations

import re

from ..models import RawJob
from .base import Adapter
from .jsonld import harvest_links, text_of

DEFAULT_RESULTS = ("https://emploisfp-psjobs.cfp-psc.gc.ca/psrs-srfp/applicant/page2440"
                   "?fromMenu=true&toggleLanguage=en")


class GcJobsAdapter(Adapter):
    name = "gc_jobs"

    def board_id(self, board):
        return board.get("kind", "federal")

    def fetch(self, ctx, company, board):
        url = board.get("results_url") or DEFAULT_RESULTS
        html = ctx.http.get(url).text
        pattern = board.get("link_pattern") or r"page1800\?poster=\d+"
        for u in harvest_links(html, url, pattern):
            m = re.search(r"poster=(\d+)", u)
            yield RawJob(source=self.name, company=company["name"],
                         board_key=self.board_key(company, board),
                         external_id=m.group(1) if m else u, title="", url=u,
                         country="Canada", needs_detail=True)

    def fetch_detail(self, ctx, job):
        html = ctx.http.get(job.url).text
        h1 = re.search(r"<h1[^>]*>(.*?)</h1>", html, re.S)
        job.title = text_of(h1.group(1)) if h1 else job.title
        dept = re.search(r'<p[^>]*>\s*([^<]*(?:Canada|Department|Agency|Commission|Office)[^<]*)</p>', html)
        if dept:
            job.extra["department"] = text_of(dept.group(1))
            job.company = f"Government of Canada - {job.extra['department']}"[:120]
        close = re.search(r"Closing date:\s*([^<]+)", html, re.I)
        if close:
            job.deadline = text_of(close.group(1))
        loc = re.search(r"(?:Location|Lieu)[^:]*:\s*</?[^>]*>?\s*([^<]+)", html)
        if loc:
            job.locations = [text_of(loc.group(1))]
        main = re.search(r"<main[^>]*>(.*)</main>", html, re.S)
        job.description_html = main.group(1) if main else html
        return job

"""Aggregators — DISCOVERY ONLY, all OFF by default (config.yaml -> aggregators).

Before using any aggregator ApplyMate checks robots.txt (HttpClient) and a terms-of-use gate
below. Jobs found here are stored with is_employer_ats = False; when the posting links to an
employer ATS that URL becomes the apply link, and companies not in companies.yaml are sent to
auto-discovery (discovered_companies table, `applymate discover`).
"""
from __future__ import annotations

import re
from urllib.parse import quote_plus

from ..models import RawJob
from .base import Adapter, AdapterError
from .jsonld import harvest_links, text_of

# Terms-of-use review (kept in code so it's visible and auditable). If the terms of a site
# forbid automated access, the adapter refuses to run even when enabled in config.yaml.
TERMS = {
    "jobbank": (True, "Job Bank (Government of Canada) robots.txt allows crawling with "
                      "Crawl-delay: 5; content is published under the Open Government Licence."),
    "adzuna": (True, "Adzuna offers an official keyed search API for developers; used within the plan's "
                     "call limits. Keys come from ADZUNA_APP_ID / ADZUNA_APP_KEY only."),
    "internlist": (True, "intern-list.com robots.txt allows all crawlers (only Bytespider is blocked); "
                         "only its sitemap and job pages are read. Its category tables are Airtable "
                         "embeds, which airtable.com/robots.txt disallows, so those are never fetched."),
    "indeed": (False, "Indeed's terms of service prohibit scraping/automated access to its "
                      "site; skipped. Use employer ATS sources instead."),
    "linkedin": (False, "LinkedIn's robots.txt disallows generic crawlers and its User Agreement "
                        "prohibits scraping; skipped."),
}

ATS_HOST_RX = re.compile(r"https?://[^\"'\s<>]*(myworkdayjobs\.com|greenhouse\.io|lever\.co|"
                         r"ashbyhq\.com|icims\.com|smartrecruiters\.com|oraclecloud\.com|taleo\.net|"
                         r"ultipro\.com|dayforcehcm\.com|bamboohr\.com|workable\.com|jobvite\.com|"
                         r"adp\.com|successfactors\.(?:com|eu))[^\"'\s<>]*", re.I)


class _Aggregator(Adapter):
    employer_ats = False

    def guard(self, ctx):
        ok, why = TERMS[self.name]
        if not ok:
            raise AdapterError(f"{self.name} skipped: {why}")
        if not ctx.settings.get("aggregators", self.name, "enabled", default=False):
            raise AdapterError(f"{self.name} disabled in config.yaml (aggregators are off by default)")

    def board_id(self, board):
        return "search"


class JobBankAdapter(_Aggregator):
    name = "jobbank"
    SEARCH = "https://www.jobbank.gc.ca/jobsearch/jobsearch?searchstring={q}&locationstring={loc}&sort=D&fage=2"

    def fetch(self, ctx, company, board):
        self.guard(ctx)
        ctx.http.min_interval = max(ctx.http.min_interval, 5.0)  # honour Crawl-delay: 5
        for kw in ctx.keywords or [""]:
            url = self.SEARCH.format(q=quote_plus(kw), loc=quote_plus(board.get("location", "")))
            html = ctx.http.get(url).text
            for u in harvest_links(html, url, r"/jobsearch/jobposting/\d+")[:50]:
                jid = re.search(r"jobposting/(\d+)", u).group(1)
                yield RawJob(source=self.name, company="", board_key=self.board_key(company, board),
                             external_id=jid, title="",
                             url=f"https://www.jobbank.gc.ca/jobsearch/jobposting/{jid}",
                             country="Canada", is_employer_ats=False, needs_detail=True)

    def fetch_detail(self, ctx, job):
        html = ctx.http.get(job.url).text
        h1 = re.search(r"<h1[^>]*>(.*?)</h1>", html, re.S)
        job.title = text_of(h1.group(1)) if h1 else job.title
        emp = re.search(r'itemprop="hiringOrganization"[^>]*>(.*?)</', html, re.S) or \
            re.search(r'class="business"[^>]*>(.*?)</', html, re.S)
        job.company = text_of(emp.group(1)) if emp else "Unknown employer"
        loc = re.search(r'itemprop="addressLocality"[^>]*>(.*?)</', html, re.S)
        reg = re.search(r'itemprop="addressRegion"[^>]*>(.*?)</', html, re.S)
        if loc:
            job.locations = [", ".join(x for x in [text_of(loc.group(1)),
                                                   text_of(reg.group(1)) if reg else ""] if x)]
        body = re.search(r'<div[^>]+class="[^"]*job-posting-details[^"]*"[^>]*>(.*?)<div[^>]+id="howtoapply', html, re.S)
        job.description_html = body.group(1) if body else html
        ats = ATS_HOST_RX.search(html)
        if ats:  # follow to the employer's own system
            job.url = ats.group(0)
            job.is_employer_ats = True
        job.extra["aggregator_url"] = f"https://www.jobbank.gc.ca/jobsearch/jobposting/{job.external_id}"
        return job


class IndeedAdapter(_Aggregator):
    name = "indeed"

    def fetch(self, ctx, company, board):
        self.guard(ctx)
        return iter(())


class LinkedInAdapter(_Aggregator):
    name = "linkedin"
    API = ("https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search"
           "?keywords={q}&location=Canada&f_TPR=r86400&start={start}")

    def fetch(self, ctx, company, board):
        self.guard(ctx)
        for kw in ctx.keywords:
            url = self.API.format(q=quote_plus(kw), start=0)
            html = ctx.http.get(url).text  # robots.txt check happens inside HttpClient
            for m in re.finditer(r'href="(https://[a-z.]*linkedin\.com/jobs/view/[^"?]+)', html):
                u = m.group(1)
                yield RawJob(source=self.name, company="", board_key=self.board_key(company, board),
                             external_id=u.rsplit("-", 1)[-1], title="", url=u,
                             is_employer_ats=False, needs_detail=False)

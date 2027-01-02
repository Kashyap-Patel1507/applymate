"""Aggregators — DISCOVERY ONLY, all OFF by default (config.yaml -> aggregators).

Before using any aggregator ApplyMate checks robots.txt (HttpClient) and a terms-of-use gate
below. Jobs found here are stored with is_employer_ats = False; when the posting links to an
employer ATS that URL becomes the apply link, and companies not in companies.yaml are sent to
auto-discovery (discovered_companies table, `applymate discover`).
"""
from __future__ import annotations

import re
from datetime import datetime
from html import unescape
from urllib.parse import quote_plus

from ..models import RawJob
from ..http import Blocked, FetchError
from ..util import norm
from .base import Adapter, AdapterError
from .jsonld import text_of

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


LEVELS = {"intern", "internship", "coop", "co", "op", "student", "stagiaire", "summer", "junior", "senior", "entry", "level", "new", "grad", "graduate"}


class JobBankAdapter(_Aggregator):
    """Canada's Job Bank: the newest postings for each kind of work that someone here looks for."""
    name = "jobbank"
    SEARCH = "https://www.jobbank.gc.ca/jobsearch/jobsearch?searchstring={q}&sort=D"
    PAGE = "https://www.jobbank.gc.ca/jobsearch/jobposting/"

    def searches(self, ctx) -> list[str]:
        """What to type into its search: people's titles without the level, and the main words of their fields."""
        from ..config import load_fields
        from ..profiles import list_profiles
        known, words = load_fields(ctx.settings), list(ctx.keywords)
        for p in list_profiles(ctx.settings):
            for f in p.data.get("fields") or []:
                words += ((known.get(f) or {}).get("title") or [])[:4]
        plain = (" ".join(w for w in norm(k).split() if w not in LEVELS) for k in words)
        return list(dict.fromkeys(w for w in plain if len(w) > 2))[:40]

    def fetch(self, ctx, company, board):
        self.guard(ctx)
        if ctx.countries and "Canada" not in ctx.countries:
            return
        ctx.http.min_interval = max(ctx.http.min_interval, 5.0)  # honour Crawl-delay: 5
        read, slow = 0, None
        for kw in self.searches(ctx):
            try:
                html = ctx.http.get(self.SEARCH.format(q=quote_plus(kw))).text
                read += 1
            except Blocked:
                raise
            except FetchError as e:                               # some searches take its site too long: go on with the next
                slow = e
                continue
            for jid, card in re.findall(r'<article id="article-(\d+)"(.*?)</article>', html, re.S):
                part = lambda cls: text_of((re.search(rf'class="{cls}"[^>]*>(.*?)</(?:li|span)>', card, re.S) or [0, ""])[1])
                where = re.search(r'class="location".*?</span>\s*<span[^>]*>.*?</span>([^<]*)', card, re.S)
                town = re.sub(r"\s*\((\w\w)\)", r", \1", " ".join(unescape(where[1]).split())) if where else ""
                try:
                    day = datetime.strptime(part("date"), "%B %d, %Y").date().isoformat()
                except ValueError:
                    day = None
                yield RawJob(source=self.name, company=part("business") or "Unknown employer", board_key=self.board_key(company, board),
                             external_id=jid, title=part("noctitle")[:1].upper() + part("noctitle")[1:], url=self.PAGE + jid,
                             locations=[town or "Canada"], country="Canada", posted_at=day, is_employer_ats=False, needs_detail=True,
                             employment_type="internship" if "jobstudentflag" in card and "Internship" in card else None)
        if slow and not read:
            raise slow

    def fetch_detail(self, ctx, job):
        html = ctx.http.get(job.url).text
        named = re.search(r"Title posted on [^-<]{2,40}-\s*</span>([^<]{3,200})<", html)      # the employer's own title, not the standard one
        if named:
            job.title = " ".join(unescape(named[1]).split())
        body = re.search(r'>Job details</h2>(.*?)<div[^>]+class="(?:job-posting-detail-apply|job-posting-details-menu)', html, re.S)
        text = body[1] if body else ""
        seen = re.sub(r'<span class="hidden" property="description">.*?</span>', "", text, count=1, flags=re.S)      # a copy for search engines
        text = seen if len(text_of(seen)) > 300 else text
        if "&lt;" in text:                                        # postings from other boards carry their HTML as text
            text = unescape(text)
        job.description_html = re.sub(r"<(script|style)\b.*?</\1>", "", text, flags=re.S)
        job.needs_detail = False
        ats = ATS_HOST_RX.search(html)
        if ats:                                                   # the employer's own system
            job.url = unescape(ats[0])
        job.extra["aggregator_url"] = self.PAGE + job.external_id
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

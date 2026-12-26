"""intern-list.com: DISCOVERY ONLY (config.yaml -> aggregators -> internlist -> enabled).

The site's category lists (e.g. /?k=eng) are Airtable embeds, and airtable.com/robots.txt
disallows /embed/* and /shr*, so those are never fetched. Instead this adapter reads the site's
own sitemap.xml (robots.txt: Allow /) and opens each job page, which carries schema.org
JobPosting JSON-LD. Every job category in the sitemap is read; blog, guide and salary pages
are not.

Quirks handled here:
  * addressCountry is "US" even for Canadian jobs (Dorval, QC), so the country is worked out
    from the province / city instead.
  * "Apply Now" points to jobright.ai, another aggregator, so jobs stay is_employer_ats = False
    unless the page itself links to an employer ATS. New employers go to auto-discovery.
"""
from __future__ import annotations

import re

from ..classify import PROV_LOOKUP
from ..geo import COORDS
from ..models import RawJob
from .aggregators import ATS_HOST_RX, _Aggregator
from .jsonld import extract_jobpostings, jobposting_pay, text_of

SITEMAP = "https://www.intern-list.com/sitemap.xml"
# /<category>/<slug>_<numeric id>; non-job sections are excluded below
JOB_RX = re.compile(r"^https://www\.intern-list\.com/([a-z0-9-]+)/([a-z0-9_]+?)_(\d{5,})/?$")
NON_JOB = {"salaries", "job-search-blog", "job-function-guide", "ranking", "job-list",
           "faang-internship", "internship-cover-letter"}
LOC_RX = re.compile(r"<loc>\s*([^<\s]+)\s*</loc>", re.I)
CA_CITIES = {c.lower() for c in COORDS}


def canadian_location(addr: dict) -> str | None:
    """'Dorval, QC, Canada' when the address is Canadian, else None (site's country is unreliable)."""
    city = (addr.get("addressLocality") or "").strip()
    region = (addr.get("addressRegion") or "").strip()
    prov = PROV_LOOKUP.get(region.lower())
    if city.lower() == "canada" or (addr.get("addressCountry") or "").upper() in ("CA", "CAN", "CANADA"):
        return ", ".join(x for x in (city if city.lower() != "canada" else "", region, "Canada") if x)
    if prov or (not region and city.lower() in CA_CITIES):
        return ", ".join(x for x in (city, prov or region, "Canada") if x)
    return None


class InternListAdapter(_Aggregator):
    name = "internlist"

    def posting_urls(self, ctx) -> list[tuple[str, str]]:
        out, seen = [], set()
        for loc in LOC_RX.findall(ctx.http.get(SITEMAP).text):
            m = JOB_RX.match(loc)
            if not m or m.group(1) in NON_JOB or m.group(3) in seen:
                continue
            seen.add(m.group(3))
            out.append((m.group(3), loc))
        return out

    def fetch(self, ctx, company, board):
        self.guard(ctx)
        for ext_id, url in self.posting_urls(ctx):
            yield RawJob(source=self.name, company="", board_key=self.board_key(company, board),
                         external_id=ext_id, title="", url=url, is_employer_ats=False,
                         needs_detail=True, extra={"aggregator": self.name})

    def fetch_detail(self, ctx, job):
        page = ctx.http.get(job.url).text
        job.needs_detail = False
        jps = extract_jobpostings(page)
        if not jps:
            return job                                  # no title -> pipeline drops it
        jp = jps[0]
        job.title = text_of(jp.get("title") or "")
        org = jp.get("hiringOrganization") or {}
        job.company = (org.get("name") if isinstance(org, dict) else str(org)) or "Unknown employer"
        jl = jp.get("jobLocation") or []
        locs, ca = [], False
        for loc in ([jl] if isinstance(jl, dict) else jl):
            addr = (loc or {}).get("address") or {}
            if not isinstance(addr, dict):
                continue
            c = canadian_location(addr)
            if c:
                locs.append(c)
                ca = True
            else:
                s = ", ".join(x for x in (addr.get("addressLocality"), addr.get("addressRegion"),
                                          addr.get("addressCountry")) if x)
                if s:
                    locs.append(s)
        job.locations = locs
        job.country = "Canada" if ca else None
        job.description_html = jp.get("description") or ""
        job.posted_at = (jp.get("datePosted") or "")[:10] or None
        emp = jp.get("employmentType")
        job.employment_type = ", ".join(emp) if isinstance(emp, list) else emp
        if jp.get("jobLocationType") == "TELECOMMUTE":
            job.workplace = "remote"
        job.pay = jobposting_pay(jp)
        job.department = jp.get("industry")
        ident = jp.get("identifier")
        if isinstance(ident, dict) and ident.get("value"):
            job.extra["jobright_id"] = str(ident["value"])
        if isinstance(org, dict) and org.get("sameAs"):
            job.extra["employer_site"] = org["sameAs"]
        job.extra["aggregator_url"] = job.url
        ats = ATS_HOST_RX.search(page)
        if ats:                                         # follow to the employer's own system
            job.url = ats.group(0)
            job.is_employer_ats = True
        return job

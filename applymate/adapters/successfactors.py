"""SAP SuccessFactors Recruiting Marketing (jobs2web) career sites (best effort, public HTML).

Board config: {ats: successfactors, host: jobs.example.com, location: Canada}
List:   https://{host}/search/?q=&locationsearch=Canada&startrow={n}
        or https://{host}/sitemap.xml (a site map or a job feed) where the search page fills in its list with a script
Detail: https://{host}/job/<slug>/<id>/   (JSON-LD or itemprop markup)
"""
from __future__ import annotations

import re
from datetime import datetime
from html import unescape
from urllib.parse import quote_plus

from ..http import FetchError
from ..models import RawJob
from .base import Adapter
from .html_jsonld import posting_from_jsonld
from .jsonld import harvest_links, text_of


JOB_LINK = r"/job/[^\"']+/\d+/?$"


def itemprops(html: str) -> dict[str, str]:
    """schema.org microdata: <meta itemprop="x" content="..."> or <tag itemprop="x">text</tag>."""
    out = {m.group(1): unescape(m.group(2)).strip()
           for m in re.finditer(r'<meta\s+itemprop="(\w+)"\s+content="([^"]*)"', html or "")}
    m = re.search(r'<(\w+)[^>]*\bitemprop="title"[^>]*>(.*?)</\1>', html or "", re.S)
    if m and text_of(m.group(2)).strip():
        out["title"] = text_of(m.group(2)).strip()
    return out


def location_from(p: dict[str, str]) -> str:
    city, region, country = (p.get(k, "") for k in ("addressLocality", "addressRegion", "addressCountry"))
    if country.upper() in ("CA", "CAN"):
        country = "Canada"                       # "CA" on its own also means California
    if region and re.search(rf"\b{re.escape(region)}\b", city):
        region = ""                              # "Ottawa, ON" + "ON"
    return ", ".join(x for x in (city, region, country) if x)


def printed_locations(html: str) -> list[str]:
    """Newer page layouts only print it: <span ...>Dorval, QC, CAN, H4S 1Y9<br/></span>."""
    out = []
    for block in re.findall(r'<span[^>]*rtltextaligneligible[^>]*>([^<]*(?:<br\s*/?>[^<]*)*)</span>', html or ""):
        for line in re.split(r"<br\s*/?>", block):
            m = re.match(r"\s*([^,]{2,60}), ([^,]{2,40}), ([A-Z]{3})(?:,\s*[\w -]{3,12})?\s*$", unescape(line))
            if m:
                out.append(f"{m.group(1)}, {m.group(2)}, {'Canada' if m.group(3) == 'CAN' else m.group(3)}")
    return list(dict.fromkeys(out))


def from_feed(item: str) -> tuple[str, list[str], str]:
    """Title, location and description of one <item>: <title>Analyst (Ottawa, ON, CA, K1P 5T8)</title>. Its expiry date is
    only when the feed entry lapses, not a deadline."""
    def tag(name):
        m = re.search(rf"<{name}>\s*(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?\s*</{name}>", item, re.S)
        return unescape(m.group(1)).strip() if m else ""
    place = tag("g:location")
    title = tag("title").removesuffix(f"({place})").strip() if place else tag("title")
    bits = [x.strip() for x in place.split(",")]
    if len(bits) > 2:                                # city, region, country, postal code
        bits = [*bits[:2], "Canada" if bits[2] in ("CA", "CAN") else bits[2]]
    return title, [", ".join(bits)] if place else [], tag("description")


def _date(v: str | None) -> str | None:
    """'Thu Dec 24 00:00:00 UTC 2026' -> '2026-12-24'."""
    try:
        return datetime.strptime(re.sub(r" [A-Z]{3,4} (\d{4})$", r" \1", v or ""), "%a %b %d %H:%M:%S %Y").date().isoformat()
    except ValueError:
        return None


class SuccessFactorsAdapter(Adapter):
    name = "successfactors"
    newest_abroad = True
    required = ("host",)

    def fetch(self, ctx, company, board):
        self.check_config(board)
        host = board["host"]
        places = [quote_plus(board.get("location", "Canada"))] + ([""] if ctx.worldwide else [])
        queries = [""] if not board.get("keyword_search") else (ctx.keywords or [""])
        seen = set()

        def listed(u: str) -> RawJob:
            seen.add(u)
            return RawJob(source=self.name, company=company["name"], board_key=self.board_key(company, board),
                          external_id=re.search(r"/(\d+)/?$", u).group(1), title="", url=u, needs_detail=True,
                          detail_ref=u)
        for q, loc in [(q, loc) for loc in places for q in (queries if loc else [""])]:
            for start in range(0, int(board.get("max_rows", 1000)) if loc else 200, 25):
                url = f"https://{host}/search/?q={quote_plus(q)}&locationsearch={loc}&startrow={start}"
                html = ctx.http.get(url).text
                found = harvest_links(html, url, JOB_LINK)
                links = [u for u in found if u not in seen]
                if not links and (loc or not found):
                    break
                yield from map(listed, links)
        if not seen:
            try:
                xml = ctx.http.get(f"https://{host}/sitemap.xml").text
            except FetchError:
                return                           # no sitemap, or not allowed: the board stays empty
            for u in dict.fromkeys(unescape(x.strip()) for x in re.findall(r"<loc>(.*?)</loc>", xml, re.S)):
                if re.search(JOB_LINK, u):
                    yield listed(u)
            for item in re.findall(r"<item>(.*?)</item>", xml, re.S):       # newer sites: a feed with every job in it
                link = re.search(r"<link>\s*(\S+?)\s*</link>", item)
                u = unescape(link.group(1)) if link else ""
                if re.search(JOB_LINK, u) and u not in seen:
                    job = listed(u)
                    job.title, job.locations, job.description_html = from_feed(item)
                    job.needs_detail = False         # the feed has it all; these sites' job pages leave out the place
                    yield job

    def fetch_detail(self, ctx, job):
        html = ctx.http.get(job.detail_ref).text
        full = posting_from_jsonld(self, ctx, {"name": job.company, "key": job.board_key.split(":")[1]},
                                   {}, job.url, html, ext_id=job.external_id)
        if full:
            p = itemprops(html)
            if not any(x.strip() for x in full.locations or []):
                full.locations = [x for x in [location_from(p)] if x] or printed_locations(html)
                full.country = full.country or p.get("addressCountry") or None
            if p.get("title"):
                full.title = p["title"]
            full.posted_at = full.posted_at or _date(p.get("datePosted"))
            full.deadline = full.deadline or _date(p.get("validThrough"))
            m = re.search(r'<span[^>]*class="[^"]*jobdescription[^"]*"[^>]*>(.*?)</span>\s*</div>', html, re.S)
            if m and len(text_of(m.group(1))) > 200:
                full.description_html = m.group(1)      # not the page's menus and cookie notices
            elif 'class="joblayouttoken' in html:
                body = html[html.index('class="joblayouttoken'):]
                full.description_html = "<div " + re.split(r'<[^>]+(?:id|class)="footer', body)[0]
        if full and (not full.description_html or len(full.description_html) < 50):
            m = re.search(r'itemprop="description"[^>]*>(.*?)</span>\s*</div>', html, re.S)
            if m:
                full.description_html = m.group(1)
        if full:
            full.board_key, full.url, full.needs_detail = job.board_key, job.url, False
            return full
        return job

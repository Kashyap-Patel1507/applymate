"""Generic adapter for public HTML career sites that embed schema.org JobPosting JSON-LD.

Used for hospitals, municipalities, school boards, the Ontario Public Service and any employer
without a supported ATS API. Board config:
  ats: html_jsonld
  list_url: https://example.ca/careers            # one or more (list_urls: [...])
  link_pattern: '/careers/job/\\d+'               # regex for posting links on the list page
  page_param: page                               # optional pagination query parameter
  max_pages: 5
"""
from __future__ import annotations

import re
from urllib.parse import urlencode, urlsplit

from ..models import RawJob
from ..util import sha1
from .base import Adapter
from .jsonld import extract_jobpostings, harvest_links, jobposting_locations, jobposting_pay, text_of


def posting_from_jsonld(adapter: Adapter, ctx, company, board, url: str, page: str,
                        ext_id: str | None = None) -> RawJob | None:
    jps = extract_jobpostings(page)
    if not jps:
        m = re.search(r"<title>(.*?)</title>", page or "", re.S | re.I)
        title = text_of(m.group(1)) if m else ""
        body = re.search(r"<body[^>]*>(.*)</body>", page or "", re.S | re.I)
        if not title:
            return None
        return RawJob(source=adapter.name, company=company["name"],
                      board_key=adapter.board_key(company, board), external_id=ext_id or sha1(url)[:16],
                      title=title, url=url, description_html=body.group(1) if body else page)
    jp = jps[0]
    locs, country = jobposting_locations(jp)
    ident = jp.get("identifier")
    req = ident.get("value") if isinstance(ident, dict) else (ident if isinstance(ident, str) else None)
    emp = jp.get("employmentType")
    if isinstance(emp, list):
        emp = ", ".join(emp)
    return RawJob(
        source=adapter.name, company=company["name"], board_key=adapter.board_key(company, board),
        external_id=ext_id or str(req or sha1(url)[:16]), title=text_of(jp.get("title") or ""),
        url=jp.get("url") or url, locations=locs, country=country,
        description_html=jp.get("description") or "", posted_at=jp.get("datePosted"),
        deadline=jp.get("validThrough"), employment_type=emp,
        workplace="remote" if jp.get("jobLocationType") == "TELECOMMUTE" else None,
        pay=jobposting_pay(jp), req_id=str(req) if req else None,
    )


class HtmlJsonLdAdapter(Adapter):
    name = "html_jsonld"

    def board_id(self, board):
        u = board.get("list_url") or (board.get("list_urls") or ["?"])[0]
        return urlsplit(u).netloc + urlsplit(u).path.rstrip("/")

    def list_pages(self, board):
        urls = board.get("list_urls") or [board.get("list_url")]
        for u in [x for x in urls if x]:
            yield u
            if board.get("page_param"):
                for n in range(2, int(board.get("max_pages", 5)) + 1):
                    sep = "&" if "?" in u else "?"
                    yield u + sep + urlencode({board["page_param"]: n})

    def fetch(self, ctx, company, board):
        pattern = board.get("link_pattern") or r"job|career|posting|position"
        cap = int(ctx.settings.get("fetch", "html", "max_detail_pages", default=200))
        links: list[str] = []
        for page_url in self.list_pages(board):
            page = ctx.http.get(page_url).text
            # list pages sometimes embed every posting as JSON-LD already
            for jp_job in self._inline(ctx, company, board, page_url, page):
                yield jp_job
            new = [u for u in harvest_links(page, page_url, pattern) if u not in links]
            if not new:
                break
            links.extend(new)
        for u in links[:cap]:
            ext = sha1(u)[:16]
            job = RawJob(source=self.name, company=company["name"],
                         board_key=self.board_key(company, board), external_id=ext,
                         title="", url=u, needs_detail=True, detail_ref=u)
            yield job

    def _inline(self, ctx, company, board, url, page):
        jps = extract_jobpostings(page)
        if len(jps) > 1:
            for jp in jps:
                fake = f'<script type="application/ld+json">{__import__("json").dumps(jp)}</script>'
                j = posting_from_jsonld(self, ctx, company, board, jp.get("url") or url, fake)
                if j:
                    yield j

    def fetch_detail(self, ctx, job):
        page = ctx.http.get(job.detail_ref).text
        full = posting_from_jsonld(self, ctx, {"name": job.company, "key": job.board_key.split(":")[1]},
                                   {}, job.detail_ref, page, ext_id=job.external_id)
        if not full:
            return job
        full.board_key = job.board_key
        full.needs_detail = False
        return full


class SitemapJsonLdAdapter(HtmlJsonLdAdapter):
    """Career sites that publish every posting in a sitemap (Phenom and similar, e.g. jobs.bmo.com)
    and embed schema.org JobPosting JSON-LD on each job page. Board config:
      ats: sitemap_jsonld
      sitemap_url: https://jobs.bmo.com/ca/en/sitemap_index.xml   # index or plain urlset
      link_pattern: '/job/'                                         # which <loc> URLs are postings
      id_pattern: '/job/([^/]+)'                                    # optional: stable id from the URL
    Every listed posting counts as "seen" (so closures are exact); new postings are opened at most
    fetch.html.max_new_details per run, the rest on following runs."""
    name = "sitemap_jsonld"
    LOC_RX = re.compile(r"<loc>\s*([^<\s]+)\s*</loc>", re.I)

    def board_id(self, board):
        u = board.get("sitemap_url") or "?"
        return urlsplit(u).netloc + urlsplit(u).path.rstrip("/")

    def posting_urls(self, ctx, board) -> list[str]:
        pattern = re.compile(board.get("link_pattern") or r"/job/")
        todo, seen_maps, out = [board["sitemap_url"]], set(), []
        while todo and len(seen_maps) < 50:
            sm = todo.pop(0)
            if sm in seen_maps:
                continue
            seen_maps.add(sm)
            xml = ctx.http.get(sm).text
            for loc in self.LOC_RX.findall(xml):
                if "<sitemapindex" in xml[:500].lower() or (loc.endswith(".xml") and "sitemap" in loc.lower()):
                    todo.append(loc)
                elif pattern.search(loc) and loc not in out:
                    out.append(loc)
        return out

    def ext_id(self, board, url: str) -> str:
        m = re.search(board.get("id_pattern") or r"/job/([^/?#]+)", url)
        return m.group(1) if m else sha1(url)[:16]

    def fetch(self, ctx, company, board):
        self.check_config(board)
        budget = int(ctx.settings.get("fetch", "html", "max_new_details", default=250))
        bkey = self.board_key(company, board)
        for u in self.posting_urls(ctx, board):
            ext = self.ext_id(board, u)
            if not ctx.have_detail(bkey, ext):
                if budget <= 0:
                    continue          # picked up on a later run; not stored yet, so nothing closes
                budget -= 1
            yield RawJob(source=self.name, company=company["name"], board_key=bkey, external_id=ext,
                         title="", url=u, needs_detail=True, detail_ref=u)

    required = ("sitemap_url",)

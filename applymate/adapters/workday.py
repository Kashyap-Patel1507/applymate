"""Workday CXS API.

List:   POST https://{tenant}.wd{N}.myworkdayjobs.com/wday/cxs/{tenant}/{site}/jobs
        {"appliedFacets":{...},"limit":20,"offset":0,"searchText":"..."}
Detail: GET  https://{tenant}.wd{N}.myworkdayjobs.com/wday/cxs/{tenant}/{site}{externalPath}

Strategy per board (site):
  1. first page with no facets -> read the facet tree, find the facet for the countries we read
  2. re-query with that facet; if that total <= fetch.workday.max_full_board fetch ALL
     (empty searchText), otherwise run one search per keyword (union of profiles' target titles)
  3. details are fetched only for jobs we don't already have (incremental)
Each company can list several sites (corporate, early talent/campus, retail, clinical...).
"""
from __future__ import annotations

from ..classify import parse_location
from ..models import RawJob
from ..world import country_name
from .base import Adapter, AdapterError

CA_PROVINCES = ("ontario", "quebec", "québec", "british columbia", "alberta", "manitoba",
                "saskatchewan", "nova scotia", "new brunswick", "newfoundland",
                "prince edward island", "yukon", "nunavut", "northwest territories")


def _walk_facets(facets, parent_param=None):
    for f in facets or []:
        param = f.get("facetParameter") or parent_param
        for v in f.get("values") or []:
            if "values" in v and v.get("values"):
                yield from _walk_facets([v], param)
            else:
                yield param, v


def find_country_facet(facets, countries: list[str]) -> tuple[str, list[str]] | None:
    """Return (facetParameter, [ids]) selecting these countries, or None."""
    if countries == ["Canada"] and (found := find_canada_facet(facets)):
        return found
    by_country: dict[str, list[str]] = {}
    by_place: dict[str, list[str]] = {}
    for param, v in _walk_facets(facets):
        desc = (v.get("descriptor") or "").strip()
        if not param or not v.get("id") or not desc:
            continue
        if country_name(desc) in countries and "country" in param.lower():
            by_country.setdefault(param, []).append(v["id"])
        elif "location" in param.lower() and parse_location(desc).country in countries:      # "Toronto, ON"
            by_place.setdefault(param, []).append(v["id"])
    found = by_country or by_place
    return max(found.items(), key=lambda x: len(x[1])) if found else None


def find_canada_facet(facets) -> tuple[str, list[str]] | None:
    """Return (facetParameter, [ids]) selecting Canada, or None."""
    for param, v in _walk_facets(facets):
        desc = (v.get("descriptor") or "").strip().lower()
        if desc == "canada" and param and "country" in param.lower():
            return param, [v["id"]]
    for param, v in _walk_facets(facets):
        desc = (v.get("descriptor") or "").strip().lower()
        if desc == "canada" and param:
            return param, [v["id"]]
    # fall back: location facet values that are Canadian provinces / "..., Canada"
    best: dict[str, list[str]] = {}
    for param, v in _walk_facets(facets):
        desc = (v.get("descriptor") or "").lower()
        if param and v.get("id") and ("canada" in desc or any(p in desc for p in CA_PROVINCES)):
            best.setdefault(param, []).append(v["id"])
    if best:
        param = max(best, key=lambda k: len(best[k]))
        return param, best[param]
    return None


class WorkdayAdapter(Adapter):
    name = "workday"
    newest_abroad = True
    required = ("tenant", "site", "wd")

    def board_id(self, board):
        return f"{board.get('tenant')}/{board.get('site')}"

    @staticmethod
    def base(board) -> str:
        host = board.get("host") or f"{board['tenant']}.wd{board['wd']}.myworkdayjobs.com"
        return f"https://{host}"

    def _list_url(self, board):
        return f"{self.base(board)}/wday/cxs/{board['tenant']}/{board['site']}/jobs"

    def _page(self, ctx, board, offset, search="", facets=None, limit=20):
        body = {"appliedFacets": facets or {}, "limit": limit, "offset": offset,
                "searchText": search}
        return ctx.http.post_json(self._list_url(board), body,
                                  headers={"Accept": "application/json"})

    def fetch(self, ctx, company, board):
        self.check_config(board)
        cfg = ctx.settings.get("fetch", "workday", default={}) or {}
        page_size = int(cfg.get("page_size", 20))
        max_full = int(cfg.get("max_full_board", 2500))
        max_kw = int(cfg.get("max_keyword_results", 400))
        first = self._page(ctx, board, 0, limit=page_size)
        if "jobPostings" not in first:
            raise AdapterError("unexpected Workday response (no jobPostings)")
        newest = first
        wanted = ctx.countries or ["Canada"]
        facet = find_country_facet(first.get("facets"), wanted)
        here = ("CA" if wanted == ["Canada"] else wanted[0]) if facet and len(wanted) == 1 else None
        applied = {facet[0]: facet[1]} if facet else {}
        if facet:
            first = self._page(ctx, board, 0, facets=applied, limit=page_size)
        total = int(first.get("total") or 0)
        seen: set[str] = set()
        if total <= max_full:
            yield from self._paginate(ctx, company, board, first, "", applied, total, page_size,
                                      seen, here, ctx.max_jobs)
        else:
            self.log.info("large board; keyword search", extra={"data": {
                "board": self.board_id(board), "total": total, "keywords": len(ctx.keywords)}})
            for kw in ctx.keywords or []:
                page = self._page(ctx, board, 0, search=kw, facets=applied, limit=page_size)
                kt = min(int(page.get("total") or 0), max_kw)
                yield from self._paginate(ctx, company, board, page, kw, applied, kt, page_size,
                                          seen, here, max_kw)
        if facet and not ctx.countries:          # Workday allows few requests: Canada in full, then the newest jobs elsewhere
            most = int(cfg.get("newest_abroad", 60))
            yield from self._paginate(ctx, company, board, newest, "", {}, min(int(newest.get("total") or 0), most), page_size,
                                      seen, None, most)

    def _paginate(self, ctx, company, board, page, search, applied, total, size, seen,
                  country, cap):
        offset = 0
        n = 0
        while True:
            posts = page.get("jobPostings") or []
            for p in posts:
                path = p.get("externalPath")
                if not path or path in seen:
                    continue
                seen.add(path)
                n += 1
                yield self.parse(p, company, board, country)
                if cap and n >= cap:
                    return
            offset += size
            if not posts or offset >= total:
                return
            page = self._page(ctx, board, offset, search=search, facets=applied, limit=size)

    def parse(self, p: dict, company: dict, board: dict, country: str | None) -> RawJob:
        path = p["externalPath"]
        bullets = p.get("bulletFields") or []
        loc = p.get("locationsText") or ""
        return RawJob(
            source=self.name, company=company["name"], board_key=self.board_key(company, board),
            external_id=path, title=(p.get("title") or "").strip(),
            url=f"{self.base(board)}/en-US/{board['site']}{path}",
            locations=[loc] if loc else [], country=country,
            posted_at=p.get("postedOn"), req_id=bullets[0] if bullets else None,
            employment_type=p.get("timeType"), workplace=p.get("remoteType"),
            needs_detail=True, detail_ref=path, extra={"board_kind": board.get("kind")},
        )

    def fetch_detail(self, ctx, job: RawJob) -> RawJob:
        tenant_site = job.board_key.split(":", 2)[2]
        tenant, site = tenant_site.split("/", 1)
        board = {"tenant": tenant, "site": site, "wd": job.extra.get("wd")}
        base = job.url.split("/en-US/")[0]
        d = ctx.http.get_json(f"{base}/wday/cxs/{tenant}/{site}{job.detail_ref}")
        info = d.get("jobPostingInfo") or {}
        job.description_html = info.get("jobDescription") or ""
        locs = [info.get("location")] + list(info.get("additionalLocations") or [])
        job.locations = [x for x in locs if x] or job.locations
        country = (info.get("country") or {}).get("descriptor") or \
            ((info.get("jobRequisitionLocation") or {}).get("country") or {}).get("descriptor")
        if country:
            job.country = country
        job.employment_type = info.get("timeType") or job.employment_type
        job.workplace = info.get("remoteType") or job.workplace
        job.req_id = info.get("jobReqId") or job.req_id
        job.posted_at = info.get("startDate") or job.posted_at
        if info.get("endDate"):
            job.deadline = info["endDate"]
        job.url = info.get("externalUrl") or job.url
        _ = board
        return job

    def verify(self, ctx, company, board):
        first = self._page(ctx, board, 0, limit=1)
        if "jobPostings" not in first:
            return False, "no jobPostings in response"
        facet = find_canada_facet(first.get("facets"))
        return True, f"total={first.get('total')} canada_facet={'yes' if facet else 'no'}"

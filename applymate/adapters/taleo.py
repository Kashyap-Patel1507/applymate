"""Oracle Taleo Enterprise career sections (best effort).

Board config: {ats: taleo, host: acme.taleo.net, section: 2, portal: 101430233}
Newer sections (REST):
  List:   POST https://{host}/careersection/rest/jobboard/searchjobs?lang=en&portal={portal}
Older sections (no portal id; e.g. hhsc.taleo.net): the first results page is embedded in the
search page's hidden "initialHistory" field ("!|!"-separated); later pages come from
  POST https://{host}/careersection/{section}/jobsearch.ajax  (rlPager.currentPage=N)
Apply:  https://{host}/careersection/{section}/jobdetail.ftl?job={contestNo}&lang=en
A section showing "Career Section Unavailable" has been retired by the employer.
"""
from __future__ import annotations

import html as htmllib
import re
from datetime import timedelta
from urllib.parse import unquote

from ..models import RawJob
from ..util import parse_date, today
from .base import Adapter, AdapterError
from .html_jsonld import posting_from_jsonld


class TaleoAdapter(Adapter):
    name = "taleo"
    required = ("host", "section")

    def search_page(self, ctx, board) -> str:
        html = ctx.http.get(f"https://{board['host']}/careersection/{board['section']}/jobsearch.ftl?lang=en").text
        if "Career Section Unavailable" in html[:3000]:
            raise AdapterError("taleo: career section unavailable (retired by the employer)")
        return html

    def resolve_portal(self, ctx, board, html: str | None = None) -> str | None:
        """The REST search needs the numeric portal id; it is embedded in newer public pages.
        Returns None for older sections, which are read through the legacy list instead."""
        if board.get("portal"):
            return str(board["portal"])
        html = html if html is not None else self.search_page(ctx, board)
        m = re.search(r"portal[\"'=:\s]+(\d{6,})", html)
        if not m:
            if "initialHistory" in html:
                return None
            raise AdapterError("taleo: could not find portal id on the career section page")
        board["portal"] = m.group(1)
        return board["portal"]

    def verify(self, ctx, company, board):
        portal = self.resolve_portal(ctx, board)
        n = sum(1 for _ in zip(range(1), self.fetch(ctx, company, board)))
        return True, f"portal={portal}; sample jobs={n}"

    def board_id(self, board):
        return f"{board.get('host')}/{board.get('section')}"

    def fetch(self, ctx, company, board):
        self.check_config(board)
        html = None if board.get("portal") else self.search_page(ctx, board)
        if self.resolve_portal(ctx, board, html) is None:
            yield from self.fetch_legacy(ctx, company, board, html)
            return
        url = f"https://{board['host']}/careersection/rest/jobboard/searchjobs"
        page, jobs = 1, []
        while page <= 100:
            body = {"multilineEnabled": False, "sortingSelection": {"sortBySelectionParam": "3",
                    "ascendingSortingOrder": "false"}, "fieldData": {"fields": {"KEYWORD": "",
                    "LOCATION": board.get("location_id", "")}, "valid": True},
                    "filterSelectionParam": {"searchFilterSelections": []},
                    "advancedSearchFiltersSelectionParam": {"searchFilterSelections": []},
                    "pageNo": page}
            data = ctx.http.post_json(url + f"?lang=en&portal={board['portal']}", body,
                                      headers={"tz": "GMT-05:00"})
            reqs = data.get("requisitionList") or []
            for r in reqs:
                cols = r.get("column") or []
                contest = r.get("contestNo") or r.get("jobId")
                title = cols[0] if cols else ""
                loc = cols[1] if len(cols) > 1 else ""
                posted = parse_date(cols[2]) if len(cols) > 2 else None    # some sites show other text here
                jobs.append(RawJob(source=self.name, company=company["name"],
                             board_key=self.board_key(company, board), external_id=str(contest),
                             title=str(title).strip(),
                             url=f"https://{board['host']}/careersection/{board['section']}/jobdetail.ftl?job={contest}&lang=en",
                             locations=[str(loc).strip('[]"')] if loc else [], posted_at=posted,
                             needs_detail=True))
            paging = data.get("pagingData") or {}
            total, size = int(paging.get("totalCount") or 0), int(paging.get("pageSize") or 25)
            if not reqs or page * size >= total:
                break
            page += 1
        # Employers choose the columns. If any date is in the future, the third one is the closing date.
        limit = (today() + timedelta(days=1)).isoformat()
        if any((parse_date(j.posted_at) or "") > limit for j in jobs):
            for j in jobs:
                j.deadline, j.posted_at = j.posted_at, None
        yield from jobs

    def fetch_detail(self, ctx, job):
        html = ctx.http.get(job.url).text
        if job.extra.get("taleo_legacy"):
            blocks = [x[3:] for x in self.history_parts(html) if x.startswith("!*!") and len(x[3:].strip()) > 8]
            job.description_html = "\n".join(blocks).replace("\\:", ":")
            return job
        full = posting_from_jsonld(self, ctx, {"name": job.company, "key": job.board_key.split(":")[1]},
                                   {}, job.url, html, ext_id=job.external_id)
        if full and full.description_html:
            job.description_html = full.description_html
        if full:
            job.posted_at = job.posted_at or full.posted_at
            job.deadline = job.deadline or full.deadline
        return job

    # ------------------------------------------------------------------ older sections
    DATE_RX = re.compile(r"^(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]* \d{1,2}, \d{4}$")
    TYPES = {"full-time", "part-time", "casual", "temporary", "contract", "permanent", "seasonal", "co-op",
             "internship", "temporary full-time", "temporary part-time"}

    PROVINCES = {"ontario", "quebec", "québec", "alberta", "british columbia", "manitoba", "saskatchewan",
                 "nova scotia", "new brunswick", "newfoundland and labrador", "prince edward island",
                 "yukon", "northwest territories", "nunavut", "canada"}

    @classmethod
    def norm_loc(cls, loc: str) -> str:
        """Taleo often writes "Province-City" (e.g. "Ontario-Hamilton"); make it "Hamilton, Ontario"."""
        if "-" in loc and "," not in loc:
            a, b = (x.strip() for x in loc.split("-", 1))
            return f"{b}, {a}" if a.lower() in cls.PROVINCES else f"{a}, {b}"
        return loc

    @staticmethod
    def history_parts(text: str) -> list[str]:
        m = re.search(r'id="initialHistory"[^>]*value="([^"]*)"', text)
        raw = htmllib.unescape(m.group(1)) if m else htmllib.unescape(text)
        return [unquote(x) for x in raw.split("!|!")]

    @classmethod
    def parse_legacy_list(cls, parts: list[str]) -> tuple[list[dict], int | None]:
        """Records look like: id, title, id, title, id x5, then type, job no., location, ...dates."""
        starts = [i for i in range(len(parts) - 4) if parts[i].isdigit() and len(parts[i]) >= 4
                  and parts[i + 2] == parts[i] and parts[i + 3] == parts[i + 1] and not parts[i + 1].isdigit()]
        recs, seen = [], set()
        for n, i in enumerate(starts):
            if parts[i] in seen:
                continue
            seen.add(parts[i])
            end = starts[n + 1] if n + 1 < len(starts) else min(len(parts), i + 60)
            body = [x for x in parts[i + 4:end] if x and x != parts[i]]
            dates = [x for x in body if cls.DATE_RX.match(x.strip())]
            etype = next((x for x in body if x.strip().lower() in cls.TYPES), None)
            contest = next((x for x in body if x.isdigit() and x != parts[i]), parts[i])
            loc = next((x for x in body if re.match(r"^[A-Z][A-Za-z .'-]+-[A-Z][A-Za-z .'-]+$", x.strip())
                        or re.match(r"^[A-Z][A-Za-z .'-]+, ?[A-Z]{2}\b", x.strip())), "")
            recs.append({"id": parts[i], "title": parts[i + 1].strip(), "contest": contest, "type": etype,
                         "location": cls.norm_loc(loc),
                         "posted": dates[0] if dates else None, "closing": dates[1] if len(dates) > 1 else None})
        total = next((int(m.group(1)) for x in parts for m in [re.search(r"\((\d+) jobs? found\)", x)] if m), None)
        return recs, total

    def _legacy_page(self, ctx, base, page):
        text = ctx.http.post(base + "jobsearch.ajax", data={
            "ftlpageid": "reqListBasicPage", "ftlinterfaceid": "requisitionListInterface", "ftlcompid": "rlPager",
            "jsfCmdId": "rlPager", "ftlcompclass": "PagerComponent", "ftlcallback": "requisition_restoreDatesValues",
            "ftlajaxid": "ftlx1", "rlPager.currentPage": str(page), "lang": "en", "tz": "GMT-05:00"},
            headers={"Content-Type": "application/x-www-form-urlencoded", "Referer": base + "jobsearch.ftl?lang=en"}).text
        return self.parse_legacy_list(self.history_parts(text))[0]

    def fetch_legacy(self, ctx, company, board, html):
        """The embedded first page and the paged results aren't sorted the same way, so read every
        page through the pager and make a second pass if anything is still missing."""
        base = f"https://{board['host']}/careersection/{board['section']}/"
        first, total = self.parse_legacy_list(self.history_parts(html))
        found = {r["id"]: r for r in first}
        size = max(1, len(first))
        pages = min(50, -(-(total or len(first)) // size))
        for _ in range(2):
            for page in range(1, pages + 1):
                for r in self._legacy_page(ctx, base, page):
                    found.setdefault(r["id"], r)
            if total is None or len(found) >= total:
                break
        for r in found.values():
            yield RawJob(source=self.name, company=company["name"], board_key=self.board_key(company, board),
                         external_id=r["contest"], title=r["title"],
                         url=f"{base}jobdetail.ftl?job={r['contest']}&lang=en",
                         locations=[r["location"]] if r["location"] else [], employment_type=r["type"],
                         posted_at=_iso(r["posted"]), deadline=_iso(r["closing"]), needs_detail=True,
                         extra={"taleo_legacy": True})


def _iso(d: str | None) -> str | None:
    from datetime import datetime
    try:
        return datetime.strptime(d.strip(), "%b %d, %Y").date().isoformat() if d else None
    except ValueError:
        return None

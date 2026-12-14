"""Ceridian Dayforce candidate portal (best effort).

Board config: {ats: dayforce, tenant: acme, board: CANDIDATEPORTAL}
List: POST https://jobs.dayforcehcm.com/api/geo/{tenant}/jobposting/search
Page: https://jobs.dayforcehcm.com/en-US/{tenant}/{board}/jobs/{id}
"""
from __future__ import annotations

from ..models import RawJob
from ..http import Blocked, FetchError
from .base import Adapter
from .html_jsonld import posting_from_jsonld


class DayforceAdapter(Adapter):
    name = "dayforce"
    required = ("tenant", "board")

    def board_id(self, board):
        return f"{board.get('tenant')}/{board.get('board')}"

    def fetch(self, ctx, company, board):
        self.check_config(board)
        url = f"https://jobs.dayforcehcm.com/api/geo/{board['tenant']}/jobposting/search"
        start = 0
        while True:
            body = {"clientNamespace": board["tenant"], "jobBoardCode": board["board"],
                    "cultureCode": "en-US", "distanceUnit": 0, "paginationStart": start}
            try:
                data = ctx.http.post_json(url, body)
            except FetchError as e:
                if e.status == 403:      # the portal refuses automated requests; we don't work around it
                    raise Blocked(f"dayforce: job list answered HTTP 403 for {board['tenant']}; not working around it", 403)
                raise
            posts = data.get("jobPostings") or []
            for p in posts:
                locs, country = [], None
                for l in p.get("postingLocations") or []:
                    country = country or l.get("isoCountryCode")
                    s = ", ".join(x for x in [l.get("cityName"), l.get("stateCode"),
                                               l.get("isoCountryCode")] if x)
                    if s:
                        locs.append(s)
                pid = p.get("jobPostingId")
                yield RawJob(
                    source=self.name, company=company["name"],
                    board_key=self.board_key(company, board), external_id=str(pid),
                    title=(p.get("jobTitle") or "").strip(),
                    url=f"https://jobs.dayforcehcm.com/en-US/{board['tenant']}/{board['board']}/jobs/{pid}",
                    locations=locs, country=country, posted_at=p.get("postingStartTimestampUTC"),
                    deadline=p.get("postingExpiryTimestampUTC"),
                    description_html=p.get("jobPostingContent") or None,
                    needs_detail=not p.get("jobPostingContent"))
            start += len(posts)
            if not posts or start >= int(data.get("maxCount") or 0):
                break

    def fetch_detail(self, ctx, job):
        html = ctx.http.get(job.url).text
        full = posting_from_jsonld(self, ctx, {"name": job.company, "key": job.board_key.split(":")[1]},
                                   {}, job.url, html, ext_id=job.external_id)
        if full and full.description_html:
            job.description_html = full.description_html
        return job

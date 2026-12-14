"""Oracle Recruiting Cloud (HCM) candidate experience REST API.

Board config: {ats: oracle, host: eeho.fa.us2.oraclecloud.com, site: CX_1}
List:   GET https://{host}/hcmRestApi/resources/latest/recruitingCEJobRequisitions
        ?onlyData=true&expand=requisitionList.secondaryLocations
        &finder=findReqs;siteNumber={site},limit=25,offset=N,keyword="...",sortBy=POSTING_DATES_DESC
Detail: GET .../recruitingCEJobRequisitionDetails?expand=all&onlyData=true
        &finder=ById;Id="{id}",siteNumber={site}
Apply:  https://{host}/hcmUI/CandidateExperience/en/sites/{site}/job/{id}
"""
from __future__ import annotations

from ..models import RawJob
from .base import Adapter


class OracleAdapter(Adapter):
    name = "oracle"
    required = ("host", "site")

    def board_id(self, board):
        return f"{board.get('host')}/{board.get('site')}"

    def _list(self, ctx, board, offset, keyword=""):
        cfg = ctx.settings.get("fetch", "oracle", default={}) or {}
        size = int(cfg.get("page_size", 25))
        finder = f"findReqs;siteNumber={board['site']},limit={size},offset={offset},sortBy=POSTING_DATES_DESC"
        if keyword:
            finder += f',keyword="{keyword}"'
        if board.get("location_id"):
            finder += f",locationId={board['location_id']}"
        url = f"https://{board['host']}/hcmRestApi/resources/latest/recruitingCEJobRequisitions"
        data = ctx.http.get_json(url, params={"onlyData": "true", "finder": finder,
                                              "expand": "requisitionList.secondaryLocations"})
        items = data.get("items") or [{}]
        return items[0].get("requisitionList") or [], int(items[0].get("TotalJobsCount") or 0), size

    def fetch(self, ctx, company, board):
        self.check_config(board)
        max_pages = int(ctx.settings.get("fetch", "oracle", "max_pages", default=60))
        offset, page = 0, 0
        while page < max_pages:
            reqs, total, size = self._list(ctx, board, offset)
            for r in reqs:
                job = self.parse(r, company, board)
                if job:
                    yield job
            offset += size
            page += 1
            if not reqs or offset >= total:
                break

    def parse(self, r, company, board):
        country = r.get("PrimaryLocationCountry")
        locs = [r.get("PrimaryLocation")] + [s.get("Name") for s in r.get("secondaryLocations") or []]
        site_base = f"https://{board['host']}/hcmUI/CandidateExperience/en/sites/{board['site']}"
        return RawJob(
            source=self.name, company=company["name"], board_key=self.board_key(company, board),
            external_id=str(r["Id"]), title=(r.get("Title") or "").strip(),
            url=f"{site_base}/job/{r['Id']}", locations=[x for x in locs if x], country=country,
            description_text=r.get("ShortDescriptionStr"), posted_at=r.get("PostedDate"),
            workplace=r.get("WorkplaceType"), employment_type=r.get("JobSchedule"),
            needs_detail=True, detail_ref={"host": board["host"], "site": board["site"]},
        )

    def fetch_detail(self, ctx, job):
        ref = job.detail_ref
        url = f"https://{ref['host']}/hcmRestApi/resources/latest/recruitingCEJobRequisitionDetails"
        d = ctx.http.get_json(url, params={"expand": "all", "onlyData": "true",
                                           "finder": f'ById;Id="{job.external_id}",siteNumber={ref["site"]}'})
        it = (d.get("items") or [{}])[0]
        parts = [it.get("ExternalDescriptionStr") or "", it.get("ExternalResponsibilitiesStr") or "",
                 it.get("ExternalQualificationsStr") or ""]
        job.description_html = "\n".join(p for p in parts if p) or job.description_text
        job.employment_type = it.get("JobSchedule") or it.get("WorkerType") or job.employment_type
        job.deadline = it.get("ExternalPostedEndDate") or job.deadline
        job.req_id = it.get("RequisitionNumber") or job.req_id
        return job

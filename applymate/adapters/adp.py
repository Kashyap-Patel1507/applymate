"""ADP Workforce Now public career center (best effort).

Board config: {ats: adp, cid: <uuid>, cc_id: <id, optional>}
List:   https://workforcenow.adp.com/mascsr/default/careercenter/public/events/staffing/v1/job-requisitions
Detail: .../job-requisitions/{itemID}
"""
from __future__ import annotations

from ..models import RawJob
from .base import Adapter

BASE = "https://workforcenow.adp.com/mascsr/default/careercenter/public/events/staffing/v1/job-requisitions"


class AdpAdapter(Adapter):
    name = "adp"
    required = ("cid",)

    def board_id(self, board):
        return str(board.get("cid"))

    def _params(self, board, extra=None):
        p = {"cid": board["cid"], "lang": "en_CA", "locale": "en_CA"}
        if board.get("cc_id"):
            p["ccId"] = board["cc_id"]
        p.update(extra or {})
        return p

    def fetch(self, ctx, company, board):
        self.check_config(board)
        skip, top = 0, 20
        while True:
            data = ctx.http.get_json(BASE, params=self._params(board, {"$top": top, "$skip": skip}))
            reqs = data.get("jobRequisitions") or []
            for r in reqs:
                locs, country = [], None
                for l in r.get("requisitionLocations") or []:
                    a = l.get("address") or {}
                    country = country or ((a.get("country") or {}).get("codeValue"))
                    s = ", ".join(x for x in [a.get("cityName"),
                                               (a.get("countrySubdivisionLevel1") or {}).get("codeValue"),
                                               (a.get("country") or {}).get("codeValue")] if x)
                    locs.append(s or (l.get("nameCode") or {}).get("shortName") or "")
                url = ("https://workforcenow.adp.com/mascsr/default/mdf/recruitment/recruitment.html"
                       f"?cid={board['cid']}&jobId={r['itemID']}&lang=en_CA")
                if board.get("cc_id"):
                    url += f"&ccId={board['cc_id']}"
                yield RawJob(source=self.name, company=company["name"],
                             board_key=self.board_key(company, board), external_id=str(r["itemID"]),
                             title=(r.get("requisitionTitle") or "").strip(), url=url,
                             locations=[l for l in locs if l], country=country,
                             posted_at=r.get("postDate"),
                             employment_type=(r.get("workLevelCode") or {}).get("shortName"),
                             needs_detail=True, detail_ref=board)
            skip += top
            total = int(((data.get("meta") or {}).get("totalNumber")) or 0)
            if not reqs or skip >= total:
                break

    def fetch_detail(self, ctx, job):
        d = ctx.http.get_json(f"{BASE}/{job.external_id}", params=self._params(job.detail_ref))
        job.description_html = d.get("requisitionDescription") or ""
        return job

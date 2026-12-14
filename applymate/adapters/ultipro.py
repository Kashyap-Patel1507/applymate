"""UKG Pro (UltiPro) Recruiting job boards.

Board config: {ats: ultipro, tenant: ACM1001ACME, board_id: 2d8d...-...}
List:   POST https://recruiting.ultipro.com/{tenant}/JobBoard/{board_id}/JobBoardView/LoadSearchResults
Detail: https://recruiting.ultipro.com/{tenant}/JobBoard/{board_id}/OpportunityDetail?opportunityId={id}
"""
from __future__ import annotations

import json
import re

from ..models import RawJob
from .base import Adapter


class UltiProAdapter(Adapter):
    name = "ultipro"
    required = ("tenant", "board_id")

    def board_id(self, board):
        return f"{board.get('tenant')}/{board.get('board_id')}"

    def _base(self, board):
        host = board.get("host", "recruiting.ultipro.com")
        return f"https://{host}/{board['tenant']}/JobBoard/{board['board_id']}"

    def fetch(self, ctx, company, board):
        self.check_config(board)
        skip, top = 0, 50
        while True:
            body = {"opportunitySearch": {"Top": top, "Skip": skip, "QueryString": "",
                                          "OrderBy": [{"Value": "postedDateDesc",
                                                       "PropertyName": "PostedDate",
                                                       "Ascending": False}], "Filters": []},
                    "matchCriteria": {"PreferredJobs": [], "Educations": [],
                                      "LicenseAndCertifications": [], "Skills": [],
                                      "hasNoLicenses": False, "SkippedSkills": []}}
            data = ctx.http.post_json(self._base(board) + "/JobBoardView/LoadSearchResults", body)
            opps = data.get("opportunities") or []
            for o in opps:
                yield self.parse(o, company, board)
            skip += top
            if not opps or skip >= int(data.get("totalCount") or 0):
                break

    def parse(self, o, company, board):
        locs, country = [], None
        for l in o.get("Locations") or []:
            a = l.get("Address") or {}
            country = country or ((a.get("Country") or {}).get("Code"))
            s = ", ".join(x for x in [a.get("City"), (a.get("State") or {}).get("Code"),
                                       (a.get("Country") or {}).get("Code")] if x)
            if s:
                locs.append(s)
        return RawJob(
            source=self.name, company=company["name"], board_key=self.board_key(company, board),
            external_id=str(o["Id"]), title=(o.get("Title") or "").strip(),
            url=f"{self._base(board)}/OpportunityDetail?opportunityId={o['Id']}",
            locations=locs, country=country, posted_at=o.get("PostedDate"),
            employment_type="Full-time" if o.get("FullTime") else "Part-time" if o.get("FullTime") is False else None,
            description_text=o.get("BriefDescription"), req_id=o.get("RequisitionNumber"),
            department=o.get("JobCategoryName"), needs_detail=True,
        )

    def fetch_detail(self, ctx, job):
        html = ctx.http.get(job.url).text
        m = re.search(r"opportunity\s*:\s*(\{.*?\})\s*,\s*\n", html, re.S) or \
            re.search(r"new US\.Opportunity\.CandidateOpportunityDetail\((\{.*?\})\)", html, re.S)
        if m:
            try:
                d = json.loads(m.group(1))
                job.description_html = d.get("Description") or job.description_html
            except ValueError:
                pass
        return job

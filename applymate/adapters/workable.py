"""Workable: https://apply.workable.com/api/v1/widget/accounts/{sub}?details=true"""
from __future__ import annotations

from ..models import RawJob
from .base import Adapter


class WorkableAdapter(Adapter):
    name = "workable"
    required = ("token",)

    def fetch(self, ctx, company, board):
        self.check_config(board)
        data = ctx.http.get_json(f"https://apply.workable.com/api/v1/widget/accounts/{board['token']}",
                                 params={"details": "true"}, conditional=True)
        for j in data.get("jobs") or []:
            locs, country = [], j.get("country")
            for l in j.get("locations") or []:
                s = ", ".join(x for x in [l.get("city"), l.get("region"), l.get("country")] if x)
                if s:
                    locs.append(s)
            if not locs:
                s = ", ".join(x for x in [j.get("city"), j.get("state"), j.get("country")] if x)
                locs = [s] if s else []
            yield RawJob(
                source=self.name, company=company["name"], board_key=self.board_key(company, board),
                external_id=str(j.get("shortcode") or j.get("code")), title=(j.get("title") or "").strip(),
                url=j.get("url") or f"https://apply.workable.com/{board['token']}/j/{j.get('shortcode')}/",
                locations=locs, country=country, description_html=j.get("description"),
                posted_at=j.get("published_on") or j.get("created_at"),
                employment_type=j.get("employment_type"),
                workplace="remote" if j.get("telecommuting") else None,
                department=j.get("department"))

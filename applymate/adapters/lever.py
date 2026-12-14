"""Lever postings API: https://api.lever.co/v0/postings/{company}?mode=json (EU: api.eu.lever.co)"""
from __future__ import annotations

from ..models import RawJob
from .base import Adapter


class LeverAdapter(Adapter):
    name = "lever"
    required = ("token",)

    def _url(self, board):
        host = "api.eu.lever.co" if board.get("region") == "eu" else "api.lever.co"
        return f"https://{host}/v0/postings/{board['token']}"

    def fetch(self, ctx, company, board):
        self.check_config(board)
        data = ctx.http.get_json(self._url(board), params={"mode": "json"}, conditional=True)
        for j in data if isinstance(data, list) else []:
            yield self.parse(j, company, board)

    def parse(self, j: dict, company: dict, board: dict) -> RawJob:
        cats = j.get("categories") or {}
        locs = list(cats.get("allLocations") or [])
        if cats.get("location") and cats["location"] not in locs:
            locs.insert(0, cats["location"])
        parts = [j.get("description") or ""]
        for lst in j.get("lists") or []:
            parts.append(f"<h3>{lst.get('text', '')}</h3><ul>{lst.get('content', '')}</ul>")
        parts.append(j.get("additional") or "")
        pay = None
        sr = j.get("salaryRange")
        if sr and (sr.get("min") or sr.get("max")):
            interval = (sr.get("interval") or "").lower()
            period = "hour" if "hour" in interval else "year" if "year" in interval else \
                "month" if "month" in interval else None
            pay = {"min": sr.get("min"), "max": sr.get("max"), "period": period,
                   "currency": sr.get("currency")}
        return RawJob(
            source=self.name, company=company["name"], board_key=self.board_key(company, board),
            external_id=str(j["id"]), title=(j.get("text") or "").strip(),
            url=j.get("hostedUrl") or j.get("applyUrl") or "", locations=locs,
            country=j.get("country"), description_html="\n".join(parts),
            posted_at=j.get("createdAt"), employment_type=cats.get("commitment"),
            workplace=j.get("workplaceType"), pay=pay, department=cats.get("department") or cats.get("team"),
        )

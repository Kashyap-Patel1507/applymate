"""Helpers for HTML career sites: schema.org JobPosting (JSON-LD) extraction and link harvesting."""
from __future__ import annotations

import html as htmlmod
import json
import re
from urllib.parse import urljoin

LD_RE = re.compile(r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
                   re.S | re.I)


def _iter_nodes(obj):
    if isinstance(obj, list):
        for x in obj:
            yield from _iter_nodes(x)
    elif isinstance(obj, dict):
        yield obj
        if "@graph" in obj:
            yield from _iter_nodes(obj["@graph"])


def extract_jobpostings(page_html: str) -> list[dict]:
    out = []
    for m in LD_RE.finditer(page_html or ""):
        raw = m.group(1).strip()
        try:
            data = json.loads(raw)
        except ValueError:
            try:
                data = json.loads(htmlmod.unescape(raw))
            except ValueError:
                continue
        for node in _iter_nodes(data):
            t = node.get("@type")
            if t == "JobPosting" or (isinstance(t, list) and "JobPosting" in t):
                out.append(node)
    return out


def jobposting_locations(jp: dict) -> tuple[list[str], str | None]:
    locs, country = [], None
    jl = jp.get("jobLocation") or []
    if isinstance(jl, dict):
        jl = [jl]
    for loc in jl:
        addr = (loc or {}).get("address") or {}
        if isinstance(addr, str):
            locs.append(addr)
            continue
        c = addr.get("addressCountry")
        if isinstance(c, dict):
            c = c.get("name")
        country = country or c
        parts = [addr.get("addressLocality"), addr.get("addressRegion"), c]
        s = ", ".join(p for p in parts if p)
        if s:
            locs.append(s)
    if jp.get("jobLocationType") == "TELECOMMUTE":
        req = jp.get("applicantLocationRequirements") or {}
        if isinstance(req, list):
            req = req[0] if req else {}
        name = req.get("name") if isinstance(req, dict) else None
        locs.append(f"Remote - {name}" if name else "Remote")
        country = country or name
    return locs, country


def jobposting_pay(jp: dict) -> dict | None:
    bs = jp.get("baseSalary")
    if not isinstance(bs, dict):
        return None
    val = bs.get("value") or {}
    if not isinstance(val, dict):
        val = {"value": val}
    unit = (val.get("unitText") or "").upper()
    period = {"HOUR": "hour", "YEAR": "year", "MONTH": "month", "WEEK": "week",
              "DAY": "day"}.get(unit)
    lo = val.get("minValue") or val.get("value")
    hi = val.get("maxValue") or val.get("value")
    if lo is None and hi is None:
        return None
    try:
        return {"min": float(lo) if lo is not None else None,
                "max": float(hi) if hi is not None else None,
                "period": period, "currency": bs.get("currency")}
    except (TypeError, ValueError):
        return None


def harvest_links(page_html: str, base_url: str, pattern: str) -> list[str]:
    rx = re.compile(pattern)
    out, seen = [], set()
    for m in re.finditer(r'href=["\']([^"\']+)["\']', page_html or "", re.I):
        href = htmlmod.unescape(m.group(1))
        if rx.search(href):
            u = urljoin(base_url, href)
            if u not in seen:
                seen.add(u)
                out.append(u)
    return out


def text_of(fragment: str) -> str:
    return re.sub(r"\s+", " ", htmlmod.unescape(re.sub(r"<[^>]+>", " ", fragment or ""))).strip()

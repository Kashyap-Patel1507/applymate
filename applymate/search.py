"""Default (profile-ranked) and custom search over the local DB, with or without a profile."""
from __future__ import annotations

import copy
from dataclasses import asdict, dataclass, field, fields as dc_fields
from datetime import date, datetime, timedelta, timezone

from .db import DB
from .matching import ProfileMatcher
from .profiles import Profile
from .store import read_jd
from .util import norm, today


# Broad industries shown in the filter. Each groups detailed fields from fields.yaml; the
# detailed field still drives matching and is shown on the job. A filter value may be either
# an industry id below or a single field id (older links / saved searches).
INDUSTRIES: dict[str, tuple[str, tuple[str, ...]]] = {
    "tech": ("Tech & Data", ("software", "data-analytics", "ai-ml", "cybersecurity")),
    "engineering-science": ("Engineering & Science", ("engineering", "science-research")),
    "business-finance": ("Business, Finance & Legal", ("finance-accounting", "banking-insurance",
                                                        "administration-office", "human-resources", "legal")),
    "sales-marketing": ("Sales, Marketing & Design", ("sales-bizdev", "marketing-communications", "design-creative")),
    "healthcare": ("Healthcare", ("healthcare-nursing", "allied-health-pharmacy")),
    "public-education": ("Education, Government & Non-profit", ("education-childcare", "government-public-service",
                                                                 "social-services-nonprofit")),
    "trades": ("Trades, Construction & Manufacturing", ("skilled-trades", "construction", "manufacturing-production")),
    "service": ("Retail, Hospitality & Customer Service", ("retail", "hospitality-food", "customer-service")),
    "logistics": ("Logistics & Transportation", ("logistics-warehouse-transport",)),
    "other": ("Other", ("other",)),
}


def fields_for(value: str) -> list[str]:
    """Industry id -> its detailed fields; a detailed field id -> itself."""
    if value in INDUSTRIES:
        return list(INDUSTRIES[value][1])
    return [value] if value else []


@dataclass
class SearchParams:
    keywords: str = ""             # title / keywords
    skills: list[str] = field(default_factory=list)
    company: str = ""
    field: str = ""
    job_type: str = ""
    seniority: str = ""
    location: str = ""             # city, province code/name, or "remote"
    work_mode: str = ""
    min_pay: float | None = None   # annual or hourly (<300 = hourly)
    licence: str = ""              # show jobs that ask for a licence I have
    term: str = ""                 # e.g. "May 2027"
    term_length: int | None = None
    grad_only: bool = False
    min_score: float | None = None
    posted_within_days: int | None = None
    deadline_before: str = ""      # YYYY-MM-DD
    include_flagged: bool = True
    include_dropped: bool = False
    status: str = ""               # tracker status filter
    limit: int = 200

    @classmethod
    def from_dict(cls, d: dict) -> "SearchParams":
        names = {f.name for f in dc_fields(cls)}
        clean = {}
        for k, v in (d or {}).items():
            if k not in names or v in (None, "", []):
                continue
            if k == "skills" and isinstance(v, str):
                v = [s.strip() for s in v.split(",") if s.strip()]
            if k in ("min_pay", "min_score") and v != "":
                v = float(v)
            if k in ("term_length", "posted_within_days", "limit") and v != "":
                v = int(v)
            if k in ("grad_only", "include_flagged", "include_dropped") and isinstance(v, str):
                v = v.lower() in ("1", "true", "on", "yes")
            clean[k] = v
        return cls(**clean)

    def is_blank(self) -> bool:
        base = SearchParams()
        return all(getattr(self, f.name) == getattr(base, f.name) for f in dc_fields(self)
                   if f.name not in ("limit", "include_flagged", "include_dropped"))

    def to_dict(self) -> dict:
        return {k: v for k, v in asdict(self).items() if v not in (None, "", [], False) or k == "grad_only"}


_COUNTRYWIDE = {"canada", "ca", "anywhere", "anywhere in canada", "all", "any", "everywhere"}


def _loc_kind(loc: str) -> tuple[str, str]:
    """('any'|'remote'|'province'|'city', value) for a typed location."""
    from .classify import PROV_LOOKUP
    t = norm(loc)
    if not t or t in _COUNTRYWIDE:
        return "any", ""
    if t == "remote":
        return "remote", ""
    if t in PROV_LOOKUP:
        return "province", PROV_LOOKUP[t]
    return "city", loc.strip()


def _overlay_profile(profile: Profile, p: SearchParams) -> Profile:
    """Blank fields fall back to the profile; filled ones override it for this search."""
    q = copy.deepcopy(profile)
    d = q.data
    if p.keywords:
        d["target_titles"] = [p.keywords] + list(d.get("target_titles") or [])
    if p.skills:
        d["skills"] = list(p.skills) + list(d.get("skills") or [])
    if p.field:
        d["fields"] = fields_for(p.field)
    if p.job_type:
        d["job_types"] = [p.job_type]
    if p.seniority:
        d["seniority"] = [p.seniority]
    if p.work_mode:
        d["work_mode"] = [p.work_mode]
    if p.location:
        kind, val = _loc_kind(p.location)
        if kind == "remote":
            d["work_mode"] = ["remote"]
        elif kind in ("any", "province"):        # the SQL filter already limits to the province
            d["anywhere_in_canada"] = True
        else:
            d["preferred_locations"] = [val]
            d["anywhere_in_canada"] = False
    if p.min_pay:
        d["min_pay"] = {"amount": p.min_pay, "period": "hour" if p.min_pay < 300 else "year"}
    if p.term:
        d["student_info"] = {**(d.get("student_info") or {}), "eligible_terms": [p.term]}
    if p.term_length:
        d["student_info"] = {**(d.get("student_info") or {}), "accepted_lengths": [p.term_length]}
    return q


# A "posted" date later than the day the job was last seen can't be right.
POSTED_KNOWN = "(j.posted_at IS NOT NULL AND j.posted_at <= date(substr(j.last_seen,1,10),'+1 day'))"


# Reposted: the employer moved the posting date to after we first saw the job, or replaced the listing
# with a new one. A new listing beside one that is still up is a second opening, not a repost.
_NEXT_DAY = "date(substr(j.first_seen,1,10),'+1 day')"
# Restamped: the posting itself names an earlier date than the one the career site sends out.
RESTAMPED = "(j.first_posted IS NOT NULL AND j.posted_at IS NOT NULL AND j.first_posted <= date(j.posted_at,'-2 days'))"
REPOSTED = (f"({RESTAMPED} OR {POSTED_KNOWN} AND j.posted_at > {_NEXT_DAY} AND NOT ("
            "EXISTS (SELECT 1 FROM job_sources s WHERE s.job_id=j.id AND s.is_employer_ats=1 AND s.active=1"
            f" AND s.first_seen >= {_NEXT_DAY}) AND "
            "EXISTS (SELECT 1 FROM job_sources s WHERE s.job_id=j.id AND s.is_employer_ats=1 AND s.active=1"
            f" AND s.first_seen < {_NEXT_DAY})))")


def restamped(j: dict) -> bool:
    """Same rule as RESTAMPED, for a loaded row."""
    a, b = j.get("first_posted"), j.get("posted_at")
    return bool(a and b and a <= (date.fromisoformat(b[:10]) - timedelta(days=2)).isoformat())


def posted_when(j: dict) -> tuple[bool, str]:
    """(is it a real posting date?, ISO time or date); falls back to when the job was first seen."""
    if restamped(j) or (j.get("first_posted") and not j.get("posted_at")):
        return True, j["first_posted"]
    if j.get("posted_ts"):
        return True, j["posted_ts"]
    d, seen = j.get("posted_at"), (j.get("last_seen") or "")[:10]
    if d and (not seen or d <= (date.fromisoformat(seen) + timedelta(days=1)).isoformat()):
        return True, d
    return False, j.get("first_seen") or ""


def _sql_filter(p: SearchParams) -> tuple[str, list]:
    where, args = ["j.status='open'"], []
    if p.company:
        where.append("(j.company LIKE ? OR j.company_key LIKE ?)")
        args += [f"%{p.company}%", f"%{norm(p.company).replace(' ', '-')}%"]
    if p.field:
        fl = fields_for(p.field)
        where.append(f"j.field IN ({','.join('?' * len(fl))})")
        args += fl
    if p.job_type:
        where.append("j.job_type=?")
        args.append(p.job_type)
    if p.seniority:
        where.append("j.seniority=?")
        args.append(p.seniority)
    if p.work_mode:
        where.append("j.work_mode=?")
        args.append(p.work_mode)
    kind, val = _loc_kind(p.location) if p.location else ("any", "")
    if kind == "remote":
        where.append("j.work_mode='remote'")
    elif kind == "province":
        where.append("j.province=?")
        args.append(val)
    elif kind == "city":
        where.append("(j.city LIKE ? OR j.province=? OR j.location_raw LIKE ?)")
        args += [f"%{val.split(',')[0]}%", val.upper()[:2] if len(val) <= 3 else "--", f"%{val}%"]
    if p.licence:
        where.append("j.credentials_json LIKE ?")
        args.append(f"%{p.licence}%")
    if p.grad_only:
        where.append("(j.grad_eligibility='grad_ok' OR (j.job_type NOT IN ('co-op','internship')))")
    if p.posted_within_days:
        days = timedelta(days=p.posted_within_days)
        cut = (datetime.now(timezone.utc) - days).replace(microsecond=0).isoformat()
        day = (today() - days).isoformat()
        # the original date, else the exact time, else the posting date; a job without any date is left out,
        # because being new to ApplyMate doesn't make it a new posting
        where.append(f"CASE WHEN {RESTAMPED} OR (j.posted_at IS NULL AND j.first_posted IS NOT NULL)"
                     f" THEN j.first_posted >= ? WHEN j.posted_ts IS NOT NULL THEN j.posted_ts >= ?"
                     f" WHEN {POSTED_KNOWN} THEN j.posted_at >= ? ELSE 0 END")
        args += [day, cut, day]
    if p.deadline_before:
        where.append("(j.deadline IS NOT NULL AND j.deadline <= ?)")
        args.append(p.deadline_before)
    if p.keywords:
        terms = [t for t in norm(p.keywords).split() if len(t) > 1]
        for t in terms:
            where.append("(lower(j.title) LIKE ? OR lower(j.keywords_json) LIKE ? OR lower(j.company) LIKE ?)")
            args += [f"%{t}%"] * 3
    return " AND ".join(where), args


def search(db: DB, settings, profile: Profile | None, params: SearchParams | None = None) -> list[dict]:
    p = params or SearchParams()
    if profile is not None and p.is_blank() and not p.include_dropped:
        return default_list(db, profile, p)
    where, args = _sql_filter(p)
    if profile is not None:
        sql = (f"SELECT j.*, {REPOSTED} AS reposted, a.status AS app_status FROM jobs j LEFT JOIN applications a"
               f" ON a.job_id=j.id AND a.profile_id=? WHERE {where}")
        rows = db.q(sql, [profile.id, *args])
        matcher = ProfileMatcher(_overlay_profile(profile, p), settings)
    else:
        rows = db.q(f"SELECT j.*, {REPOSTED} AS reposted, NULL AS app_status FROM jobs j WHERE {where}", args)
        terms = [p.keywords] if p.keywords else []
        matcher = ProfileMatcher(None, settings, keyword_mode_terms=terms + list(p.skills))
        if p.location and _loc_kind(p.location)[0] == "city":
            matcher.prefs = [p.location]
    out = []
    for j in rows:
        if p.status and (j.get("app_status") or "new") != p.status:
            continue
        res = matcher.evaluate(j, read_jd(j))
        if not res.kept and not p.include_dropped:
            continue
        if res.flagged and not p.include_flagged:
            continue
        if p.min_score is not None and res.score < p.min_score:
            continue
        j.update(score=res.score, matched=res.matched, missing=res.missing, flagged=res.flagged,
                 flag_reasons=res.flag_reasons, drop_reason=res.drop_reason, breakdown=res.breakdown)
        out.append(j)
    out.sort(key=lambda r: (-r["score"], _neg_date(r)))
    return out[: p.limit]


def _neg_date(r: dict) -> str:
    known, when = posted_when(r)
    d = when[:10] if known and when else "0000-00-00"
    return "".join(chr(255 - ord(c)) for c in d)


def default_list(db: DB, profile: Profile, p: SearchParams | None = None, flagged: bool | None = None) -> list[dict]:
    p = p or SearchParams()
    where = ["pj.profile_id=?", "pj.kept=1", "j.status='open'"]
    args: list = [profile.id]
    if flagged is True:
        where.append("pj.flagged=1")
    elif flagged is False or not p.include_flagged:
        where.append("pj.flagged=0")
    if p.min_score is not None:
        where.append("pj.score>=?")
        args.append(p.min_score)
    if p.status:
        where.append("COALESCE(a.status,'new')=?")
        args.append(p.status)
    sql = (f"SELECT j.*, {REPOSTED} AS reposted, pj.score, pj.matched_json, pj.missing_json, pj.flagged, pj.flag_reasons_json,"
           " pj.breakdown_json, a.status AS app_status FROM jobs j"
           " JOIN profile_jobs pj ON pj.job_id=j.id"
           " LEFT JOIN applications a ON a.job_id=j.id AND a.profile_id=pj.profile_id"
           f" WHERE {' AND '.join(where)}"
           " ORDER BY pj.score DESC, COALESCE(j.posted_at, substr(j.first_seen,1,10)) DESC LIMIT ?")
    return db.q(sql, [*args, p.limit])

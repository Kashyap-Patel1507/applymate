"""Default (profile-ranked) and custom search over the local DB, with or without a profile."""
from __future__ import annotations

import copy
import re
from dataclasses import asdict, dataclass, field, fields as dc_fields, replace
from datetime import date, datetime, timedelta, timezone

from .config import current_fields
from .db import DB
from .classify import _CODES, annualize, canonical_credentials
from .world import CURRENCY, STATE_LOOKUP, US_STATES, cities, country_name, find_city, places_of, read_place
from .matching import ProfileMatcher, _pay_floor, parse_term
from .profiles import JOB_TYPES, SENIORITIES, WORK_MODES, Profile
from .store import read_jd, shown
from .util import contains_phrase, norm, today


# Broad industries shown in the filter. Each groups detailed fields from fields.yaml; the
# detailed field still drives matching and is shown on the job. A filter value may be either
# an industry id below or a single field id (older links / saved searches).
INDUSTRIES: dict[str, tuple[str, tuple[str, ...]]] = {
    "tech": ("Tech & Data", ("software", "data-analytics", "ai-ml", "cybersecurity")),
    "engineering-science": ("Engineering & Science", ("mechanical-engineering", "electrical-engineering", "civil-engineering",
                                                      "chemical-engineering", "aerospace-aviation", "general-engineering",
                                                      "science-research")),
    "automotive-industry": ("Automotive", ("automotive",)),
    "banking-finance": ("Banking, Finance & Insurance", ("banking", "investments-capital-markets", "insurance",
                                                          "finance-accounting")),
    "business-office": ("Business, Office & Legal", ("administration-office", "project-management", "human-resources", "legal",
                                                     "real-estate-property")),
    "sales-marketing": ("Sales, Marketing & Design", ("sales-bizdev", "marketing-communications", "design-creative")),
    "healthcare": ("Healthcare", ("healthcare-nursing", "allied-health-pharmacy")),
    "public-education": ("Education, Government & Community", ("education-childcare", "government-public-service",
                                                               "security-emergency", "social-services-nonprofit")),
    "trades": ("Trades, Construction & Manufacturing", ("skilled-trades", "construction", "manufacturing-production",
                                                        "cleaning-maintenance")),
    "energy-environment": ("Energy, Mining & Environment", ("energy-mining", "agriculture-environment")),
    "service": ("Retail, Hospitality & Customer Service", ("retail", "hospitality-food", "customer-service")),
    "logistics": ("Logistics & Transportation", ("logistics-warehouse-transport",)),
    "other": ("Other", ("other",)),
}


def fields_for(value: str) -> list[str]:
    """Industry id -> its detailed fields; a detailed field id -> itself."""
    if value == "business-finance":                      # an industry that was split in two
        return fields_for("banking-finance") + fields_for("business-office")
    if value in INDUSTRIES:
        return list(INDUSTRIES[value][1])
    return current_fields([value]) if value else []


# The smallest and largest value that makes sense, and whether it is a whole number.
_RANGE = {"min_pay": (0.01, 10_000_000, False), "min_score": (0, 100, False), "term_length": (1, 36, True),
          "posted_within_days": (1, 3650, True), "limit": (1, 10_000_000, True)}
MONEY = tuple(c for c in _CODES.split("|") if c not in ("CDN", "RMB"))
_ONE_OF = {"seniority": SENIORITIES, "job_type": JOB_TYPES, "work_mode": WORK_MODES}


def _is_date(v) -> bool:
    try:
        return bool(date.fromisoformat(str(v)))
    except ValueError:
        return False


@dataclass
class SearchParams:
    keywords: str = ""             # title / keywords
    skills: list[str] = field(default_factory=list)
    company: str = ""
    field: str = ""
    job_type: str = ""
    seniority: str = ""
    location: str = ""             # city, state or province, country, or "remote"
    country: str = ""
    work_mode: str = ""
    min_pay: float | None = None   # annual or hourly (<300 = hourly)
    currency: str = ""             # of min_pay; empty: the currency of the country searched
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
        """Values come from web addresses and saved searches: one that makes no sense is left out, never an error."""
        names = {f.name for f in dc_fields(cls)}
        clean = {}
        for k, v in (d or {}).items():
            if k not in names or v in (None, "", []):
                continue
            if k == "skills" and isinstance(v, str):
                v = [s.strip() for s in v.split(",") if s.strip()]
            if k in _RANGE:
                try:
                    v = float(v)
                except (TypeError, ValueError):
                    continue
                low, high, whole = _RANGE[k]
                if not low <= v <= high:                                # also drops "nan"
                    continue
                v = int(v) if whole else v
            if k in _ONE_OF and v not in _ONE_OF[k] or k == "deadline_before" and not _is_date(v):
                continue
            if k == "country":
                v = country_name(str(v))
            if k == "currency":
                v = str(v).upper() if str(v).upper() in MONEY else None
            if not v and k in ("country", "currency"):
                continue
            if k in ("grad_only", "include_flagged", "include_dropped") and isinstance(v, str):
                v = v.lower() in ("1", "true", "on", "yes")
            clean[k] = v
        return cls(**clean)

    def is_blank(self) -> bool:
        base = SearchParams()
        return all(getattr(self, f.name) == getattr(base, f.name) for f in dc_fields(self)
                   if f.name not in ("limit", "include_flagged", "include_dropped", "currency"))

    def to_dict(self) -> dict:
        return {k: v for k, v in asdict(self).items() if v not in (None, "", [], False) or k == "grad_only"}


# Words employers use for the same thing. Typing one finds the others too.
SAME = [{"developer", "engineer", "programmer"}, {"analyst", "analytics", "analysis"}, {"nurse", "nursing", "rn", "rpn"},
        {"intern", "internship", "coop", "student", "stagiaire"}, {"cashier", "sales associate", "store associate"}, {"server", "waiter", "waitress"},
        {"driver", "driving"}, {"accountant", "accounting"}, {"cook", "chef"}, {"teacher", "teaching", "educator"},
        {"admin", "administrative", "administrator", "administration"}, {"cleaner", "janitor", "custodian", "housekeeping"},
        {"js", "javascript"}, {"ml", "machine learning"}, {"ai", "artificial intelligence"}, {"qa", "quality assurance"},
        {"bi", "business intelligence"}, {"hr", "human resources"}, {"ux", "user experience"}, {"psw", "personal support worker"}]
SHORT = {"swe": "software engineer", "sde": "software engineer", "frontend": "front end", "backend": "back end", "fullstack": "full stack"}
FILLER = {"job", "jobs", "role", "roles", "position", "positions", "work", "in", "at", "near", "for", "the", "a", "an", "and", "of", "or"}


def _words(text: str) -> str:
    """Normalised, with "co-op" as one word."""
    return re.sub(r"\bco op(s?)\b", r"coop\1", norm(text))


def keyword_groups(text: str) -> list[list[str]]:
    """Each typed word with the words that mean the same. A job must have one from every group."""
    t = _words(text)
    for a, b in SHORT.items():
        t = re.sub(rf"\b{a}\b", b, t)
    one = lambda w: w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w       # "nurses" is "nurse"
    return [sorted({w, one(w)}.union(*(s for s in SAME if w in s or one(w) in s))) for w in dict.fromkeys(t.split()) if w not in FILLER]


SEASONS = {"winter": ("01", "02"), "hiver": ("01", "02"), "spring": ("03", "04", "05"), "printemps": ("03", "04", "05"),
           "summer": ("05", "06", "07"), "ete": ("05", "06", "07"), "fall": ("08", "09", "10"), "autumn": ("08", "09", "10"), "automne": ("08", "09", "10")}


def meant(alts: list[str]):
    """Some words say what kind of job it is: "co-op", "summer", "2027". Then a job that is one counts too, whatever its title says.
    Returns (SQL for a rough cut, a test that takes the job and its title), or None for an ordinary word."""
    student = "(j.seniority='student' OR j.job_type IN ('co-op','internship'))"
    is_student = lambda j: j.get("seniority") == "student" or j.get("job_type") in ("co-op", "internship")
    if "intern" in alts:
        return student, lambda j, title: is_student(j)
    season = next((a for a in alts if a in SEASONS), None)
    year = next((a for a in alts if re.fullmatch(r"20[2-9]\d", a)), None)
    if not season and not year:
        return None

    def fits(j, title):
        if not is_student(j):
            return False
        named = [x for x in SEASONS if re.search(rf"(?<!\w){x}(?!\w)", title)] if season else re.findall(r"(?<!\w)20[2-9]\d(?!\w)", title)
        if named:                                                 # the title names another season or year
            return any(SEASONS[x] == SEASONS[season] for x in named) if season else year in named
        start = str(j.get("term_start") or "")                    # "2027-05"; a student job that doesn't say is kept, lower in the list
        return not start or (start[5:7] in SEASONS[season] if season else start[:4] == year)
    return student, fits


def _whole(alts: list[str]) -> re.Pattern:
    """Whole words only: "java" isn't "javascript" and "rn" isn't "intern"."""
    return re.compile(r"(?<!\w)(" + "|".join(re.escape(a) for a in alts) + r")(s|es)?(?!\w)")


def place_in(text: str) -> tuple[str, str]:
    """("data analyst", "toronto") from "data analyst in toronto"; the place is "" when none is named."""
    from .classify import PROV_LOOKUP
    from .geo import coords
    words = norm(text).split()
    for i in range(len(words) - 1, 0, -1):               # "nurse in new delhi": anywhere in the world, but only after in, at or near
        if words[i - 1] in ("in", "at", "near") and i > 1 and _loc_kind(" ".join(words[i:]))[0] in ("country", "province", "known"):
            return " ".join(words[: i - 1]), " ".join(words[i:])
    for n in (3, 2, 1):
        if len(words) > n:
            place = " ".join(words[-n:])
            if place == "remote" or coords(place) or len(place) > 3 and place in PROV_LOOKUP:
                rest = words[:-n]
                while rest and rest[-1] in FILLER:
                    rest.pop()
                if rest:
                    return " ".join(rest), place
    return text, ""


_ANYWHERE = {"anywhere", "all", "any", "everywhere", "worldwide", "world", "global"}


def _loc_kind(loc: str) -> tuple[str, str]:
    """('any'|'remote'|'country'|'province'|'known'|'city', value) for a typed location. `known`: a city on the world list."""
    from .classify import PROV_LOOKUP
    t = norm(loc)
    if not t or t in _ANYWHERE:
        return "any", ""
    t = t.removeprefix("anywhere in ")
    away = re.sub(r"^(remote|work from home)\b( in)?\s*|\s*\bremote$", "", t)
    if away != t:
        return "remote", country_name(away) or ""
    if t != "georgia" and country_name(t, codes=t == "ca"):
        return "country", country_name(t)
    t = t.removesuffix(" canada")
    if t in PROV_LOOKUP:
        return "province", PROV_LOOKUP[t]
    if t in STATE_LOOKUP and t not in ("new york", "washington"):       # those two are cities first
        return "province", STATE_LOOKUP[t]
    if len(t) == 2 and loc.strip().isupper() and t.upper() in US_STATES:
        return "province", t.upper()
    return "known" if find_city([loc.split(",")[0].strip()]) else "city", loc.strip()


_TORONTO = {"toronto", "etobicoke", "scarborough", "north york"}
_AREAS = {"toronto": _TORONTO, **dict.fromkeys(("gta", "greater toronto area", "greater toronto"), _TORONTO | {
    "mississauga", "brampton", "markham", "vaughan", "concord", "richmond hill", "oakville", "burlington", "milton", "ajax", "pickering",
    "whitby", "oshawa", "newmarket", "aurora", "caledon", "bolton", "stouffville", "georgetown"})}


def _city_test(typed: str):
    """Does a job have a place in the typed city? "Montréal" is "Montreal", "Bombay" is "Mumbai", "York" isn't "North York" or
    "New York", "London, UK" isn't London, Ontario, and every place a posting lists counts, not only the first."""
    from .classify import CITIES, CITY_NAMES, PROV_LOOKUP
    words, code, land = norm(typed).split(), None, None
    for n in (4, 3, 2, 1):
        end = " ".join(words[-n:])
        if len(words) <= n:
            continue
        if country_name(end, codes=False) and not (land or end == "georgia"):
            words, land = words[:-n], country_name(end)
        if " ".join(words[-n:]) in PROV_LOOKUP and len(words) > n and land in (None, "Canada"):
            words, code, land = words[:-n], PROV_LOOKUP[" ".join(words[-n:])], "Canada"
            break
    if not code and ("," in typed or land == "United States" or re.search(r"\s[A-Z]{2}$", typed.strip())):
        c, st, ld = read_place(typed)
        if ld and (st or ld != land):
            code, land = (st if ld == "United States" else None), ld
            words = norm(c or typed.split(",")[0]).split()
    city = " ".join(words)
    city = CITY_NAMES.get(city, city)
    known = [norm(c.name) for c in cities(city)[:1]]
    wanted = {"new york" if w == "new york city" else w for w in (_AREAS.get(city, {city}) if land in (None, "Canada") else {city}) | set(known)}
    started = len(city) >= 3 and city not in CITIES and city not in _AREAS and not known        # "vanc": still typing

    def fits(region, country) -> bool:
        return (not code or region in (None, code)) and (not land or country in (None, land))

    def test(j: dict) -> bool:
        places = places_of(j)
        if any(c and fits(region, country) and (c in wanted or started and c.startswith(city)) for c, region, country in places):
            return True
        if city in ("new york", "washington") and not code and any(region == STATE_LOOKUP[city] for _c, region, _l in places):
            return True
        if any(c for c, _r, _l in places):
            return False
        raw = f" {norm(j.get('location_raw'))} "                                       # a place that couldn't be read
        return fits(places[0][1], places[0][2]) and any(f" {w} " in raw for w in wanted)
    return test


def refine(rows: list[dict], p: SearchParams) -> list[dict]:
    """The filters that need more than a plain comparison. Every list goes through here, so a filter means the same everywhere.
    A filter keeps only jobs that are known to pass it: a job that doesn't state its pay doesn't pay "at least $30"."""
    tests = []
    kind, val = _loc_kind(p.location) if p.location else ("any", "")
    land = p.country or (val if kind in ("country", "remote") else "")
    if land:
        tests.append(lambda j: any(x[2] == land for x in places_of(j)))
    if kind == "province":
        tests.append(lambda j: any(x[1] == val for x in places_of(j)))
    elif kind in ("city", "known"):
        tests.append(_city_test(val))
    if p.min_pay:
        floor, money = _pay_floor(p.min_pay), pay_currency_of(p)
        tests.append(lambda j: (j.get("pay_currency") or "CAD") == money and yearly_pay(j) >= floor)
    if p.term or p.term_length:                            # work terms are for co-op students and interns
        tests.append(lambda j: j.get("job_type") in ("co-op", "internship"))
    if p.term:
        term = parse_term(p.term)
        tests.append(lambda j: bool(term) and j.get("term_start") in (None, term))
    if p.term_length:
        tests.append(lambda j: not j.get("term_lengths") or p.term_length in j["term_lengths"])
    if p.licence:
        ids = canonical_credentials([p.licence])
        typed = norm(p.licence)
        tests.append(lambda j: any(c.get("name") in ids or contains_phrase(norm(c.get("name")), typed)
                                   for c in j.get("credentials") or [] if isinstance(c, dict)))
    if p.company:                                          # "TD" is TD Bank, not every "Ltd"
        rx = re.compile(r"(?<!\w)" + re.escape(norm(p.company)))
        tests.append(lambda j: bool(rx.search(norm(j.get("company")))))
    return [j for j in rows if all(t(j) for t in tests)] if tests else rows


def pay_currency_of(p: SearchParams) -> str:
    """The currency "minimum pay" is in: the one picked, else that of the country searched, else Canadian dollars."""
    kind, val = _loc_kind(p.location) if p.location else ("any", "")
    land = p.country or (val if kind in ("country", "remote") else "United States" if kind == "province" and val in US_STATES else "")
    return p.currency or CURRENCY.get(land, "CAD")


# Rough worth of one unit in US dollars. Only orders a list by pay across currencies; no amount shown or filtered uses it.
_WORTH = {"USD": 1, "CAD": .72, "EUR": 1.08, "GBP": 1.27, "AUD": .65, "NZD": .6, "SGD": .75, "HKD": .128, "CHF": 1.13, "JPY": .0067, "CNY": .14, "INR": .012,
          "KRW": .00073, "TWD": .031, "SEK": .095, "NOK": .093, "DKK": .145, "PLN": .25, "CZK": .043, "HUF": .0027, "RON": .22, "ILS": .27, "AED": .272,
          "SAR": .267, "QAR": .275, "BRL": .18, "MXN": .055, "ZAR": .054, "TRY": .03, "PHP": .0175, "MYR": .22, "THB": .028, "IDR": .000063, "VND": .00004}


def pay_rank(j: dict) -> float:
    return yearly_pay(j) * _WORTH.get(j.get("pay_currency") or "CAD", 0)


def yearly_pay(j: dict) -> float:
    """The most a job pays, per year, so hourly and yearly pay can be compared. 0 when it isn't stated."""
    return annualize(j.get("pay_max") or j.get("pay_min"), j.get("pay_period")) or 0.0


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
        d["countries"] = []                      # refine() limits to the place that was typed
        if kind == "remote":
            d["work_mode"] = ["remote"]
            d["anywhere_in_canada"] = True
        elif kind in ("any", "province", "country"):        # the SQL filter already limits to the province
            d["anywhere_in_canada"] = True
        else:                                    # refine() limits to the city, with every place a posting lists
            d["preferred_locations"] = [val]
            d["anywhere_in_canada"] = True
    if p.country:
        d["countries"], d["anywhere_in_canada"] = [p.country], True
    if p.min_pay:
        d["min_pay"] = {"currency": pay_currency_of(p), "amount": p.min_pay, "period": "hour" if p.min_pay < 300 else "year"}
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


def latest_when(j: dict) -> tuple[bool, str]:
    """The newest date of the posting: when it was last reposted, else when it was posted."""
    if restamped(j) and j["posted_at"] <= (j.get("last_seen") or "9999")[:10]:
        return True, j["posted_at"]
    return posted_when(j)


def _sql_filter(p: SearchParams, db: DB) -> tuple[str, list]:
    """What the database can compare by itself; refine() does the rest."""
    where, args = [shown("j.")], []
    if p.field:
        fl = fields_for(p.field)
        marks = ",".join("?" * len(fl))             # a job whose field the words didn't tell may have been placed by Claude
        where.append(f"(j.field IN ({marks}) OR COALESCE(j.field,'other')='other' AND EXISTS"
                     f" (SELECT 1 FROM ai_fit f WHERE f.title=j.title AND f.field IN ({marks})))")
        args += fl + fl
    if p.job_type:
        where.append("j.job_type=?")
        args.append(p.job_type)
    if p.seniority:
        where.append("j.seniority=?")
        args.append(p.seniority)
    if p.work_mode:
        where.append("j.work_mode=?")
        args.append(p.work_mode)
    if p.location and _loc_kind(p.location)[0] == "remote":
        where.append("j.work_mode='remote'")
    kind, val = _loc_kind(p.location) if p.location else ("any", "")
    land = p.country or (val if kind in ("country", "remote") else "")
    if land:                                             # a rough cut; refine() reads every place
        where.append("(j.country=? OR j.locations_json LIKE ? OR j.locations_json LIKE '%, __\"%')")
        args += [land, f"%{land}%"]
    if p.grad_only:
        where.append("(j.grad_eligibility='grad_ok' OR (j.job_type NOT IN ('co-op','internship')))")
    if p.posted_within_days:
        days = timedelta(days=p.posted_within_days)
        cut = (datetime.now(timezone.utc) - days).replace(microsecond=0).isoformat()
        day = (today() - days).isoformat()
        # the newest date the employer gives, so a reposted job counts as new again (its card says so, and "Hide reposts" takes
        # it out). A job without any date is left out, because being new to ApplyMate doesn't make it a new posting.
        where.append(f"CASE WHEN {POSTED_KNOWN} AND (j.posted_ts IS NULL OR {RESTAMPED}) THEN j.posted_at >= ?"
                     f" WHEN j.posted_ts IS NOT NULL THEN j.posted_ts >= ? ELSE COALESCE(j.first_posted,'') >= ? END")
        args += [day, cut, day]
    if p.deadline_before:
        where.append("(j.deadline IS NOT NULL AND j.deadline <= ?)")
        args.append(p.deadline_before)
    if p.keywords:
        from .ai_match import similar
        typed, named = [], []
        for alts in keyword_groups(p.keywords):       # a rough cut; _has_words then checks whole words
            likes = [f"%{x.replace(' ', '%')}%" for a in alts for x in ((a, "co%op") if a == "coop" else (a,))]
            kind = meant(alts)
            typed.append("(" + " OR ".join(["lower(j.title) LIKE ? OR lower(j.keywords_json) LIKE ? OR lower(j.company) LIKE ?"] * len(likes)
                                           + ([kind[0]] if kind else [])) + ")")
            args += [x for like in likes for x in [like] * 3]
        for t in similar(db, p.keywords) or [] if typed else []:
            ws = [w for w in t.split() if w not in FILLER]
            if ws:                                    # "_" where a letter may carry an accent: "donnees" is "données"
                named.append("(" + " AND ".join(["j.title LIKE ?"] * len(ws)) + ")")
                args += ["%" + re.sub("[aeiouc]", "_", w) + "%" for w in ws]
        if typed:
            where.append("(" + " OR ".join([" AND ".join(typed), *named]) + ")")
    return " AND ".join(where), args


def _has_words(rows: list[dict], p: SearchParams, db: DB) -> list[dict]:
    groups = keyword_groups(p.keywords) if p.keywords else []
    tests, kinds = [_whole(alts) for alts in groups], [(meant(alts) or (None, None))[1] for alts in groups]
    if not tests:
        return rows
    from .ai_match import similar
    alike = [[re.compile(rf"(?<!\w){re.escape(w)}(?!\w)") for w in _words(t).split() if w not in FILLER] for t in similar(db, p.keywords) or []]
    alike = [ws for ws in alike if ws]
    out = []
    for j in rows:
        title = _words(j["title"])
        text = " | ".join([title, _words(j["company"]), *(_words(k.get("term")) for k in j.get("keywords") or [] if isinstance(k, dict))])
        if all(t.search(text) or k and k(j, title) for t, k in zip(tests, kinds)):
            j["in_title"] = all(t.search(title) for t in tests)
            out.append(j)
        elif any(all(w.search(title) for w in ws) for ws in alike):      # another name for the same work
            j["in_title"], j["alike"] = False, True
            out.append(j)
    return out


def _with_place(p: SearchParams) -> SearchParams:
    if p.keywords and not p.location:
        words, place = place_in(p.keywords)
        if place:
            return replace(p, keywords=words, location=place)
    return p


# What a list needs to filter and sort. A page then loads the rest for the 20 jobs it shows, with fill().
_LIST = ("id company title location_raw city province country locations_json work_mode job_type seniority field term_start term_lengths_json"
         " posted_at posted_ts first_posted first_seen last_seen deadline pay_min pay_max pay_period pay_currency status").split()


def _columns(p: SearchParams, light: bool) -> str:
    if not light:
        return "j.*"
    more = (["keywords_json"] if p.keywords else []) + (["credentials_json"] if p.licence else [])
    return ", ".join("j." + c for c in _LIST + more)


def fill(db: DB, rows: list[dict]) -> list[dict]:
    """The remaining details of a page of jobs."""
    if rows:
        full = {r["id"]: r for r in db.q(f"SELECT * FROM jobs WHERE id IN ({','.join('?' * len(rows))})", [r["id"] for r in rows])}
        for r in rows:
            r.update({k: v for k, v in full.get(r["id"], {}).items() if k not in r})
    return rows


def stored_list(db: DB, profile: Profile, p: SearchParams, closed_too: bool = False, light: bool = False) -> list[dict]:
    """Every open job with the score saved for this person. Reads no descriptions, so it is quick for the whole list.
    `closed_too`: a job someone applied to or saved stays on their list after the employer takes it down."""
    p = _with_place(p)
    where, args = _sql_filter(p, db)
    if closed_too:
        where = where.replace(shown("j."), f"({shown('j.')} OR a.job_id IS NOT NULL OR m.liked=1)", 1)
    if p.min_score is not None:
        where += " AND pj.score>=?"
        args.append(p.min_score)
    if p.status:
        where += " AND COALESCE(a.status,'new')=?"
        args.append(p.status)
    rows = db.q(f"SELECT {_columns(p, light)}, {REPOSTED} AS reposted, pj.score, pj.matched_json, pj.missing_json, COALESCE(pj.flagged,0) AS flagged,"
                " pj.flag_reasons_json, pj.breakdown_json, pj.drop_reason, a.status AS app_status FROM jobs j"
                " LEFT JOIN profile_jobs pj ON pj.job_id=j.id AND pj.profile_id=?"
                " LEFT JOIN applications a ON a.job_id=j.id AND a.profile_id=?"
                f" LEFT JOIN job_marks m ON m.job_id=j.id AND m.profile_id=? WHERE {where}"
                " ORDER BY COALESCE(pj.score,0) DESC", [profile.id, profile.id, profile.id, *args])
    return refine(_has_words(rows, p, db), p)[: p.limit]


def search(db: DB, settings, profile: Profile | None, params: SearchParams | None = None, light: bool = False) -> list[dict]:
    p = _with_place(params or SearchParams())
    if profile is not None and p.is_blank() and not p.include_dropped:
        return default_list(db, profile, p)
    where, args = _sql_filter(p, db)
    if profile is not None:
        mine = [] if p.country or p.location else [c for c in profile.data.get("countries") or []]
        if mine:                                          # jobs in other countries can't match: don't read them all
            where += f" AND (j.country IN ({','.join('?' * len(mine))})" + " OR j.locations_json LIKE ?" * len(mine) + ")"
            args += [*mine, *(f"%{c}%" for c in mine)]
        sql = (f"SELECT j.*, {REPOSTED} AS reposted, a.status AS app_status FROM jobs j LEFT JOIN applications a"
               f" ON a.job_id=j.id AND a.profile_id=? WHERE {where}")
        rows = db.q(sql, [profile.id, *args])
        from .ai_match import fits
        known = fits(db, profile, settings)
        if p.keywords:                                    # they typed something else: a "no" for their profile says nothing about it
            known = {t: f for t, f in known.items() if f}
        matcher = ProfileMatcher(_overlay_profile(profile, p), settings, fits=known)
    else:
        scored = p.keywords or p.skills or p.min_score is not None
        rows = db.q(f"SELECT {_columns(p, light and not scored)}, {REPOSTED} AS reposted, NULL AS app_status FROM jobs j WHERE {where}", args)
        terms = [p.keywords] if p.keywords else []
        matcher = ProfileMatcher(None, settings, keyword_mode_terms=terms + list(p.skills))
    rows = refine(_has_words(rows, p, db), p)
    if profile is None and not (p.keywords or p.skills) and p.min_score is None:           # nothing to score by
        for j in rows:
            j.update(score=0, matched=[], missing=[], flagged=False, flag_reasons=[], drop_reason=None, breakdown={})
        return sorted(rows, key=_neg_date)[: p.limit]
    out = []
    for j in rows:
        if p.status and (j.get("app_status") or "new") != p.status:
            continue
        res = matcher.evaluate(j, read_jd(j))
        if p.keywords and res.drop_reason == "no keyword match" or j.get("alike") and (res.drop_reason or "").startswith("type/"):     # it matched by a word that means the same
            res.kept, res.drop_reason = True, None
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
    p = _with_place(p or SearchParams())
    sql_where, sql_args = _sql_filter(p, db)
    where = ["pj.profile_id=?", "pj.kept=1", sql_where]
    args: list = [profile.id, *sql_args]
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
           " ORDER BY pj.score DESC, COALESCE(j.posted_at, substr(j.first_seen,1,10)) DESC")
    return refine(_has_words(db.q(sql, args), p, db), p)[: p.limit]

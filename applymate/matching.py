"""Per-profile filtering and match scoring (0-100)."""
from __future__ import annotations

import json
import re
from datetime import datetime
from dataclasses import dataclass, field

from .classify import (SENIORITY_ORDER, TERM_RX, MONTH_NAMES, SEASONS, annualize,
                       canonical_credentials)
from .geo import distance_km
from .world import CURRENCY, country_name, places_of
from .keywords import Keyword, has_term, resume_terms, resume_text
from .profiles import Profile
from .util import MONTHS, contains_phrase, norm

TITLE_STOP = {"and", "of", "the", "a", "an", "to", "for", "in", "i", "ii", "iii", "iv", "sr",
              "jr", "senior", "junior", "intermediate", "lead", "co", "op", "coop", "intern",
              "internship", "student", "level", "full", "time", "part", "contract", "temporary",
              "remote", "hybrid", "new", "grad", "graduate", "summer", "fall", "winter"}

ELIGIBILITY_MAP: list[tuple[str, list[str]]] = [
    (r"citizen", ["citizenship_required"]),
    (r"\bpr\b|permanent resid", ["pr_required"]),
    (r"clearance|reliability", ["security_clearance"]),
    (r"french|bilingual", ["french_required"]),
    (r"vehicle|\bcar\b|driv", ["own_vehicle"]),
    (r"night|overnight|shift", ["shift_night"]),
    (r"sponsor|work permit|visa", ["no_sponsorship"]),
    (r"union", ["union"]),
    (r"return(ing)? to school|enrol", ["return_to_school"]),
    (r"bachelor|undergrad", ["bachelors_only"]),
    (r"graduat", ["graduating_by"]),
    (r"lift|physical", ["physical_demands"]),
]

DEFAULT_WEIGHTS = {"title": 25, "skills": 25, "field": 12, "job_type": 10, "seniority": 10,
                   "licences": 8, "location": 6, "pay": 4}


def _title_tokens(t: str) -> set[str]:
    return {w for w in norm(t).split() if w not in TITLE_STOP and len(w) > 1}


def title_similarity(job_title: str, targets: list[str]) -> tuple[float, str | None]:
    nj = norm(job_title)
    jt = _title_tokens(job_title)
    best, which = 0.0, None
    for t in targets or []:
        if contains_phrase(nj, t):
            return 1.0, t
        tt = _title_tokens(t)
        if not tt:
            continue
        s = len(tt & jt) / len(tt)
        if s > best:
            best, which = s, t
    return best, which


def parse_term(s: str) -> str | None:
    m = TERM_RX.search(s or "")
    if not m:
        return None
    w = m.group(1).lower()
    month = MONTH_NAMES.get(w) or SEASONS.get(w)
    return f"{int(m.group(2)):04d}-{month:02d}"


def _pay_floor(min_pay) -> float | None:
    if not min_pay:
        return None
    if isinstance(min_pay, (int, float)):
        return annualize(float(min_pay), "hour" if min_pay < 300 else "year")
    if isinstance(min_pay, dict) and min_pay.get("amount"):
        return annualize(float(min_pay["amount"]), min_pay.get("period") or "year")
    return None


def pay_floor_currency(data: dict) -> str:
    """The currency of the person's minimum pay: the one they chose, else that of the first country they picked."""
    pay = data.get("min_pay")
    chosen = pay.get("currency") if isinstance(pay, dict) else None
    first = next(iter(data.get("countries") or []), None)
    return chosen or CURRENCY.get(country_name(str(first)) or "", "CAD") if chosen or first else "CAD"


@dataclass
class MatchResult:
    kept: bool
    flagged: bool
    score: float
    drop_reason: str | None = None
    flag_reasons: list[dict] = field(default_factory=list)
    matched: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    breakdown: dict = field(default_factory=dict)


def _ym(v) -> int | None:
    """'2024-05' / 'May 2024' / 'present' -> months since year 0."""
    if v is None or v == "":
        return None
    t = str(v).strip().lower()
    if t in ("present", "current", "now", "ongoing"):
        d = datetime.now()
        return d.year * 12 + d.month
    m = re.match(r"(\d{4})-(\d{1,2})", t)
    if m:
        return int(m.group(1)) * 12 + int(m.group(2))
    m = re.match(r"([a-z]{3})[a-z]*\.?\s+(\d{4})", t)
    if m and m.group(1) in MONTHS:
        return int(m.group(2)) * 12 + MONTHS[m.group(1)]
    m = re.match(r"(\d{4})$", t)
    return int(m.group(1)) * 12 + 6 if m else None


def experience_years(master: dict) -> float:
    """Years of work experience from master_resume dates (overlaps merged; part-time counts half)."""
    spans = []
    for e in master.get("experience") or []:
        a, b = _ym(e.get("start")), _ym(e.get("end") or "present")
        if a and b and b >= a:
            spans.append((a, b, 0.5 if e.get("type") in ("part-time", "casual") else 1.0))
    months = 0.0
    covered: dict[int, float] = {}
    for a, b, w in spans:
        for m in range(a, b + 1):
            covered[m] = max(covered.get(m, 0.0), w)
    months = sum(covered.values())
    return round(months / 12.0, 1)


class ProfileMatcher:
    def __init__(self, profile: Profile | None, settings=None, keyword_mode_terms: list[str] | None = None,
                 fits: dict[str, int] | None = None):
        self.p = profile
        self.fits = fits or {}                   # title -> how well Claude says the work fits (ai_match.py)
        w = (settings.get("scoring", "weights", default=None) if settings else None) or DEFAULT_WEIGHTS
        self.weights = {**DEFAULT_WEIGHTS, **w}
        self.penalty = float(settings.get("scoring", "flag_penalty", default=15)) if settings else 15.0
        if profile is None:  # "search without a profile": keyword-only scoring
            self.targets = keyword_mode_terms or []
            self.skills = keyword_mode_terms or []
            self.held, self.elig_flags = set(), set()
            self.data = {}
        else:
            d = profile.data
            self.data = d
            master = profile.master_resume()
            self.targets = list(d.get("target_titles") or [])
            self.skills = list(dict.fromkeys((d.get("skills") or []) + resume_terms(master)))
            self.resume_text = resume_text(master)
            self.held = canonical_credentials(list(d.get("certifications_licences") or []) +
                                              [str(x) for x in resume_terms(master)])
            self.elig_flags = set()
            for item in d.get("work_eligibility_flags") or []:
                for rx, ids in ELIGIBILITY_MAP:
                    if re.search(rx, str(item), re.I):
                        self.elig_flags.update(ids)
        self.years = experience_years(profile.master_resume()) if profile else None
        ranks = [SENIORITY_ORDER.index(s.lower()) for s in self.data.get("seniority") or [] if s.lower() in SENIORITY_ORDER]
        self.top_rank = max(ranks) if ranks else None                     # the most senior level the person asked for
        starter = self.top_rank is not None and self.top_rank <= SENIORITY_ORDER.index("entry")
        if profile and not starter and not profile.master_resume().get("experience"):
            self.years = None                                             # no work history on file yet: don't hide jobs over it
        self.max_gap = float(self.data.get("max_years_gap") or (2 if starter else 3))
        self.skills_norm = norm(" | ".join(self.skills))
        self.pay_floor = _pay_floor(self.data.get("min_pay"))
        self.countries = [country_name(str(c)) or str(c) for c in self.data.get("countries") or []]           # empty: every country
        self.home = self.countries[0] if self.countries else None
        self.currency = pay_floor_currency(self.data)
        self.prefs = [str(x) for x in self.data.get("preferred_locations") or []]
        self.anywhere = bool(self.data.get("anywhere_in_canada")) or any(
            "anywhere" in x.lower() for x in self.prefs)
        self.remote_ok = any("remote" in x.lower() for x in self.prefs) or \
            "remote" in [m.lower() for m in self.data.get("work_mode") or []]
        st = self.data.get("student_info") or {}
        self.terms = {t for t in (parse_term(str(x)) for x in st.get("eligible_terms") or []) if t}
        self.lengths = {int(x) for x in st.get("accepted_lengths") or [] if str(x).isdigit()}

    # ------------------------------------------------------------------ components
    def _job_type_ok(self, job) -> float:
        types = [t.lower() for t in self.data.get("job_types") or []]
        if not types:                                                     # no type picked: every type is fine
            return 0.8
        jt = job.get("job_type") or "full-time"
        if jt in types:
            return 1.0
        if "new-grad" in types and jt == "full-time" and job.get("seniority") in ("entry", "junior"):
            return 0.8
        if jt == "casual" and "part-time" in types:
            return 0.7
        if jt in ("co-op", "internship") and ({"co-op", "internship"} & set(types)):
            return 0.8
        return 0.0

    def _seniority_ok(self, job) -> float:
        prefs = [s.lower() for s in self.data.get("seniority") or []]
        if not prefs:
            return 0.7
        js = job.get("seniority") or "junior"
        if js in prefs:
            return 1.0
        try:
            ji = SENIORITY_ORDER.index(js)
            d = min(abs(ji - SENIORITY_ORDER.index(p)) for p in prefs if p in SENIORITY_ORDER)
        except ValueError:
            return 0.3
        return {1: 0.5, 2: 0.15}.get(d, 0.0)

    def _field_ok(self, job) -> float:
        fields = self.data.get("fields") or []
        if not fields:
            return 0.6
        if job.get("field") in fields:
            return 1.0
        scores = job.get("field_scores") or {}                # a close second field counts, a passing mention doesn't
        near = max((scores.get(f) or 0 for f in fields), default=0)
        return 0.6 if near >= 2.4 and near >= 0.7 * max(scores.values()) else 0.0

    def _location_score(self, job) -> tuple[float, str | None]:
        """Returns (score, drop_reason)."""
        places = places_of(job)
        if self.countries:
            places = [p for p in places if p[2] in self.countries]
            if not places:
                known = [p[2] for p in places_of(job) if p[2]]
                return 0.0, "outside the countries you picked" if known else "doesn't say which country it's in"
        modes = [m.lower() for m in self.data.get("work_mode") or []]
        wm = job.get("work_mode") or "on-site"
        if modes and wm not in modes:
            return 0.0, f"work mode {wm} not wanted"
        if wm == "remote" and (self.remote_ok or not self.prefs):
            return 1.0, None
        if self.anywhere or not self.prefs:
            return 0.85, None
        max_km = self.data.get("max_commute_km")
        best = 0.0
        for pref in self.prefs:
            pl = pref.lower()
            if "remote" in pl:
                continue
            if any(c and norm(pref.split(",")[0]) == c and (not self.home or land in (None, self.home) or land in self.countries)
                   for c, _region, land in places):
                return 1.0, None
            far = [distance_km(pref, ", ".join(x for x in (c, region) if x), self.home, land) for c, region, land in places if c]
            d = min((x for x in far if x is not None), default=None)
            if d is not None and max_km and d <= float(max_km):
                best = max(best, 0.9)
            elif d is not None and not max_km and d <= 50:
                best = max(best, 0.8)
        if best:
            return best, None
        if wm == "hybrid" and job.get("province") and any(
                job["province"] in p for p in self.prefs):
            return 0.4, None
        return 0.0, "outside preferred locations"

    def _skills(self, job, kws: list[Keyword], jd_norm: str) -> tuple[float, list[str], list[str]]:
        top = kws[:25]
        total = sum(k.weight for k in top) or 0.0
        matched, missing, got = [], [], 0.0
        for k in top:
            if has_term(self.skills_norm, k.term):
                got += k.weight
                matched.append(k.term)
            elif k.must:
                missing.append(k.term)
        # profile skills mentioned anywhere in the posting (covers terms outside the vocabulary)
        extra = [s for s in self.skills if len(norm(s)) > 1 and s not in matched and
                 has_term(jd_norm, s)]
        matched.extend(extra[:10])
        seen: set[str] = set()
        matched = [m for m in matched if not (norm(m) in seen or seen.add(norm(m)))]
        if total == 0:
            score = min(1.0, 0.15 * len(extra))
        else:
            score = min(1.0, got / total + 0.04 * len(extra))
        return score, matched[:15], missing[:8]

    # ------------------------------------------------------------------ main
    def evaluate(self, job: dict, jd_text: str = "", keywords: list[Keyword] | None = None) -> MatchResult:
        kws = keywords if keywords is not None else [Keyword(**k) for k in (job.get("keywords") or [])]
        jd_norm = norm(f"{job.get('title', '')}\n{jd_text}")
        title_s, _ = title_similarity(job.get("title") or "", self.targets)
        named = title_s >= 0.75                  # the title says what they asked for, so no judgement is needed
        fit = self.fits.get(job.get("title") or "")
        if fit:
            title_s = max(title_s, 0.9 if fit == 2 else 0.6)
        skills_s, matched, missing = self._skills(job, kws, jd_norm)
        loc_s, loc_drop = self._location_score(job)
        jt_s, sen_s, f_s = self._job_type_ok(job), self._seniority_ok(job), self._field_ok(job)
        if fit:
            f_s = max(f_s, 1.0 if fit == 2 else 0.6)
        creds = job.get("credentials") or []
        req = {c["name"] for c in creds if c.get("required")}
        missing_creds = sorted(req - self.held)
        lic_s = 1.0 if not req else len(req & self.held) / len(req)
        pay_s = 0.5
        hi = annualize(job.get("pay_max") or job.get("pay_min"), job.get("pay_period"))
        same_money = (job.get("pay_currency") or "CAD") == self.currency             # pay in another currency isn't compared
        if self.pay_floor and hi and same_money:
            pay_s = 1.0 if hi >= self.pay_floor else 0.0
        elif hi:
            pay_s = 0.75
        comps = {"title": title_s, "skills": skills_s, "field": f_s, "job_type": jt_s,
                 "seniority": sen_s, "licences": lic_s, "location": loc_s, "pay": pay_s}
        score = sum(self.weights[k] * v for k, v in comps.items()) * 100.0 / sum(self.weights.values())
        # Skills gate: a matching title/field/type can't carry a job whose actual skills the person
        # mostly lacks (e.g. an Android role for an analytics profile). Full credit from 45% overlap.
        if kws and self.p is not None:
            score *= 0.6 + 0.4 * min(1.0, skills_s / 0.45)

        # flags -------------------------------------------------------------------------
        flag_reasons = []
        for f in job.get("flags") or []:
            if f.get("flag") in self.elig_flags:
                flag_reasons.append({"reason": f["flag"], "sentence": f.get("sentence", "")})
        for name in missing_creds:
            sent = next((c.get("sentence", "") for c in creds if c["name"] == name), "")
            flag_reasons.append({"reason": f"requires licence/certification you don't list: {name}",
                                 "sentence": sent})
        score -= self.penalty * len(flag_reasons)
        score = max(0.0, min(100.0, score))

        # filtering ---------------------------------------------------------------------
        drop = loc_drop
        text_low = jd_norm
        if not drop:
            for kw in self.data.get("exclude_keywords") or []:
                if contains_phrase(text_low, kw):
                    drop = f"excluded keyword: {kw}"
                    break
        js = job.get("seniority") or "junior"
        yoe = job.get("yoe_min") if js != "student" else None
        if not drop and yoe and self.years is not None and yoe - self.years >= self.max_gap:
            drop = f"needs {yoe:g}+ years of experience (you have ~{self.years:.1f})"
        if not drop and self.top_rank is not None and js in SENIORITY_ORDER and \
                SENIORITY_ORDER.index(js) - self.top_rank >= 2:
            drop = f"too senior ({js})"
        if not drop and self.pay_floor and hi and same_money and hi < self.pay_floor:
            drop = "pay below minimum"
        if not drop and self.p is not None:
            core = jt_s >= 0.8 and sen_s >= 0.5 and f_s >= 0.6
            title_hit = title_s >= 0.75 or any(contains_phrase(norm(job.get("title") or ""), s)
                                               for s in self.skills if len(norm(s)) > 2)
            if fit == 0 and not named:
                drop = "a different kind of work than you're looking for"
            elif not (core or title_hit or fit and jt_s >= 0.8 and sen_s >= 0.5):
                drop = "type/seniority/field don't match and title doesn't match"
        if not drop and job.get("job_type") in ("co-op", "internship"):
            if self.terms and job.get("term_start") and job["term_start"] not in self.terms:
                drop = f"term {job['term_start']} not in your eligible terms"
            lens = {int(x) for x in re.findall(r"\d+", str(job.get("term_lengths") or job.get("term_length_months") or ""))}
            if not drop and self.lengths and lens and not (lens & self.lengths):
                drop = f"term length {sorted(lens)} not accepted"
        if self.p is None:  # keyword-only mode: keep anything with a keyword hit
            drop = loc_drop if loc_drop and loc_drop != "outside preferred locations" else None
            if self.targets and title_s == 0 and not matched:
                drop = drop or "no keyword match"
        kept = drop is None
        return MatchResult(kept=kept, flagged=kept and bool(flag_reasons), score=round(score, 1),
                           drop_reason=drop, flag_reasons=flag_reasons, matched=matched,
                           missing=missing + [f"licence: {m}" for m in missing_creds],
                           breakdown={k: round(v, 2) for k, v in comps.items()})


def job_row_to_eval(job: dict) -> dict:
    """DB rows store JSON columns as *_json; row_to_dict already decoded them."""
    j = dict(job)
    for k in ("credentials", "flags", "field_scores", "keywords"):
        if isinstance(j.get(k), str):
            try:
                j[k] = json.loads(j[k])
            except ValueError:
                j[k] = None
    return j

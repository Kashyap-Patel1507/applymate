"""The Profile page's plain forms. Each one changes only what it shows and leaves everything else in the profile as it is."""
from __future__ import annotations

import re

from ..matching import ELIGIBILITY_MAP
from ..matching import pay_floor_currency
from ..search import MONEY
from ..world import COUNTRIES, country_list
from ..profiles import JOB_TYPES, SENIORITIES, WORK_MODES

FLAGS = [("citizenship", "Citizenship of the country"), ("permanent residence", "Permanent residence"), ("security clearance", "A security clearance"),
         ("french", "French"), ("own vehicle", "My own vehicle"), ("night shifts", "Night or rotating shifts"),
         ("sponsorship", "No sponsorship for a work permit"), ("physical", "Heavy lifting")]
CONTACT = [("name", "Full name"), ("email", "Email"), ("phone", "Phone"), ("city", "City"), ("province", "Province or state"),
           ("github", "GitHub link"), ("portfolio", "Portfolio or website")]
LISTS = [("languages", "Languages"), ("tools_equipment", "Tools and equipment"), ("awards", "Awards")]
ROWS = {"projects": ("name", "link", "tech", "start", "end", "bullets"), "licences_certifications": ("name", "issuer", "number", "date", "expires"),
        "volunteer": ("title", "company", "start", "end", "bullets")}


def _line(v) -> str:
    return " ".join(str(v or "").split())[:500]


def joined(v) -> str:
    return ", ".join(str(x) for x in v or [])


def items(text: str, old=()) -> list:
    """A comma list, one entry each. Commas inside brackets don't split, and an untouched list stays exactly as it was."""
    if _line(text) == _line(joined(old)):
        return list(old or [])
    return list(dict.fromkeys(x for x in (_line(y) for y in re.split(r"[,\n](?![^()]*\))", str(text or ""))) if x))


def _kind(flag: str) -> set[str]:
    return {i for rx, ids in ELIGIBILITY_MAP if re.search(rx, flag, re.I) for i in ids}


def looking_for(d: dict) -> dict:
    """What the first form shows."""
    pay, st, n = d.get("min_pay"), d.get("student_info") or {}, d.get("notifications") or {}
    if isinstance(pay, (int, float)):
        pay = {"amount": pay, "period": "hour" if pay < 300 else "year"}
    mine = set().union(*(_kind(str(f)) for f in d.get("work_eligibility_flags") or []))
    return {"currency": pay_floor_currency(d), "pay": pay or {}, "terms": joined(st.get("eligible_terms")), "lengths": joined(st.get("accepted_lengths")), "notify": n,
            "flags": {k for k, _ in FLAGS if _kind(k) & mine}, "lists": {k: joined(d.get(k)) for k in (
                "target_titles", "skills", "certifications_licences", "preferred_locations", "exclude_keywords", "watchlist_companies")}}


def save_looking_for(d: dict, form, fields) -> str:
    """Change `d` from the form. Returns what is wrong, or ""."""
    amount, km = _line(form.get("pay")).replace("$", "").replace(",", ""), _line(form.get("max_commute_km"))
    if amount and not re.fullmatch(r"\d+(\.\d+)?", amount) or km and not re.fullmatch(r"\d+", km):
        return "Write the minimum pay and the distance as numbers only."
    lands, unknown = country_list(str(form.get("countries") or ""))
    if unknown:
        return f"“{unknown[0][:60]}” isn't a country ApplyMate knows. Check the spelling."
    lengths = items(form.get("lengths"))
    if any(not x.isdigit() for x in lengths):
        return "Write work term lengths as months, such as 4, 8."
    shown = looking_for(d)
    for k in shown["lists"]:
        d[k] = items(form.get(k), d.get(k))
    for k, allowed in (("job_types", JOB_TYPES), ("seniority", SENIORITIES), ("work_mode", WORK_MODES), ("fields", list(fields))):
        now = [x for x in form.getlist(k) if x in allowed]
        d[k] = [x for x in d.get(k) or [] if x in now] + [x for x in now if x not in (d.get(k) or [])]      # keeps the order it had
    d["anywhere_in_canada"] = form.get("anywhere_in_canada") == "1"
    d["max_commute_km"] = int(km) if km else None
    d["min_pay"] = {"amount": float(amount), "period": "year" if form.get("pay_period") == "year" else "hour",
                    "currency": form.get("pay_currency") if form.get("pay_currency") in MONEY else pay_floor_currency(d)} if amount else None
    if form.get("countries") is not None:
        d["countries"] = lands
    first = str(form.get("browse_country") or "")
    if first == "any" or first in COUNTRIES:
        d["browse_country"] = first                # what the Jobs page opens with, instead of where the person is
    elif form.get("browse_country") is not None:
        d.pop("browse_country", None)
    picked = set(form.getlist("flags"))
    known = set().union(*(_kind(k) for k, _ in FLAGS))
    others = [f for f in d.get("work_eligibility_flags") or [] if not _kind(str(f)) & known]
    if picked != shown["flags"]:
        d["work_eligibility_flags"] = others + [k for k, _ in FLAGS if k in picked]
    st = dict(d.get("student_info") or {})
    st.update(eligible_terms=items(form.get("terms"), st.get("eligible_terms")),
              accepted_lengths=[int(x) for x in lengths])
    d["student_info"] = st if any(st.values()) else None
    d["notifications"] = {**(d.get("notifications") or {}), "email": _line(form.get("notify_email")),
                          "instant_alerts": form.get("instant_alerts") == "1", "weekly_digest": form.get("weekly_digest") == "1"}
    return ""


def _shown(e, k: str) -> str:
    """One box of a project, licence or activity."""
    if not isinstance(e, dict):
        return str(e) if k in ("name", "title") else ""
    if k == "bullets":
        return "\n".join(str(b) for b in e.get(k) or [])
    if k == "tech":
        return joined(e.get(k))
    if k == "start" and not e.get("start"):
        return str(e.get("date") or "")
    if k in ("name", "title"):
        return str(e.get("name") or e.get("title") or e.get("role") or "")
    return str(e.get(k) or "")


def details(m: dict) -> dict:
    """What the second form shows."""
    skills = m.get("skills") or {}
    groups = list(skills.items()) if isinstance(skills, dict) else [("Skills", skills)]
    return {"contact": m.get("contact") or {}, "groups": [(g, joined(v)) for g, v in groups], "headline": m.get("headline") or "",
            "summary": m.get("summary") or "",
            "simple": {k: joined(m.get(k)) for k, _ in LISTS if all(isinstance(x, str) for x in m.get(k) or [])},
            "rows": {s: [{k: _shown(e, k) for k in keys} for e in m.get(s) or []] for s, keys in ROWS.items()}}


def save_details(m: dict, form) -> str:
    c = dict(m.get("contact") or {})
    c.update({k: _line(form.get(f"c_{k}")) for k, _ in CONTACT})
    if not c["name"] or "@" not in c["email"]:
        return "Fill in your full name and email. Every resume needs them."
    was = details(m)
    m["contact"], m["headline"] = c, _line(form.get("headline"))
    m["summary"] = str(form.get("summary") or "").replace("\r\n", "\n").strip()[:3000]
    old = m.get("skills") or {}
    old = list(old.values()) if isinstance(old, dict) else [old]
    groups: dict = {}
    for i in range(len(old) + 1):
        have = items(form.get(f"skills{i}"), old[i] if i < len(old) else ())
        if have:
            name = _line(form.get(f"group{i}")) or "Skills"
            groups[name] = groups.get(name, []) + have
    m["skills"] = groups
    for k in was["simple"]:
        m[k] = items(form.get(k), m.get(k))
    for section, keys in ROWS.items():
        kept, rows = [], list(m.get(section) or [])
        for i in range(len(rows) + 1):
            if f"{section}_{i}_{keys[0]}" not in form:                 # not on the page: leave it
                kept += rows[i:i + 1]
                continue
            v = {k: str(form.get(f"{section}_{i}_{k}") or "").replace("\r\n", "\n").strip()[:6000] for k in keys}
            if not v[keys[0]]:                                          # the name was cleared: taken off the resume
                continue
            new = i == len(rows)
            e = {} if new else dict(rows[i]) if isinstance(rows[i], dict) else {keys[0]: rows[i]}
            before = {k: "" if new else was["rows"][section][i][k].strip() for k in keys}
            for k in keys:
                if v[k] == before[k]:
                    continue
                if k in ("start", "end"):
                    if e.get("date") and not e.get("start"):
                        e["start"] = e.pop("date")
                    e.pop("date", None)
                real = next((x for x in ("name", "title", "role") if e.get(x)), k) if k in ("name", "title") else k
                e[real] = [x for x in (re.sub(r"^\s*[•*-]\s*", "", y).strip() for y in v[k].split("\n")) if x] if k == "bullets" else \
                    items(v[k], e.get(k)) if k == "tech" else _line(v[k])
                if not e[real]:
                    e.pop(real)
            kept.append(e)
        m[section] = kept
    return ""

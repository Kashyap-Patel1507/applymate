"""Split the plain text of a resume into structured sections (rule-based, nothing is invented).

Every value returned is copied from the resume; lines that don't fit a pattern are kept in the
closest place rather than guessed at.
"""
from __future__ import annotations

import re

HEADINGS = {
    "summary": ("summary", "profile", "objective", "professional summary", "career objective", "about me"),
    "skills": ("skills", "technical skills", "core skills", "key skills", "skills and tools",
               "core competencies", "technologies"),
    "experience": ("experience", "work experience", "professional experience", "employment",
                   "employment history", "work history", "relevant experience", "internships"),
    "education": ("education", "academic background", "education and training"),
    "projects": ("projects", "academic projects", "personal projects", "technical projects",
                 "selected projects", "key projects"),
    "certifications": ("certifications", "certificates", "licences", "licenses", "licences and certifications",
                       "certifications and training", "licenses and certifications", "courses"),
    "activities": ("extracurricular activities", "extracurriculars", "activities", "leadership",
                   "leadership and activities", "volunteer", "volunteering", "volunteer experience"),
    "awards": ("awards", "honours", "honors", "achievements", "awards and achievements", "honours and awards"),
    "languages": ("languages",),
    "other": ("references", "interests", "hobbies", "publications"),
}
_BY_NAME = {n: k for k, names in HEADINGS.items() for n in names}
_BULLET = re.compile(r"^\s*(?:[●•▪■◦‣○∙·]|[-–*](?=\s))\s*")
_DATE = r"(?:(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+\d{4}|\d{1,2}/\d{4}|(?:19|20)\d{2})"
_RANGE = re.compile(rf"[\s|,(–-]*(?<![\w/])({_DATE})(?:\s*(?:-|–|—|to)\s*({_DATE}|present|current|now|ongoing))?\s*\)?\s*$", re.I)
_SCHOOL = re.compile(r"\b(university|college|school|institute|academy|polytechnic|université|collège)\b", re.I)
_JOB_TYPES = (("co-op", r"\bco-?op\b"), ("internship", r"\bintern(ship)?\b"))


def _clean(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip()


def split_sections(text: str) -> dict[str, list[str]]:
    """{section: lines}. Blank lines are kept: they separate entries."""
    out: dict[str, list[str]] = {}
    cur = None
    for raw in text.splitlines():
        line = _clean(raw)
        key = None
        if line and not _BULLET.match(raw):
            key = _BY_NAME.get(re.sub(r"\s*&\s*", " and ", line.rstrip(": ")).lower())
        if key:
            cur = out.setdefault(key, [])
        elif cur is not None:
            cur.append(line)
    return out


def _entries(lines: list[str]) -> list[dict]:
    """Group lines into entries: heading lines (with dates), then bullets with their wrapped lines."""
    out: list[dict] = []
    e: dict | None = None
    blank = False
    for line in lines:
        if not line:
            blank = True
            continue
        if _BULLET.match(line):
            if e is None:
                e = {"head": [], "bullets": []}
                out.append(e)
            e["bullets"].append(_clean(_BULLET.sub("", line)))
        else:
            dated = _RANGE.search(line)
            # a wrapped bullet can end in a year, so an undated-looking lowercase start is a continuation
            wraps = e is not None and e["bullets"] and (line[:1].islower() or not (dated or blank))
            if wraps:
                e["bullets"][-1] = _clean(f"{e['bullets'][-1]} {line}")
            else:
                if e is None or e["bullets"] or (dated and e.get("start")):
                    e = {"head": [], "bullets": []}
                    out.append(e)
                if dated and not e.get("start"):
                    e["start"], e["end"] = dated.group(1), dated.group(2)
                    line = line[:dated.start()].strip(" |,-–(")
                if line:
                    e["head"].append(_clean(line))
        blank = False
    return out


def _dates(e: dict) -> dict:
    if not e.get("start"):
        return {}
    return {"start": e["start"], "end": e["end"].capitalize()} if e.get("end") else {"date": e["start"]}


def _org_place(line: str) -> tuple[str, str]:
    parts = [p.strip() for p in re.split(r"\s*[•|·]\s*|\s{2,}", line, maxsplit=1)]
    return (parts[0], parts[1]) if len(parts) == 2 else (line, "")


def _split_commas(s: str) -> list[str]:
    return [x for x in (_clean(p).strip(" .;") for p in re.split(r"[,;](?![^(]*\))", s)) if x]


def parse_sections(text: str) -> dict:
    """Structured parts of master_resume.yaml found in the text (only non-empty ones)."""
    sec = split_sections(text)
    out: dict = {}
    if sec.get("summary"):
        out["summary"] = _clean(" ".join(sec["summary"]))

    groups: dict[str, list[str]] = {}
    lines: list[str] = []
    for ln in sec.get("skills", []):
        if not ln:
            continue
        if _BULLET.match(ln) or re.match(r"[^,:]{2,40}:\s", ln) or not lines:
            lines.append(_clean(_BULLET.sub("", ln)))
        else:
            lines[-1] += (" " if lines[-1].endswith(",") or ln[:1] in "(," or ":" in lines[-1] else ", ") + ln
    for ln in lines:
        m = re.match(r"([^:]{2,40}):\s*(.+)", ln)
        name, vals = (m.group(1).strip(), m.group(2)) if m else ("Skills", ln)
        groups.setdefault(name, []).extend(_split_commas(vals))
    if any(groups.values()):
        out["skills"] = {k: list(dict.fromkeys(v)) for k, v in groups.items() if v}

    jobs = []
    for e in _entries(sec.get("experience", [])):
        if not e["head"] or not (e["bullets"] or e.get("start")):
            continue
        title, company, city = e["head"][0], "", ""
        if len(e["head"]) > 1:
            company, city = _org_place(e["head"][1])
        else:
            parts = re.split(r"\s+(?:\||•|at|@)\s+|,\s+", title, maxsplit=1)
            if len(parts) == 2:
                title, (company, city) = parts[0], _org_place(parts[1])
        job = {"title": title, "company": company, "city": city, **_dates(e), "bullets": e["bullets"]}
        jt = next((t for t, rx in _JOB_TYPES if re.search(rx, title, re.I)), None)
        if jt:
            job["type"] = jt
        jobs.append(job)
    if jobs:
        out["experience"] = jobs

    schools = []
    for e in _entries(sec.get("education", [])):
        if not e["head"]:
            continue
        cred, other = e["head"][0], e["head"][1] if len(e["head"]) > 1 else ""
        if _SCHOOL.search(cred) and other and not _SCHOOL.search(other):
            cred, other = other, cred
        school, city = _org_place(other)
        ed = {"credential": cred, "school": school, "city": city, **_dates(e)}
        details = []
        for b in e["bullets"]:
            m = re.match(r"GPA\s*:\s*(.+)", b, re.I)
            if m:
                ed["gpa"] = m.group(1)
            else:
                details.append(b)
        schools.append({**ed, "details": details})
    if schools:
        out["education"] = schools

    projects = [{"name": " ".join(e["head"]), **_dates(e), "bullets": e["bullets"]}
                for e in _entries(sec.get("projects", [])) if e["head"] and e["bullets"]]
    if projects:
        out["projects"] = projects

    acts = []
    for e in _entries(sec.get("activities", [])):
        if e["head"]:
            org, city = _org_place(e["head"][1]) if len(e["head"]) > 1 else ("", "")
            acts.append({"title": e["head"][0], "organization": org, "city": city, **_dates(e),
                         "bullets": e["bullets"]})
            continue
        for b in e["bullets"]:  # "Student Event Lead: Organised ..."
            m = re.match(r"([^:.]{3,60}):\s*(.+)", b)
            acts.append({"title": m.group(1), "bullets": [m.group(2)]} if m else {"title": b, "bullets": []})
    if acts:
        out["volunteer"] = acts
        if not re.search(r"^\s*volunteer", text, re.I | re.M):
            out["activities_heading"] = "Extracurricular Activities"

    for key, dest in (("certifications", "licences_certifications"), ("awards", "awards"),
                      ("languages", "languages")):
        items: list[str] = []
        for ln in sec.get(key, []):
            if not ln:
                continue
            if items and not _BULLET.match(ln) and ln[:1].islower():
                items[-1] = _clean(f"{items[-1]} {ln}")
            else:
                items.append(_clean(_BULLET.sub("", ln)))
        if key == "languages":
            items = [x for i in items for x in _split_commas(i)]
        if items:
            out[dest] = [{"name": i} for i in items] if dest == "licences_certifications" else items
    return out


def skill_names(groups: dict[str, list[str]]) -> list[str]:
    """Flat skill list for matching: 'HTML/CSS' also counts as HTML and CSS, 'X (Y)' as X and Y."""
    out: list[str] = []
    for vals in groups.values():
        for v in vals:
            m = re.match(r"(.+?)\s*\(([^)]+)\)$", v)
            parts = [m.group(1), m.group(2)] if m else v.split("/") if re.fullmatch(r"\w+(/\w+)+", v) else [v]
            out.extend(p.strip() for p in parts)
    return list(dict.fromkeys(out))

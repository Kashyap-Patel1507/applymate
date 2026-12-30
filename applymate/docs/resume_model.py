"""Turn master_resume.yaml + a job target into a tailored, structured resume (facts only)."""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from ..keywords import Keyword, has_term
from ..util import MONTHS, contains_phrase, norm
from .resume_sections import skill_names

LAYOUT_SECTIONS = {
    "student": ["skills", "education", "experience", "projects", "certifications"],
    "professional": ["skills", "experience", "projects", "education", "certifications"],
    "healthcare": ["summary", "licences", "experience", "education", "certifications"],
    "trades": ["summary", "tickets", "experience", "tools", "education"],
    "service": ["summary", "experience", "skills", "availability", "education", "certifications"],
}
HEADINGS = {
    "summary": "Summary", "skills": "Skills", "education": "Education", "projects": "Projects",
    "experience": "Experience", "certifications": "Certifications",
    "licences": "Licences & Registration", "tickets": "Tickets & Certifications",
    "tools": "Tools & Equipment", "availability": "Availability", "volunteer": "Volunteer Experience",
}


REGISTRATION_RX = re.compile(
    r"registration|registered|licen[cs]e|college of|\b(RN|RPN|NP|RRT|MLT|OT|PT|RD|RECE|OCT|PSW)\b|"
    r"pharmacist|paramedic|in good standing", re.I)


def fmt_date(v) -> str:
    """Any date-ish value -> 'MM/YYYY' (or 'Present')."""
    s = str(v if v is not None else "").strip()
    if s.lower() in ("present", "current", "now", "ongoing"):
        return "Present"
    m = re.match(r"(\d{4})-(\d{1,2})", s)
    if m:
        return f"{int(m.group(2)):02d}/{m.group(1)}"
    m = re.match(r"([A-Za-z]{3})[a-z]*\.?\s+(\d{4})", s)
    if m and m.group(1).lower() in MONTHS:
        return f"{MONTHS[m.group(1).lower()]:02d}/{m.group(2)}"
    m = re.match(r"(\d{1,2})/(\d{4})", s)
    return f"{int(m.group(1)):02d}/{m.group(2)}" if m else s


def all_dates(master: dict) -> list[str]:
    """Every date as printed, so the honesty audit knows '09/2024' is the record's 'Sep 2024'."""
    rows = [e for v in master.values() if isinstance(v, list) for e in v if isinstance(e, dict)]
    return sorted({fmt_date(e[k]) for e in rows for k in ("start", "end", "date", "expires") if e.get(k)})


def date_range(e: dict) -> str:
    a, b = fmt_date(e.get("start")), fmt_date(e.get("end") or ("Present" if e.get("start") else ""))
    if e.get("date") and not a:
        return fmt_date(e["date"])
    return f"{a} - {b}" if a and b else a or b


def _sort_key(e: dict) -> str:
    end = str(e.get("end") or e.get("date") or "9999-12")
    if end.lower() in ("present", "current"):
        return "9999-12"
    d = fmt_date(end)
    m = re.match(r"(\d\d)/(\d{4})", d)
    return f"{m.group(2)}-{m.group(1)}" if m else end


@dataclass
class Bullet:
    id: str
    text: str
    original: str
    score: float


@dataclass
class Item:
    id: str
    kind: str            # experience | project | volunteer | education
    head: str
    sub: str
    dates: str
    bullets: list[Bullet] = field(default_factory=list)
    score: float = 0.0
    sort: str = ""
    rank: int = 0        # the person's own order, when they set one
    side: dict = field(default_factory=dict)     # centered style: right, under, under_right, note


@dataclass
class Target:
    job_id: int
    title: str
    company: str
    city: str | None
    job_type: str
    seniority: str
    field: str
    term_start: str | None
    term_lengths: list[int]
    keywords: list[Keyword]
    required_creds: list[str]
    hiring_manager: str | None
    jd_md: str
    layout: str = "professional"
    page_limit: int = 1
    req_id: str = ""


@dataclass
class ResumeDoc:
    contact: dict
    headline: str
    summary: str
    skill_groups: list[dict]
    items: dict[str, list[Item]]
    certifications: list[str]
    tools: list[str]
    availability: str
    layout: str
    order: list[str]
    portfolio: str = ""
    activities_heading: str = ""
    licences: list[str] = field(default_factory=list)   # healthcare: registrations/licences only
    style: str = "standard"                             # or "centered": see kit.use_style

    def all_bullets(self):
        for kind, items in self.items.items():
            for it in items:
                for b in it.bullets:
                    yield kind, it, b


def choose_layout(target: Target, field_layout: str) -> str:
    early = target.job_type in ("co-op", "internship", "new-grad") or target.seniority in ("student", "entry")
    if field_layout in ("healthcare", "trades"):
        return field_layout
    if field_layout == "service":
        return "service"
    return "student" if early else "professional"


def page_limit_for(target: Target) -> int:
    return 1 if target.seniority in ("student", "entry", "junior") or \
        target.job_type in ("co-op", "internship", "new-grad") else 2


def relevance(text: str, kws: list[Keyword]) -> float:
    nt = norm(re.sub(r"\bsql injection\b", "", text or "", flags=re.I))  # an attack, not SQL skills
    s = sum(k.weight for k in kws if has_term(nt, k.term))
    if re.search(r"\d", text or ""):
        s += 0.5  # measurable results
    return s


def build_resume(master: dict, target: Target, field_layout: str) -> ResumeDoc:
    kws = target.keywords
    own = [norm(s) for s in skill_names(master["skills"])] if isinstance(master.get("skills"), dict) else []

    def score(text: str) -> float:
        """Job relevance first; naming the person's concrete skills breaks ties."""
        nt = norm(text)
        return relevance(text, kws) + min(1.0, 0.2 * sum(1 for s in own if contains_phrase(nt, s)))

    contact = dict(master.get("contact") or {})
    layout = choose_layout(target, field_layout)
    if layout == "professional" and _current_student(master):
        layout = "student"                      # a student's projects belong on every resume
    items: dict[str, list[Item]] = {"experience": [], "projects": [], "volunteer": [], "education": []}

    for i, e in enumerate(master.get("experience") or []):
        head = f"{e.get('title', '')}, {e.get('company', '')}".strip(", ")
        bl = [Bullet(f"e{i}.{j}", b, b, score(b)) for j, b in enumerate(e.get("bullets") or [])]
        tech = ", ".join(e.get("tech") or [])
        it = Item(f"e{i}", "experience", head, e.get("city") or "", date_range(e), bl,
                  relevance(f"{head} {tech}", kws) * 1.5 + sum(b.score for b in bl), _sort_key(e), int(e.get("rank") or 0))
        items["experience"].append(it)
    for i, p in enumerate(master.get("projects") or []):
        name, tech = p.get("name", ""), []
        ranked = sorted(p.get("tech") or [], key=lambda x: -relevance(x, kws))   # closest to the job first
        for x in ranked:
            if len(tech) < 5 and len(f"{name} ({', '.join([*tech, x])})") <= 70:
                tech.append(x)
        head = name + (f" ({', '.join(tech)})" if len(tech) > 1 or (tech and len(name) < 40) else "")
        every = f"{name} {', '.join(ranked)}"
        bl = [Bullet(f"p{i}.{j}", b, b, score(b)) for j, b in enumerate(p.get("bullets") or [])]
        link = p.get("link") or ""
        if len(f"{head} | {date_range(p)} | {link}") > 90:
            link = ""                           # not worth a line of its own; GitHub is in the contact line
        extra = {x for v in (p.get("added_from") or {}).values() for x in v}
        for b in bl:
            if b.original in extra:
                b.score -= 0.5                  # their own resume's wording wins a close call
        if p.get("source") and bl:
            bl[0].score += 1.5                  # imported projects open with what the project is
        it = Item(f"p{i}", "projects", head, link, date_range(p), bl,
                  relevance(every, kws) * 1.5 + sum(sorted((b.score for b in bl), reverse=True)[:3]), _sort_key(p))
        items["projects"].append(it)
    for i, v in enumerate(master.get("volunteer") or []):
        head = f"{v.get('title', v.get('role', ''))}, {v.get('organization', v.get('company', ''))}".strip(", ")
        bl = [Bullet(f"v{i}.{j}", b, b, score(b)) for j, b in enumerate(v.get("bullets") or [])]
        items["volunteer"].append(Item(f"v{i}", "volunteer", head, v.get("city") or "", date_range(v), bl,
                                       relevance(head, kws) + sum(b.score for b in bl), _sort_key(v)))
    for i, ed in enumerate(master.get("education") or []):
        cred = ed.get("credential") or ""
        if ed.get("program") and norm(ed["program"]) not in norm(cred):
            cred = f"{cred} in {ed['program']}" if cred else ed["program"]
        head = f"{cred}, {ed.get('school', '')}".strip(", ")
        details = list(ed.get("details") or [])
        if ed.get("gpa"):
            details.insert(0, f"GPA: {ed['gpa']}")
        short = [d for d in details if len(d) <= 60]  # GPA, specialization: one line, not a list
        bl = [Bullet(f"d{i}.{j}", d, d, 0.0) for j, d in enumerate(details) if d not in short]
        sub = " | ".join(x for x in [ed.get("city"), *short] if x)
        if len(f"{head} | {date_range(ed)}") > 92 and cred and ed.get("school"):   # keep the dates on the first line
            head, sub = cred, f"{ed['school']}, {sub}" if ed.get("city") else " | ".join(x for x in (ed["school"], sub) if x)
        items["education"].append(Item(f"d{i}", "education", head, sub, date_range(ed), bl,
                                       relevance(head, kws), _sort_key(ed)))
    # Experience & education stay reverse-chronological (what ATS and recruiters expect);
    # bullets inside each item and projects are ordered by relevance to this job.
    for k in ("experience", "volunteer", "education"):
        items[k].sort(key=lambda it: it.sort, reverse=True)
    items["experience"].sort(key=lambda it: it.rank)       # stable: newest first within a rank
    items["projects"].sort(key=lambda it: -it.score)
    for k in items:
        for it in items[k]:
            if k != "education":
                it.bullets.sort(key=lambda b: -b.score)

    # skills: candidate's own, matched-to-job first
    groups_src = master.get("skills") or {}
    if isinstance(groups_src, list):
        groups_src = {"Skills": groups_src}
    groups = []
    for name, vals in groups_src.items():
        vals = [str(v) for v in vals or []]
        vals.sort(key=lambda v: -(sum(k.weight for k in kws if norm(k.term) == norm(v) or has_term(norm(v), k.term))))
        if target.page_limit == 1 and len(groups_src) > 3:   # one line per group; sorted, so the job's skills stay
            while len(vals) > 3 and len(f"{name}: {', '.join(vals)}") > 98:
                vals.pop()
        if vals:
            groups.append({"name": name, "items": vals})
    groups.sort(key=lambda g: -sum(1 for v in g["items"] if any(has_term(norm(v), k.term) for k in kws)))
    if target.page_limit == 1:
        groups = groups[:6]                     # sorted by match: room for projects instead

    certs = []
    for lc in master.get("licences_certifications") or []:
        if isinstance(lc, dict):
            s = lc.get("name", "")
            extra = ", ".join(x for x in [lc.get("issuer"), (f"#{lc['number']}" if lc.get("number") else ""),
                                          fmt_date(lc.get("date")), (f"expires {fmt_date(lc['expires'])}" if lc.get("expires") else "")] if x)
            certs.append(f"{s} ({extra})" if extra else s)
        else:
            certs.append(str(lc))
    # required licences first
    certs.sort(key=lambda c: 0 if any(norm(r) in norm(c) for r in target.required_creds) else 1)

    licences: list[str] = []
    if layout == "healthcare":
        licences = [c for c in certs if REGISTRATION_RX.search(c)]
        certs = [c for c in certs if c not in licences]

    # skills-first layouts open with the skills section: no headline, no summary
    opens = "summary" in LAYOUT_SECTIONS[layout]
    summary = ((master.get("summary") or "").strip() or fallback_summary(master, kws)) if opens else ""
    order = list(LAYOUT_SECTIONS[layout])
    if items["volunteer"] and "volunteer" not in order:
        order.insert(len(order) if layout == "student" else order.index("education"), "volunteer")
    if "projects" in order and not items["projects"]:
        order.remove("projects")
    if not master.get("availability"):
        order = [s for s in order if s != "availability"]
    if not (master.get("tools_equipment")):
        order = [s for s in order if s != "tools"]
    portfolio = contact.get("portfolio") or ""
    return ResumeDoc(contact=contact, headline=make_headline(master, target) if opens else "", summary=summary,
                     skill_groups=groups, items=items, certifications=certs, licences=licences,
                     tools=list(master.get("tools_equipment") or []),
                     availability=str(master.get("availability") or ""), layout=layout, order=order,
                     activities_heading=str(master.get("activities_heading") or ""),
                     portfolio=portfolio or "")


ROLE_NOUN = re.compile(
    r"\b(analyst|engineer|developer|designer|programmer|architect|scientist|researcher|manager|"
    r"coordinator|specialist|associate|assistant|administrator|technician|technologist|advisor|"
    r"consultant|representative|officer|clerk|nurse|accountant|auditor|supervisor|operator|"
    r"director|lead|intern|teller|cashier|driver|cook|teacher|tester|planner|agent)\b", re.I)


RANK = re.compile(r"\b(manager|director|senior|sr|lead|leader|principal|head|chief|supervisor|vp|president)\b", re.I)


def core_title(title: str) -> str:
    t = re.sub(r"\(.*?\)|\[.*?\]", " ", title or "")
    parts = re.split(r"\s[-–|,]\s|\s-\s|,", t)
    # "2027 Summer Student Opportunities RBC Borealis - Software Developer" -> the part naming a role
    t = next((p for p in parts if ROLE_NOUN.search(p)), parts[0])
    t = re.sub(r"\b(co-?op|intern(ship)?|student|summer|fall|winter|20\d\d|new grad(uate)?)\b", " ", t, flags=re.I)
    return re.sub(r"\s+", " ", t).strip(" -,") or title


def make_headline(master: dict, target: Target) -> str:
    from ..keywords import resume_text
    from .honesty import Facts, unsupported
    facts_norm = norm(resume_text(master))
    core = core_title(target.title)
    # only use the job's title when every skill word in it is something the candidate has
    words_ok = not unsupported(core, Facts(master), [k.term for k in target.keywords]) and all(
        has_term(facts_norm, k.term) for k in target.keywords if "title" in k.sections)
    # it must name a role, and never a rank they have not held
    words_ok = words_ok and bool(ROLE_NOUN.search(core)) and all(
        contains_phrase(facts_norm, w.lower()) for w in RANK.findall(core))
    head = core if words_ok else (master.get("headline") or _own_title(master, target.keywords))
    have = [k.term for k in target.keywords if has_term(facts_norm, k.term) and norm(k.term) not in norm(head)][:3]
    have = [h[:1].upper() + h[1:] for h in have]
    return " | ".join(x for x in (head, " · ".join(have)) if x)


def _current_student(master: dict) -> str:
    """'Master of Applied Computing' when the latest education entry is still in progress."""
    ed = (master.get("education") or [{}])[0]
    end = str(ed.get("end") or "").lower()
    return (ed.get("credential") or "") if end in ("present", "current") else ""


def _own_title(master: dict, kws: list[Keyword]) -> str:
    """The candidate's own title, never a promoted one: 'X Student', or their most relevant job."""
    if _current_student(master):
        return f"{_current_student(master)} Student"
    jobs = master.get("experience") or []
    best = max(jobs, key=lambda e: relevance(" ".join([e.get("title") or "", *(e.get("bullets") or [])]), kws),
               default={})
    return best.get("title") or ""


def _and(items: list[str]) -> str:
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + f" and {items[-1]}"


def fallback_summary(master: dict, kws: list[Keyword]) -> str:
    from ..keywords import resume_text
    facts = norm(resume_text(master))
    have = [k.term for k in kws if has_term(facts, k.term)][:6]
    ed = (master.get("education") or [{}])[0]
    cred = ed.get("credential") or ""
    exp = master.get("experience") or []
    if cred:
        s = f"{cred} {'student' if str(ed.get('end') or '').lower() in ('present', 'current', '') else 'graduate'}"
        if ed.get("school"):
            s += f" at {ed['school']}" if "student" in s else f" of {ed['school']}"
    else:
        s = exp[0].get("title", "Professional") if exp else ""
    # most relevant jobs first
    top = sorted(exp, key=lambda e: -relevance(" ".join([e.get("title") or "", *(e.get("bullets") or [])]), kws))[:2]
    roles = [f"{e['title']} at {e['company']}" for e in top if e.get("title") and e.get("company")]
    if roles and cred:
        s += f" with experience as {_and(roles)}"
    out = f"{s}. " if s else ""
    if len(have) < 5 and isinstance(master.get("skills"), dict):  # top up with their own leading skills
        firsts = [v[n] for n in (0, 1) for v in master["skills"].values() if len(v) > n]
        have += [x for x in firsts if norm(x) not in map(norm, have)][:6 - len(have)]
    if have:
        out += f"Skilled in {_and(have)}."
    return out.strip()


def contact_line(contact: dict, include_portfolio: bool = True) -> str:
    city = ", ".join(x for x in [contact.get("city"), contact.get("province")] if isinstance(x, str) and x)
    parts = [contact.get("email"), contact.get("phone"), city, contact.get("linkedin"), contact.get("github")]
    if include_portfolio and contact.get("portfolio"):
        parts.append(re.sub(r"^(?!https?://)", "https://", contact["portfolio"]))
    return " | ".join(p for p in parts if p)


def to_sections(doc: ResumeDoc) -> list[dict]:
    out = []
    for key in doc.order:
        h = "Work Experience" if key == "experience" and doc.style == "centered" else HEADINGS[key]
        if key == "summary" and doc.summary:
            out.append({"kind": "summary", "heading": h, "text": doc.summary})
        elif key == "skills" and doc.skill_groups:
            out.append({"kind": "skills", "heading": h, "groups": doc.skill_groups})
        elif key in ("experience", "projects", "volunteer", "education"):
            its = [it for it in doc.items.get(key, []) if it.bullets or key in ("education", "experience")]
            if its:
                heading = "Clinical Experience" if key == "experience" and doc.layout == "healthcare" else h
                if key == "volunteer" and doc.activities_heading:
                    heading = doc.activities_heading
                entries = []
                for it in its:
                    line, sub = " | ".join(x for x in (it.head, it.dates) if x), it.sub
                    if key == "experience":              # Title, Company, Location, MM/YYYY - MM/YYYY
                        line, sub = ", ".join(x for x in (it.head, it.sub, it.dates) if x), ""
                    elif key == "projects" and sub and len(f"{line} | {sub}") <= 90:
                        line, sub = f"{line} | {sub}", ""
                    if doc.style == "centered":
                        s = it.side
                        entries.append({"line": it.head, "right": s.get("right") or "", "sub": s.get("under") or "",
                                        "sub_right": s.get("under_right") or "", "note": s.get("note") or "",
                                        "bullets": [b.text for b in it.bullets]})
                        continue
                    entries.append({"line": line, "sub": sub, "bullets": [b.text for b in it.bullets]})
                out.append({"kind": "items", "heading": heading, "entries": entries})
        elif key == "licences" and (doc.licences or doc.certifications):
            out.append({"kind": "list", "heading": h, "entries": doc.licences or doc.certifications})
        elif key == "certifications" and doc.certifications and \
                not (doc.layout == "healthcare" and not doc.licences):   # never list the same items twice
            if doc.layout == "student" and len(doc.certifications) > 2 and doc.style != "centered":  # leave the page for projects
                out.append({"kind": "text", "heading": h, "text": " | ".join(doc.certifications)})
            else:
                out.append({"kind": "list", "heading": h, "entries": doc.certifications})
        elif key == "tickets" and doc.certifications:
            out.append({"kind": "list", "heading": h, "entries": doc.certifications})
        elif key == "tools" and doc.tools:
            out.append({"kind": "list", "heading": h, "entries": [", ".join(doc.tools)]})
        elif key == "availability" and doc.availability:
            out.append({"kind": "text", "heading": h, "text": doc.availability})
    return out


def drop_lowest(doc: ResumeDoc, pages: int = 1) -> bool:
    """Remove the least valuable content that is left; False when nothing more can go.

    Long entries are thinned first, then activities, then the weakest projects. Every job keeps
    at least one bullet for as long as anything else can still be dropped.
    """
    exp, proj, vol = (doc.items.setdefault(k, []) for k in ("experience", "projects", "volunteer"))

    def thin(items: list[Item], keep: int) -> bool:
        cands = [(b.score, len(it.bullets), it, b) for it in items for b in it.bullets if len(it.bullets) > keep]
        if not cands:
            return False
        _, _, it, b = min(cands, key=lambda c: (c[0], -c[1]))
        it.bullets.remove(b)
        return True

    def drop_item(items: list[Item], keep: int) -> bool:
        if len(items) <= keep:
            return False
        items.remove(min(items, key=lambda it: it.score))
        return True

    if doc.style == "centered":
        return (thin(exp, 5) or thin(proj, 4) or drop_item(proj, 4) or thin(proj, 3) or thin(exp, 4) or thin(proj, 2) or drop_item(proj, 2)
                if pages > 1 else False) or (pages == 1 and (
                thin(exp + proj, 3) or drop_item(proj, 3) or thin(proj, 2) or thin(exp, 2) or drop_item(proj, 2) or thin(proj, 1) or thin(exp, 1)))
    if pages > 1 and (thin(exp, 5) or thin(proj, 3) or drop_item(vol, 0) or drop_item(proj, 4) or thin(proj, 2)
                      or thin(exp, 4) or drop_item(proj, 2)):
        return True                              # two pages: every job keeps at least 4 bullets
    return (thin(exp + proj, 3) or drop_item(vol, 0) or drop_item(proj, 4) or thin(exp + proj, 2)
            or drop_item(proj, 3) or thin(exp + proj, 1) or drop_item(proj, 0) or thin(exp, 0)
            or drop_item(exp, 1))

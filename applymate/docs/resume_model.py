"""Turn master_resume.yaml + a job target into a tailored, structured resume (facts only)."""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from ..keywords import Keyword, has_term
from ..util import MONTHS, norm

MONTH_ABBR = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]

LAYOUT_SECTIONS = {
    "student": ["summary", "skills", "education", "projects", "experience", "certifications"],
    "professional": ["summary", "experience", "skills", "education", "certifications"],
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
    """Any date-ish value -> 'MMM YYYY' (or 'Present')."""
    if v is None or v == "":
        return ""
    s = str(v).strip()
    if s.lower() in ("present", "current", "now", "ongoing"):
        return "Present"
    m = re.match(r"(\d{4})-(\d{1,2})", s)
    if m:
        return f"{MONTH_ABBR[int(m.group(2)) - 1]} {m.group(1)}"
    m = re.match(r"([A-Za-z]{3})[a-z]*\.?\s+(\d{4})", s)
    if m and m.group(1).lower() in MONTHS:
        return f"{MONTH_ABBR[MONTHS[m.group(1).lower()] - 1]} {m.group(2)}"
    m = re.match(r"(\d{1,2})/(\d{4})", s)
    if m:
        return f"{MONTH_ABBR[int(m.group(1)) - 1]} {m.group(2)}"
    return s


def date_range(e: dict) -> str:
    a, b = fmt_date(e.get("start")), fmt_date(e.get("end") or ("Present" if e.get("start") else ""))
    if e.get("date") and not a:
        return fmt_date(e["date"])
    return f"{a} - {b}" if a and b else a or b


def _sort_key(e: dict) -> str:
    end = str(e.get("end") or "9999-12")
    if end.lower() in ("present", "current"):
        return "9999-12"
    d = fmt_date(end)
    m = re.match(r"([A-Za-z]{3}) (\d{4})", d)
    return f"{m.group(2)}-{MONTHS[m.group(1).lower()]:02d}" if m else end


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
    licences: list[str] = field(default_factory=list)   # healthcare: registrations/licences only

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
    nt = norm(text)
    s = sum(k.weight for k in kws if has_term(nt, k.term))
    if re.search(r"\d", text or ""):
        s += 0.5  # measurable results
    return s


def build_resume(master: dict, target: Target, field_layout: str) -> ResumeDoc:
    kws = target.keywords
    contact = dict(master.get("contact") or {})
    layout = choose_layout(target, field_layout)
    items: dict[str, list[Item]] = {"experience": [], "projects": [], "volunteer": [], "education": []}

    for i, e in enumerate(master.get("experience") or []):
        head = f"{e.get('title', '')}, {e.get('company', '')}".strip(", ")
        tlabel = {"co-op": "Co-op", "internship": "Internship", "contract": "Contract",
                  "part-time": "Part-time", "seasonal": "Seasonal", "casual": "Casual"}.get(e.get("type") or "", "")
        sub = " | ".join(x for x in [e.get("city"), tlabel] if x)
        bl = [Bullet(f"e{i}.{j}", b, b, relevance(b, kws)) for j, b in enumerate(e.get("bullets") or [])]
        tech = ", ".join(e.get("tech") or [])
        it = Item(f"e{i}", "experience", head, sub, date_range(e), bl,
                  relevance(f"{head} {tech}", kws) * 1.5 + sum(b.score for b in bl), _sort_key(e))
        items["experience"].append(it)
    for i, p in enumerate(master.get("projects") or []):
        tech = ", ".join(p.get("tech") or [])
        head = p.get("name", "") + (f" ({tech})" if tech else "")
        bl = [Bullet(f"p{i}.{j}", b, b, relevance(b, kws)) for j, b in enumerate(p.get("bullets") or [])]
        it = Item(f"p{i}", "projects", head, p.get("link") or "", fmt_date(p.get("date")), bl,
                  relevance(head, kws) * 1.5 + sum(b.score for b in bl), _sort_key(p))
        items["projects"].append(it)
    for i, v in enumerate(master.get("volunteer") or []):
        head = f"{v.get('title', v.get('role', ''))}, {v.get('organization', v.get('company', ''))}".strip(", ")
        bl = [Bullet(f"v{i}.{j}", b, b, relevance(b, kws)) for j, b in enumerate(v.get("bullets") or [])]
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
        bl = [Bullet(f"d{i}.{j}", d, d, relevance(d, kws)) for j, d in enumerate(details)]
        items["education"].append(Item(f"d{i}", "education", head, ed.get("city") or "", date_range(ed), bl,
                                       relevance(head, kws), _sort_key(ed)))
    # Experience & education stay reverse-chronological (what ATS and recruiters expect);
    # bullets inside each item and projects are ordered by relevance to this job.
    for k in ("experience", "volunteer", "education"):
        items[k].sort(key=lambda it: it.sort, reverse=True)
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
        if vals:
            groups.append({"name": name, "items": vals})
    groups.sort(key=lambda g: -sum(1 for v in g["items"] if any(has_term(norm(v), k.term) for k in kws)))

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

    summary = (master.get("summary") or "").strip()
    if not summary:
        summary = fallback_summary(master, kws)
    order = list(LAYOUT_SECTIONS[layout])
    if items["volunteer"] and "volunteer" not in order:
        order.insert(order.index("education"), "volunteer")
    if layout == "student" and not items["projects"]:
        order.remove("projects")
    if not master.get("availability"):
        order = [s for s in order if s != "availability"]
    if not (master.get("tools_equipment")):
        order = [s for s in order if s != "tools"]
    portfolio = contact.get("portfolio") or ""
    return ResumeDoc(contact=contact, headline=make_headline(master, target), summary=summary,
                     skill_groups=groups, items=items, certifications=certs, licences=licences,
                     tools=list(master.get("tools_equipment") or []),
                     availability=str(master.get("availability") or ""), layout=layout, order=order,
                     portfolio=portfolio if field_layout == "creative" or layout == "creative" else "")


def core_title(title: str) -> str:
    t = re.sub(r"\(.*?\)|\[.*?\]", " ", title or "")
    t = re.split(r"\s[-–|,]\s|\s-\s|,", t)[0]
    t = re.sub(r"\b(co-?op|intern(ship)?|student|summer|fall|winter|20\d\d|new grad(uate)?)\b", " ", t, flags=re.I)
    return re.sub(r"\s+", " ", t).strip(" -,") or title


def make_headline(master: dict, target: Target) -> str:
    from ..keywords import resume_text
    facts_norm = norm(resume_text(master))
    core = core_title(target.title)
    # only use the job's title when every skill word in it is something the candidate has
    words_ok = all(has_term(facts_norm, k.term) for k in target.keywords if "title" in k.sections)
    head = core if words_ok else (master.get("headline") or core_title(
        ((master.get("experience") or [{}])[0]).get("title", "")) or core)
    have = [k.term for k in target.keywords if has_term(facts_norm, k.term) and norm(k.term) not in norm(head)][:3]
    return f"{head} | {' · '.join(have)}" if have else head


def fallback_summary(master: dict, kws: list[Keyword]) -> str:
    from ..keywords import resume_text
    facts = norm(resume_text(master))
    have = [k.term for k in kws if has_term(facts, k.term)][:5]
    ed = (master.get("education") or [{}])[0]
    cred = ed.get("credential") or ""
    exp = master.get("experience") or []
    parts = []
    if cred:
        parts.append(f"{cred} {'student' if str(ed.get('end', '')).lower() in ('present', '') else 'graduate'}")
    elif exp:
        parts.append(exp[0].get("title", "Professional"))
    s = (parts[0] if parts else "Candidate")
    if exp:
        s += f" with experience at {', '.join(dict.fromkeys(e.get('company', '') for e in exp[:3] if e.get('company')))}"
    if have:
        s += f", skilled in {', '.join(have)}"
    return s + "."


def contact_line(contact: dict, include_portfolio: bool = True) -> str:
    city = ", ".join(x for x in [contact.get("city"), contact.get("province")] if isinstance(x, str) and x)
    parts = [contact.get("email"), contact.get("phone"), city, contact.get("linkedin"), contact.get("github")]
    if include_portfolio and contact.get("portfolio"):
        parts.append(f"Portfolio: {contact['portfolio']}")
    return " | ".join(p for p in parts if p)


def to_sections(doc: ResumeDoc) -> list[dict]:
    out = []
    for key in doc.order:
        h = HEADINGS[key]
        if key == "summary" and doc.summary:
            out.append({"kind": "summary", "heading": h, "text": doc.summary})
        elif key == "skills" and doc.skill_groups:
            out.append({"kind": "skills", "heading": h, "groups": doc.skill_groups})
        elif key in ("experience", "projects", "volunteer", "education"):
            its = [it for it in doc.items.get(key, []) if it.bullets or key in ("education", "experience")]
            if its:
                heading = "Clinical Experience" if key == "experience" and doc.layout == "healthcare" else h
                out.append({"kind": "items", "heading": heading, "entries": [
                    {"head": it.head, "sub": it.sub, "dates": it.dates, "bullets": [b.text for b in it.bullets]}
                    for it in its]})
        elif key == "licences" and (doc.licences or doc.certifications):
            out.append({"kind": "list", "heading": h, "entries": doc.licences or doc.certifications})
        elif key == "certifications" and doc.certifications and \
                not (doc.layout == "healthcare" and not doc.licences):   # never list the same items twice
            out.append({"kind": "list", "heading": h, "entries": doc.certifications})
        elif key == "tickets" and doc.certifications:
            out.append({"kind": "list", "heading": h, "entries": doc.certifications})
        elif key == "tools" and doc.tools:
            out.append({"kind": "list", "heading": h, "entries": [", ".join(doc.tools)]})
        elif key == "availability" and doc.availability:
            out.append({"kind": "text", "heading": h, "text": doc.availability})
    return out


def drop_lowest(doc: ResumeDoc) -> bool:
    """Remove the least relevant bullet (or, when none are left, the least relevant item).
    Returns False when nothing more can be dropped."""
    cands = []
    for kind, it, b in doc.all_bullets():
        if kind == "education":
            continue
        cands.append((b.score - (0.5 if kind == "projects" else 0), kind, it, b))
    multi = [c for c in cands if len(c[2].bullets) > 1]
    pool = multi or cands
    if pool:
        _, kind, it, b = min(pool, key=lambda c: c[0])
        it.bullets.remove(b)
        if not it.bullets and kind in ("projects", "volunteer"):
            doc.items[kind].remove(it)
        return True
    for kind in ("volunteer", "projects", "experience"):
        if len(doc.items.get(kind, [])) > (1 if kind == "experience" else 0):
            doc.items[kind].remove(min(doc.items[kind], key=lambda i: i.score))
            return True
    return False

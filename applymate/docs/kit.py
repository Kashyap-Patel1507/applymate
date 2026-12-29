"""Personal resume rules, checks on Claude's writing, and the extra files made for each opening.

profile.yaml may hold, per person:
  resume_rules:
    never_include: ["data entry"]                  # jobs or projects whose name contains this are left out
    under_experience: {TASK: Beta Labs}         # projects that belong to a job, not under Projects
    experience_order: [Acme, Beta Labs]    # default: newest first
    leave_out_sections: [volunteer]                # also: projects, licences_certifications
Their free-text instructions for Claude are in resume_prompt.md.
"""
from __future__ import annotations

import copy
import io
import re

from ..keywords import has_term
from ..util import norm
from .honesty import IMPLIED, Facts, _strings, implied, numbers_in, unsupported
from .resume_model import Bullet, Item, ResumeDoc, fmt_date
from .resume_sections import skill_names

FORBIDDEN = re.compile(r"\b(relocat\w*|available (to (start|begin|join)|from|immediately|for (a|an|the)\b)|"
                       r"my availability|start date|start immediately)\b", re.I)
LINKEDIN = re.compile(r"^(?:https?://)?(?:[a-z]{2,3}\.)?linkedin\.com/in/([\w%-]{2,100})/?(?:[?#].*)?$", re.I)
WORDS = (300, 400)


def linkedin_link(value: str) -> str | None:
    """'https://www.linkedin.com/in/sam/' -> 'linkedin.com/in/sam'; None when it isn't a profile link."""
    m = LINKEDIN.match((value or "").strip())
    return f"linkedin.com/in/{m.group(1)}" if m else None


# ------------------------------------------------------------------ the person's rules
def _key(s) -> str:
    return norm(re.sub(r"[_-]+", " ", str(s or "")))


def apply_rules(master: dict, rules: dict | None) -> dict:
    """A copy of the master resume with the person's own rules applied."""
    m = copy.deepcopy(master)
    rules = rules if isinstance(rules, dict) else {}
    never = [_key(x) for x in rules.get("never_include") or [] if _key(x)]

    def banned(e: dict) -> bool:
        names = " ".join(_key(e.get(k)) for k in ("name", "title", "company", "organization", "link"))
        return any(re.search(rf"\b{re.escape(n)}\b", names) for n in never)
    for kind in ("experience", "projects", "volunteer"):
        m[kind] = [e for e in m.get(kind) or [] if not banned(e)]
    for section in rules.get("leave_out_sections") or []:
        if section in ("volunteer", "projects", "licences_certifications", "awards"):
            m[section] = []
    for pattern, company in (rules.get("under_experience") or {}).items():
        job = next((e for e in m["experience"] if _key(company) in _key(e.get("company"))), None)
        mine = [p for p in m["projects"] if _key(pattern) in _key(p.get("name"))]
        m["projects"] = [p for p in m["projects"] if p not in mine]
        if job is not None and mine:
            job["evidence"] = [{k: p[k] for k in ("name", "tech", "bullets") if p.get(k)} for p in mine]
    order = [_key(x) for x in rules.get("experience_order") or []]
    for e in m["experience"] if order else []:
        e["rank"] = next((i for i, o in enumerate(order) if o in _key(e.get("company"))), len(order))
    return m


# ------------------------------------------------------------------ checking what Claude wrote
class Checker:
    def __init__(self, master: dict, facts: Facts, job_keywords: list[str], jd: str, exempt: list[str]):
        self.m, self.facts, self.jk, self.exempt = master, facts, job_keywords, exempt
        self.jd_numbers = numbers_in(jd)
        self.jd = norm(jd)
        self.tools = [s for s in skill_names(master.get("skills") or {}) if len(norm(s)) > 1] \
            if isinstance(master.get("skills"), dict) else []

    def entry(self, eid: str) -> dict | None:
        m = re.fullmatch(r"\[?([ep])(\d+)\]?", eid.strip())
        rows = self.m.get({"e": "experience", "p": "projects"}[m.group(1)]) or [] if m else []
        return rows[int(m.group(2))] if m and int(m.group(2)) < len(rows) else None

    def bullet(self, text: str, entry: dict) -> str | None:
        """Why this bullet can't be used, or None when it is fine."""
        own = "\n".join(_strings(entry))
        extra = numbers_in(text) - numbers_in(own)
        if extra:
            return f"number not in this entry: {', '.join(sorted(extra))}"
        bad = unsupported(text, self.facts, self.jk)
        if bad:
            return f"not in the record: {', '.join(bad)}"
        n, t = norm(own), norm(text)
        n = norm("\n".join([own, *implied(n)]))
        elsewhere = [s for s in dict.fromkeys([*self.tools, *(x for x, _ in IMPLIED)]) if has_term(t, s) and not has_term(n, s)]
        if elsewhere:
            return f"not part of this entry: {', '.join(elsewhere)}"
        if FORBIDDEN.search(text):
            return "availability or relocation line"
        return "too long" if len(text) > 330 else None

    def sentence(self, text: str) -> str | None:
        if FORBIDDEN.search(text):
            return "availability or relocation line"
        bad = unsupported(text, self.facts, self.jk, exempt=self.exempt)
        if not bad:
            return None
        # what the employer does may be described in the posting's own terms, but not claimed
        claims = re.search(r"\b(I|my|me|mine|I've|I'm)\b", re.sub(r"\bI (want|would|am (applying|drawn|interested)|"
                           r"admire|like|chose|look forward)\b", "", text))
        known = all((b[7:] in self.jd_numbers) if b.startswith("number:") else
                    (not b.startswith("licence:") and has_term(self.jd, b)) for b in bad)
        return None if known and not claims else f"not in the record: {', '.join(bad)}"


def clean(line) -> str:
    return re.sub(r"\s+", " ", re.sub(r"^[\s•*-]+", "", str(line or ""))).strip()


def check_plan(plan: dict, ck: Checker) -> tuple[dict, list[str]]:
    """Keep only lines that pass. Returns (checked plan, problems to fix)."""
    ok: dict = {"experience": {}, "projects": {}, "cover_letter": [], "skills": []}
    problems: list[str] = []
    for kind in ("experience", "projects"):
        for row in plan.get(kind) or []:
            eid = str(row.get("id") or "").strip("[] ")
            e = ck.entry(eid)
            if e is None or eid[0] != kind[0]:
                continue
            keep = ok[kind].setdefault(eid, [])
            for b in map(clean, row.get("bullets") or []):
                why = ck.bullet(b, e) if b else "empty"
                if why:
                    problems.append(f'{eid}: "{b[:90]}" ({why})')
                elif norm(b) not in map(norm, keep):
                    keep.append(b)
    for i, e in enumerate(ck.m.get("experience") or []):
        n = len(ok["experience"].get(f"e{i}", []))
        if n < 4:
            problems.append(f"e{i} ({e.get('company')}): {n} usable bullets; at least 4 are needed")
    resume_words = [set(_shingles(b)) for k in ("experience", "projects") for v in ok[k].values() for b in v]
    for p in plan.get("cover_letter") or []:
        good = []
        for s in re.split(r"(?<=[.!?])\s+", clean(p)):
            why = ck.sentence(s)
            if why:
                problems.append(f'cover letter: "{s[:90]}" ({why})')
            else:
                good.append(s)
                if any(set(_shingles(s)) & w for w in resume_words):
                    problems.append(f'cover letter: "{s[:90]}" (copies a resume bullet)')
        if good:
            ok["cover_letter"].append(" ".join(good))
    n = sum(len(p.split()) for p in ok["cover_letter"])
    if not WORDS[0] <= n <= WORDS[1] or len(ok["cover_letter"]) != 4:
        problems.append(f"cover letter: {len(ok['cover_letter'])} usable paragraphs, {n} words; "
                        f"needs 4 paragraphs and {WORDS[0]} to {WORDS[1]} words")
    have = {norm(s): s for v in (ck.m.get("skills") or {}).values() for s in v} \
        if isinstance(ck.m.get("skills"), dict) else {}
    for g in plan.get("skills") or []:
        items = list(dict.fromkeys(have[norm(x)] for x in g.get("items") or [] if norm(x) in have))
        if items and clean(g.get("group")) and not unsupported(g["group"], ck.facts, ck.jk):
            ok["skills"].append({"name": clean(g["group"]), "items": items})
    ok["gaps"] = [clean(g) for g in plan.get("gaps") or [] if clean(g)][:12]
    return ok, problems


def is_short(ok: dict, master: dict) -> bool:
    """Whether the checked lines are too few to use. One bad line that was left out is not worth a second round."""
    words = sum(len(p.split()) for p in ok["cover_letter"])
    return len(ok["cover_letter"]) != 4 or not WORDS[0] <= words <= WORDS[1] or \
        any(len(ok["experience"].get(f"e{i}", [])) < 4 for i in range(len(master.get("experience") or [])))


def merge(first: dict, fixes: dict) -> dict:
    """The first draft with only the corrected parts replaced."""
    out = dict(first)
    for kind in ("experience", "projects"):
        new = {str(r.get("id") or "").strip("[] "): r for r in fixes.get(kind) or [] if r.get("bullets")}
        old = [str(r.get("id") or "").strip("[] ") for r in first.get(kind) or []]
        out[kind] = [new.get(i, r) for i, r in zip(old, first.get(kind) or [])] + [r for i, r in new.items() if i not in old]
    out["cover_letter"] = fixes.get("cover_letter") or first.get("cover_letter") or []
    return out


def add_proven(doc: ResumeDoc, keywords: list, facts: Facts) -> None:
    """List every skill of the posting that the person has, in the posting's own spelling."""
    listed = norm("\n".join(s for g in doc.skill_groups for s in [g["name"], *g["items"]]))
    mine = norm("\n".join([*facts.terms, *facts.implied]))
    more = [k.term for k in keywords if has_term(mine, k.term) and not has_term(listed, k.term)]
    if more:
        doc.skill_groups = [*doc.skill_groups, {"name": "Other knowledge", "items": list(dict.fromkeys(more))}]


def _shingles(s: str, n: int = 9) -> list[str]:
    w = norm(s).split()
    return [" ".join(w[i:i + n]) for i in range(len(w) - n + 1)]


def better(a: dict, b: dict) -> dict:
    """The more complete of two checked plans, part by part."""
    out = dict(b)
    for kind in ("experience", "projects"):
        out[kind] = {k: max((b[kind].get(k, []), a[kind].get(k, [])), key=len) for k in {**b[kind], **a[kind]}}
    fits = lambda p: (len(p["cover_letter"]) == 4, -abs(sum(len(x.split()) for x in p["cover_letter"]) - 350))
    out["cover_letter"] = max((b, a), key=fits)["cover_letter"]
    return out


def use_plan(doc: ResumeDoc, ok: dict) -> None:
    """Put the checked lines into the resume. Entries Claude left short keep their original facts."""
    for kind in ("experience", "projects"):
        for it in doc.items.get(kind, []):
            new = ok[kind].get(it.id) or []
            if new:
                rest = it.bullets if kind == "experience" and len(new) < 3 else []
                it.bullets = [Bullet(f"{it.id}.n{i}", b, b, 100.0 - i) for i, b in enumerate(new)] + \
                    [Bullet(b.id, b.text, b.original, -1.0 - i) for i, b in enumerate(rest)]
    rank = {k: i for i, k in enumerate(ok["projects"]) if ok["projects"][k]}
    if len(rank) >= 2:
        doc.items["projects"] = sorted((it for it in doc.items["projects"] if it.id in rank), key=lambda it: rank[it.id])
        for it in doc.items["projects"]:
            it.score = 100.0 - rank[it.id]
    if len(ok["skills"]) >= 3:
        doc.skill_groups = ok["skills"][:6]


# ------------------------------------------------------------------ extra files
def form_fields(doc: ResumeDoc, master: dict) -> dict:
    """What online application forms ask for, field by field."""
    jobs = []
    for it in doc.items.get("experience", []):
        e = master["experience"][int(it.id[1:])]
        jobs.append({"title": e.get("title") or "", "company": e.get("company") or "", "location": e.get("city") or "",
                     "from": fmt_date(e.get("start") or e.get("date")), "to": fmt_date(e.get("end") or e.get("date") or "Present"),
                     "bullets": "\n".join(f"• {b.text}" for b in it.bullets)})
    skills = master.get("skills") or {}
    every = [s for v in skills.values() for s in v] if isinstance(skills, dict) else list(skills)
    first = [s for g in doc.skill_groups for s in g["items"]]
    return {"jobs": jobs, "skills": ", ".join(dict.fromkeys([*first, *every]))}


def form_markdown(f: dict) -> str:
    out = ["# Copy and paste into the application form", ""]
    for j in f["jobs"]:
        out += [f"## {j['title']}, {j['company']}", ""]
        for k in ("title", "company", "location", "from", "to", "bullets"):
            out += [f"**{k.capitalize()}**", "```", j[k], "```", ""]
    return "\n".join(out + ["## Skills", "```", f["skills"], "```", ""])


def wants_one_file(jd: str) -> bool:
    return bool(re.search(r"\b(one|single|combined|1)\s+(pdf|file|document|attachment)\b|as (one|a single) \w+ ?(pdf|file|document)",
                          jd or "", re.I))


def join_pdfs(*pdfs: bytes) -> bytes:
    from pypdf import PdfReader, PdfWriter
    w = PdfWriter()
    for p in pdfs:
        for page in PdfReader(io.BytesIO(p)).pages:
            w.add_page(page)
    b = io.BytesIO()
    w.write(b)
    return b.getvalue()


def page_problems(pdf: bytes, headings: list[str], lines: list[str], pages: int) -> list[str]:
    """Exact page count, no heading alone at the bottom of a page, nothing missing from the page."""
    from pypdf import PdfReader
    text = [p.extract_text() or "" for p in PdfReader(io.BytesIO(pdf)).pages]
    out = [] if len(text) == pages else [f"{len(text)} pages instead of {pages}"]
    heads = {norm(h) for h in headings}
    for n, t in enumerate(text, 1):
        rows = [r for r in t.splitlines() if r.strip()]
        if rows and norm(rows[-1]) in heads:
            out.append(f"heading alone at the bottom of page {n}")
    squash = lambda s: re.sub(r"\W+", "", s).lower()
    whole = squash("".join(text))
    out += [f"cut off: {x[:60]}" for x in lines if squash(x) not in whole]
    return out


def _docx():
    from docx import Document
    from docx.oxml.ns import qn
    from docx.shared import Inches, Pt
    d = Document()
    st = d.styles["Normal"]
    st.font.name = "Arial"
    st.element.rPr.rFonts.set(qn("w:eastAsia"), "Arial")
    st.paragraph_format.space_after = Pt(2)
    st.paragraph_format.space_before = Pt(0)
    s = d.sections[0]
    s.page_width, s.page_height = Inches(8.5), Inches(11)
    return d, s, st


def _save(d, title: str, author: str) -> bytes:
    d.core_properties.title, d.core_properties.author, d.core_properties.comments = title, author, ""
    b = io.BytesIO()
    d.save(b)
    return b.getvalue()


def resume_docx(name: str, contact: str, sections: list[dict], font: float, margin: float,
                headline: str = "") -> bytes:
    """The same resume as an editable Word file: one column, real headings, no tables."""
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Inches, Pt, RGBColor
    d, s, st = _docx()
    st.font.size = Pt(font)
    s.left_margin = s.right_margin = s.top_margin = s.bottom_margin = Inches(margin)
    h1 = d.styles["Heading 1"]
    h1.font.name, h1.font.size, h1.font.bold, h1.font.color.rgb = "Arial", Pt(11.5), True, RGBColor(0, 0, 0)
    h1.element.rPr.rFonts.set(qn("w:asciiTheme"), "")
    for a in ("asciiTheme", "hAnsiTheme", "eastAsiaTheme", "cstheme"):
        h1.element.rPr.rFonts.attrib.pop(qn(f"w:{a}"), None)
    h1.paragraph_format.space_before, h1.paragraph_format.space_after = Pt(8), Pt(3)
    h1.paragraph_format.keep_with_next = True
    r = d.add_paragraph().add_run(name)
    r.bold, r.font.size = True, Pt(17)
    if headline:
        d.add_paragraph().add_run(headline).bold = True
    d.add_paragraph(contact)

    def bullet(text: str):
        p = d.add_paragraph(text, style="List Bullet")
        p.paragraph_format.space_after = Pt(1.5)
    for sec in sections:
        h = d.add_paragraph(sec["heading"], style="Heading 1")
        edge = OxmlElement("w:pBdr")
        line = OxmlElement("w:bottom")
        for k, v in (("val", "single"), ("sz", "6"), ("space", "1"), ("color", "000000")):
            line.set(qn(f"w:{k}"), v)
        edge.append(line)
        h._p.get_or_add_pPr().append(edge)
        if sec["kind"] == "skills":
            for g in sec["groups"]:
                p = d.add_paragraph()
                p.add_run(f"{g['name']}: ").bold = True
                p.add_run(", ".join(g["items"]))
        elif sec["kind"] == "list":
            for x in sec["entries"]:
                bullet(x)
        elif sec["kind"] == "items":
            for it in sec["entries"]:
                p = d.add_paragraph()
                p.add_run(it["line"]).bold = True
                p.paragraph_format.keep_with_next = bool(it["sub"] or it["bullets"])
                p.paragraph_format.space_before = Pt(3)
                if it["sub"]:
                    d.add_paragraph(it["sub"])
                for b in it["bullets"]:
                    bullet(b)
        else:
            d.add_paragraph(sec["text"])
    return _save(d, f"{name} - Resume", name)


def cover_docx(name: str, blocks: list[tuple[str, bool]], font: float, margin: float) -> bytes:
    """blocks: (text, bold) paragraphs after the name; a newline in the text is a line break."""
    from docx.shared import Inches, Pt
    d, s, st = _docx()
    st.font.size = Pt(font)
    st.paragraph_format.space_after = Pt(9)
    s.left_margin = s.right_margin = s.top_margin = s.bottom_margin = Inches(margin)
    p = d.add_paragraph()
    r = p.add_run(name)
    r.bold, r.font.size = True, Pt(14)
    p.paragraph_format.space_after = Pt(2)
    for text, bold in blocks:
        d.add_paragraph().add_run(text).bold = bold
    return _save(d, f"{name} - Cover Letter", name)

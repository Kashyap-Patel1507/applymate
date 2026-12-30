"""Build the application kit for one opening: a 1-page and a 2-page resume and a cover letter (PDF and
Word), copy-and-paste form fields, the job description and match_notes.md.

Pipeline: target (from data/jd/<id>.md + keywords) -> the person's own rules -> Claude writes the lines
(when available; every line is checked against their record, with one round of corrections) or their own
bullets ranked by relevance -> fit to exactly 1 and 2 pages (never below 10.5pt) -> parse, page and
honesty checks on the finished PDFs -> files + DB record.
"""
from __future__ import annotations

import copy
import json
import re
from dataclasses import replace
from datetime import date
from pathlib import Path

from ..classify import CITIES, PROV_LOOKUP
from ..config import Settings, load_fields
from ..db import DB
from ..keywords import Keyword, coverage, extract_keywords, has_term, resume_terms, resume_text
from ..logging_setup import get_logger
from ..profiles import Profile
from ..store import read_jd
from ..tracker import mark_saved_if_new
from ..util import norm, now_iso, safe_name
from . import kit, llm
from .ats_check import ParseReport, check_pdf
from .cover import job_label, role_focus, rule_cover_letter, salutation, title_with_label
from .honesty import COMMON_WORDS, Facts, unsupported
from .render import html_to_pdf, last_page_fill, page_count, render_html
from .resume_model import (HEADINGS, ResumeDoc, Target, all_dates, build_resume, contact_line,
                           drop_lowest, page_limit_for, relevance, to_sections)

log = get_logger("builder")

NOT_SKILLS = COMMON_WORDS | {"location", "recruitment", "deadline", "salary", "note", "job", "id", "ms", "st", "coo", "cio", "cto", "cmo", "chro", "amazon"}       # AWS is counted by its own name


def _shouted(term: str, jd: str) -> bool:
    """Capitals that are no skill: an ordinary word in a heading ("CENTRE"), or a code such as "ET27"."""
    return term.isupper() and len(term) > 1 and (bool(re.fullmatch(r"[A-Z]{2}\d{2}", term)) or
                                                 len(term) > 4 and bool(re.search(rf"\b{re.escape(term.lower())}\b", jd)))


class TailorError(Exception):
    pass


def load_target(settings: Settings, db: DB, profile: Profile, job_id: int) -> Target:
    job = db.one("SELECT * FROM jobs WHERE id=?", (job_id,))
    if not job:
        raise TailorError(f"job {job_id} not found")
    jd = read_jd(job)
    if not jd:
        raise TailorError(f"no job description stored for job {job_id} (data/jd/{job_id}.md)")
    body = jd.split("\n---\n", 1)[-1]
    master = profile.master_resume()
    fields = load_fields(settings)
    kws = extract_keywords(job["title"], body, resume_terms(master) + list(profile.data.get("skills") or []),
                           {k: v for k, v in fields.items() if k == job.get("field")}, limit=45)     # "store" is no skill in a software job
    # the employer's name, the city and layout words are not skills
    company = set(norm(job["company"]).split())
    kws = [k for k in kws if norm(k.term) not in company and norm(k.term) not in CITIES
           and norm(k.term) not in PROV_LOOKUP and norm(k.term) not in NOT_SKILLS and not _shouted(k.term, body)][:30]
    req = [c["name"] for c in (job.get("credentials") or []) if c.get("required")]
    t = Target(job_id=job_id, title=job["title"], company=job["company"], city=job.get("city"),
               job_type=job.get("job_type") or "full-time", seniority=job.get("seniority") or "junior",
               field=job.get("field") or "other", term_start=job.get("term_start"),
               term_lengths=job.get("term_lengths") or [], keywords=kws, required_creds=req,
               hiring_manager=job.get("hiring_manager"), jd_md=body, req_id=str(job.get("req_id") or ""))
    t.page_limit = page_limit_for(t)
    return t


def unproven(settings: Settings, db: DB, profile: Profile, job_id: int) -> list[str]:
    """Skills the posting asks for that the person's record doesn't show."""
    try:
        t = load_target(settings, db, profile, job_id)
    except TailorError:
        return []
    facts = Facts(profile.master_resume())
    return [k.term for k in t.keywords if not facts.has(k.term)]


def output_paths(profile: Profile, t: Target) -> dict:
    contact = profile.master_resume().get("contact") or {}
    name = (contact.get("name") or profile.name or profile.id).split()
    first, last = (name[0], name[-1]) if len(name) > 1 else (name[0] if name else "Candidate", "")
    comp = safe_name(t.company, 60)
    folder = profile.applications_dir / comp / f"{safe_name(t.title, 70)}_{t.job_id}"
    stem = "_".join(x for x in [safe_name(first, 30), safe_name(last, 30)] if x).replace(" ", "_")
    comp_u = safe_name(t.company, 30).replace(" ", "_")
    out = {"folder": folder}
    for key, name in KIT_FILES.items():
        out[key] = folder / name.format(stem=stem, company=comp_u)
    return out


# every file of a kit; the dashboard finds them by these endings
KIT_FILES = {
    "resume": "{stem}_Resume_{company}_1pg.pdf", "resume_docx": "{stem}_Resume_{company}_1pg.docx",
    "resume2": "{stem}_Resume_{company}_2pg.pdf", "resume2_docx": "{stem}_Resume_{company}_2pg.docx",
    "cover": "{stem}_CoverLetter_{company}.pdf", "cover_docx": "{stem}_CoverLetter_{company}.docx",
    "combined": "{stem}_Application_{company}.pdf", "jd": "job_description.md",
    "form": "application_form.md", "form_json": "application_form.json", "notes": "match_notes.md",
}


# ----------------------------------------------------------------------------- rendering
def _fit_centered(doc: ResumeDoc, t: Target, draw, rules: dict | None) -> tuple[bytes, float, float]:
    """Exactly one or two pages: the four best projects first, then more content while the last page is short."""
    proj = doc.items.get("projects") or []
    spare = sorted(proj, key=lambda it: -it.score)[4:]
    doc.items["projects"] = [it for it in proj if it not in spare]
    if t.page_limit == 1:
        for it in doc.items.get("experience", []) + doc.items["projects"]:
            it.bullets = sorted(it.bullets, key=lambda b: -b.score)[:3]
    sizes = [(11.0, 0.75), (11.0, 0.6), (10.5, 0.6), (10.5, 0.5), (10.0, 0.5)]

    def fit():
        for font, margin in sizes[:-1] if t.page_limit > 1 else sizes[2:]:
            pdf = draw(font, margin)
            if page_count(pdf) <= t.page_limit:
                return pdf, font, margin
        font, margin = sizes[-1]
        for _ in range(80):
            pdf = draw(font, margin)
            if page_count(pdf) <= t.page_limit or not drop_lowest(doc, t.page_limit):
                break
        return pdf, font, margin
    out = fit()
    while t.page_limit > 1 and spare and (page_count(out[0]) < 2 or last_page_fill(out[0]) < 0.75):
        doc.items["projects"].append(spare.pop(0))
        kit.order_projects(doc, rules)
        out = fit()
    return out


def render_resume(settings: Settings, doc: ResumeDoc, t: Target, rules: dict | None = None) -> tuple[bytes, float, float]:
    """Render and fit to the page limit: try 11pt/0.75in, then 10.5pt/0.5in (never smaller),
    then drop lowest-relevance bullets until it fits. Returns (pdf, font size, margin)."""
    def draw(font: float = 10.5, margin: float = 0.5) -> bytes:
        return html_to_pdf(render_html(settings.templates_dir, "resume.html", resume_ctx(doc, t, font, margin, settings.templates_dir / "fonts")))

    if doc.style == "centered":
        return _fit_centered(doc, t, draw, rules)
    for font, margin in [(11.0, 0.75), (10.5, 0.6), (10.5, 0.5)]:
        pdf = draw(font, margin)
        if page_count(pdf) <= t.page_limit:
            return pdf, font, margin
    before = {it.id: list(it.bullets) for items in doc.items.values() for it in items}
    room = 14 * t.page_limit         # more bullets than this never fit, so don't draw those versions
    while sum(len(it.bullets) for k in ("projects", "experience", "volunteer") for it in doc.items.get(k, [])) > room:
        if not drop_lowest(doc, t.page_limit):
            break
    for _ in range(200):
        pdf = draw()
        if page_count(pdf) <= t.page_limit or not drop_lowest(doc, t.page_limit):
            break
    # whole entries go in one step, so there can be room left: put the best dropped bullets back
    spare = sorted(((b.score, it, b) for k in ("projects", "experience") for it in doc.items.get(k, [])
                    for b in before.get(it.id, []) if b not in it.bullets), key=lambda x: -x[0])
    misses = 0
    for _, it, b in spare:
        if misses == 3 or page_count(pdf) > t.page_limit:
            break
        if len(it.bullets) >= (3 if t.page_limit == 1 else 5):
            continue
        it.bullets.append(b)
        pdf2 = draw()
        if page_count(pdf2) <= t.page_limit:
            pdf = pdf2
        else:
            it.bullets.remove(b)
            misses += 1
    return pdf, 10.5, 0.5


def resume_ctx(doc: ResumeDoc, t: Target, font: float, margin: float, fonts: Path | None = None) -> dict:
    return {"contact": doc.contact, "headline": doc.headline, "contact_line": contact_text(doc),
            "centered": doc.style == "centered", "fonts": fonts.resolve().as_uri() if fonts else "",
            "sections": to_sections(doc), "target": t, "font_pt": font, "margin": margin}


def contact_text(doc: ResumeDoc) -> str:
    """The contact line; in the centered style two lines: place, phone and email, then the links."""
    if doc.style != "centered":
        return contact_line(doc.contact)
    c = doc.contact
    place = ", ".join(str(c[k]) for k in ("city", "province", "country") if c.get(k))
    links = [c.get("linkedin"), c.get("github"), c.get("portfolio") and re.sub(r"^(?!https?://)", "https://", c["portfolio"])]
    return "\n".join(" | ".join(x for x in row if x) for row in ([place, c.get("phone"), c.get("email")], links) if any(row))


def starts_too_early(t: Target, rules: dict | None) -> str | None:
    """Why no documents are made, when the job starts before the person's earliest month."""
    first, start = str((rules or {}).get("earliest_start") or "")[:7], str(t.term_start or "")[:7]
    if not (re.fullmatch(r"\d{4}-\d\d", first) and re.fullmatch(r"\d{4}-\d\d", start) and start < first):
        return None
    say = lambda s: date(int(s[:4]), int(s[5:]), 1).strftime("%B %Y")
    return f"This job starts in {say(start)}, before your earliest start of {say(first)}, so no resume was built. You can change that month on your Profile page."


def re_line(t: Target) -> str:
    return title_with_label(t) + (f" (Req ID {t.req_id})" if t.req_id else "")


def render_cover(settings: Settings, doc: ResumeDoc, t: Target, paras: list[str]) -> tuple[bytes, bytes]:
    """The letter as (pdf, docx), on exactly one page."""
    recipient, sal = salutation(t)
    today = date.today().strftime("%B %d, %Y").replace(" 0", " ")
    ctx = {"contact": doc.contact, "contact_line": contact_line(doc.contact), "target": t, "date": today,
           "recipient": recipient, "salutation": sal, "paragraphs": paras, "re_line": re_line(t)}
    for font, margin in ((11, 0.9), (10.5, 0.8), (10.5, 0.6)):
        pdf = html_to_pdf(render_html(settings.templates_dir, "cover_letter.html", {**ctx, "font_pt": font, "margin": margin}))
        if page_count(pdf) == 1:
            break
    name = doc.contact.get("name") or ""
    blocks = [(ctx["contact_line"], False), (today, False),
              ("\n".join(x for x in (recipient, t.company, t.city) if x), False), (f"Re: {ctx['re_line']}", True),
              (sal, False), *((p, False) for p in paras), (f"Sincerely,\n{name}", False)]
    return pdf, kit.cover_docx(name, blocks, font, margin)


def boost_with_real_content(doc: ResumeDoc, master: dict, t: Target, missing_have: list[str]) -> bool:
    """Retry step: bring back real bullets/projects/skills that contain missing keywords."""
    changed = False
    fresh = build_resume(master, t, doc.layout if doc.layout != "student" else "professional")
    want = [k for k in t.keywords if k.term in missing_have]
    for kind in ("experience", "projects", "volunteer"):
        have_ids = {b.id for _, _, b in doc.all_bullets()}
        for it in fresh.items.get(kind, []):
            for b in it.bullets:
                if b.id in have_ids:
                    continue
                if any(has_term_text(b.text, k.term) for k in want):
                    target_item = next((x for x in doc.items.get(kind, []) if x.id == it.id), None)
                    if target_item is None:
                        target_item = it
                        target_item.bullets = []
                        doc.items.setdefault(kind, []).append(target_item)
                    b.score = relevance(b.text, t.keywords) + 5
                    target_item.bullets.append(b)
                    changed = True
    return changed


def has_term_text(text: str, term: str) -> bool:
    return has_term(norm(text), term)


# ----------------------------------------------------------------------------- main
def ask_claude(settings: Settings, profile: Profile, t: Target, master: dict, facts: Facts,
               extra: str) -> tuple[dict, list[str]]:
    """Claude's lines for this opening, checked, with one round of corrections. -> (plan, notes)"""
    ck = kit.Checker(master, facts, [k.term for k in t.keywords], t.jd_md,
                     [title_with_label(t), t.title, t.company, t.city or "", t.req_id])
    system, user = llm.build_prompt(
        settings.prompts_dir, company=t.company, title=t.title, req_id=t.req_id, job_type=t.job_type,
        location=t.city or "see posting", hiring_manager=t.hiring_manager,
        keywords="\n".join(f"- {k.term}{' (must)' if k.must else ''}" for k in t.keywords),
        have=", ".join(k.term for k in t.keywords if facts.has(k.term)),
        missing=", ".join(k.term for k in t.keywords if not facts.has(k.term)),
        rules=profile.resume_prompt()[:8000], jd=t.jd_md[:24000], master=llm.master_with_ids(master),
        voice=profile.cover_letter_base()[:3000], extra=extra)
    model = settings.get("tailoring", "model", default="claude-opus-5-5")
    effort = settings.get("tailoring", "effort", default="medium")
    raw = llm.call_claude(system, user, model, effort, settings=settings)
    plan, problems = kit.check_plan(raw, ck)
    if not kit.is_short(plan, master):
        return plan, [f"Left out by the checks: {p}" for p in problems if "copies a resume bullet" not in p]
    log.info("claude draft needs %d correction(s)", len(problems))
    fix = (f"{user}\n\n## Your first draft\n{json.dumps(raw, ensure_ascii=False)}\n\n## Problems the checker found\n"
           + "\n".join(f"- {p}" for p in problems[:40])
           + "\n\nReturn only what needs fixing: each experience or project entry with a problem (its id and all its bullets), and all 4 "
             "paragraphs of the cover letter only if the letter has a problem. Leave every other list empty.")
    try:
        second, left = kit.check_plan(kit.merge(raw, llm.call_claude(system, fix, model, effort, settings=settings)), ck)
        return kit.better(plan, second), [f"Left out or still short after corrections: {p}" for p in left]
    except llm.LLMUnavailable as e:
        return plan, [f"Corrections unavailable ({e})", *(f"Left out: {p}" for p in problems)]


def tailor_job(settings: Settings, db: DB, profile: Profile, job_id: int, force: bool = False,
               extra_instructions: str = "", use_llm: bool = True) -> dict:
    t = load_target(settings, db, profile, job_id)
    paths = output_paths(profile, t)
    existing = db.one("SELECT * FROM documents WHERE profile_id=? AND job_id=?", (profile.id, job_id))
    if existing and not force and all(paths[k].exists() for k in ("resume", "cover", "form_json")):
        mark_saved_if_new(db, profile.id, job_id)
        return {**existing, "reused": True}
    rules = profile.get("resume_rules")
    if early := starts_too_early(t, rules):
        raise TailorError(early)
    master = kit.apply_rules(profile.master_resume(), rules)
    contact = master.get("contact") or {}
    if not contact.get("name") or not contact.get("email"):
        raise TailorError("Add your name and email under Resume details on your Profile page")
    if not kit.linkedin_link(contact.get("linkedin") or ""):
        raise TailorError("Add your LinkedIn link on your Profile page first. Every resume needs it.")
    facts = Facts(master)
    field_layout = (load_fields(settings).get(t.field) or {}).get("layout", "professional")

    method, plan, notes = "rule-based", None, []
    if use_llm and settings.get("tailoring", "use_llm", default=True):
        if llm.backend(settings):
            try:
                plan, notes = ask_claude(settings, profile, t, master, facts, extra_instructions)
                method = "claude"
            except llm.LLMUnavailable as e:
                notes.append(f"Claude was not available ({e}), so your own bullets were used without rewriting.")
        else:
            notes.append("Claude is not set up, so your own bullets were used without rewriting.")

    # ---- the two resumes --------------------------------------------------------------------
    min_cov = float(settings.get("tailoring", "min_coverage", default=70))
    before_pct, _, _ = coverage(t.keywords, facts.text)
    made: dict[int, tuple[ResumeDoc, Target, bytes, float, float, ParseReport]] = {}
    for pages in (1, 2):
        tp = replace(t, page_limit=pages)
        doc = build_resume(master, tp, field_layout)
        tp.layout = t.layout = doc.layout
        if plan:
            kit.use_plan(doc, plan)
        kit.use_style(doc, master, rules, plan, t.keywords, pages)
        kit.add_proven(doc, t.keywords, facts)
        base = copy.deepcopy(doc)
        pdf, font, margin = render_resume(settings, doc, tp, rules)
        rep = _check_resume(doc, tp, pdf)
        want = [m for m in rep.missing if facts.has(m)]
        if not plan and rep.coverage < min_cov and want and boost_with_real_content(base, master, tp, want):
            pdf2, f2, m2 = render_resume(settings, base, tp, rules)
            rep2 = _check_resume(base, tp, pdf2)
            if rep2.coverage > rep.coverage and rep2.ok:
                doc, pdf, font, margin, rep = base, pdf2, f2, m2, rep2
        made[pages] = (doc, tp, pdf, font, margin, rep)
    if words := (plan or {}).get("keywords"):          # score against everything the posting names, not only the tools
        said = {norm(k.term) for k in t.keywords}
        every = t.keywords + [Keyword(w, 1.0, ["posting"], 1, False) for w in words if norm(w) not in said]
        for v in made.values():
            v[5].coverage, v[5].matched, v[5].missing = coverage(every, v[5].text)
        before_pct = coverage(every, facts.text)[0]
    doc, _, resume_pdf, _, _, rep = made[1]
    if made[2][5].pages != 2:
        del made[2]
        notes.append("No 2-page resume: your record has only enough content for one page. "
                     "Add projects or details to your profile to get one.")
    else:
        for it in made[2][0].items.get("experience", []):
            if len(it.bullets) < 4:
                notes.append(f"2-page resume: {it.head} has {len(it.bullets)} bullets, because your record has no more "
                             "facts for it. Add details to your profile to reach 4.")

    # ---- cover letter -----------------------------------------------------------------------
    paras = (plan or {}).get("cover_letter") or []
    claude_letter = sum(len(p.split()) for p in paras) >= 200
    if not claude_letter:
        paras = rule_cover_letter(doc, t, profile.cover_letter_base(), norm(facts.text))
        if plan:
            notes.append("Claude's letter did not pass the checks, so a plain template letter was used.")
    cover_pdf, cover_docx = render_cover(settings, doc, t, paras)
    crep = check_pdf(cover_pdf, must_contain=[contact["name"], contact["email"], t.company, t.title], ordered=[],
                     page_limit=1, keywords=t.keywords)
    crep.problems += kit.page_problems(cover_pdf, [], paras, 1)
    crep.ok = not crep.problems
    words = sum(len(p.split()) for p in paras)
    if not kit.WORDS[0] <= words <= kit.WORDS[1]:
        notes.append(f"The cover letter is {words} words; the target is {kit.WORDS[0]} to {kit.WORDS[1]}.")

    # ---- final honesty audit of the finished PDFs -------------------------------------------
    jk = [k.term for k in t.keywords]
    known = [*all_dates(master), *HEADINGS.values(), "Clinical Experience", "Work Experience", t.title, t.company]
    audit = sorted({x for v in made.values() for x in unsupported(v[5].text, facts, jk, exempt=known)})
    recipient, sal = salutation(t)
    # sentences that describe the employer in the posting's own words were checked one by one
    employer = [p for p in paras if claude_letter and unsupported(p, facts, jk)]
    caudit = unsupported(crep.text, facts, jk, exempt=[
        *employer, re_line(t), title_with_label(t), t.title, t.company, t.req_id, job_label(t), role_focus(t),
        recipient, sal, date.today().strftime("%B %d, %Y").replace(" 0", " "), t.city or ""])
    if audit or caudit:
        # Should never happen (all content is validated); fail loudly rather than ship it.
        raise TailorError(f"honesty audit failed: resume {audit} cover {caudit}")

    # ---- files ------------------------------------------------------------------------------
    name = contact["name"]
    form = kit.form_fields(made[max(made)][0], master)
    form["gaps"] = (plan or {}).get("gaps") or []
    files: dict[str, bytes | str] = {"cover": cover_pdf, "cover_docx": cover_docx}
    for pages, key in ((1, "resume"), (2, "resume2")):
        if pages in made:
            d, _, pdf, font, margin, _ = made[pages]
            files[key] = pdf
            files[f"{key}_docx"] = kit.resume_docx(name, contact_text(d), to_sections(d), font, margin,
                                                   headline=d.headline, centered=d.style == "centered")
    if kit.wants_one_file(t.jd_md):
        files["combined"] = kit.join_pdfs(cover_pdf, resume_pdf)
    missing_in_master = [m for m in rep.missing if facts.has(m)]
    dont_have = [m for m in rep.missing if not facts.has(m)] + \
        [f"licence: {c}" for c in t.required_creds if c not in facts.creds]
    form["gaps"] = form["gaps"] or [f"{g} (not in your record)" for g in dont_have[:10]]
    files |= {"jd": f"# {t.title}\n\n{t.company}\n\n{t.jd_md.strip()}\n", "form": kit.form_markdown(form)}
    form["files"] = {k: paths[k].name for k in files}
    files["form_json"] = json.dumps(form, ensure_ascii=False, indent=1)
    paths["folder"].mkdir(parents=True, exist_ok=True)
    for key in KIT_FILES:
        if key in files:
            v = files[key]
            paths[key].write_bytes(v if isinstance(v, bytes) else v.encode("utf-8"))
        elif key != "notes":
            paths[key].unlink(missing_ok=True)       # left over from an earlier build of this kit
    pj = db.one("SELECT score, flag_reasons_json FROM profile_jobs WHERE profile_id=? AND job_id=?",
                (profile.id, job_id)) or {}
    write_notes(paths["notes"], t, [v[5] for v in made.values()], crep, before_pct, missing_in_master,
                dont_have, form["gaps"], notes, method, pj)
    ok = crep.ok and all(v[5].ok for v in made.values())
    now = now_iso()
    db.x("INSERT INTO documents (profile_id, job_id, folder, resume_path, cover_path, notes_path, coverage,"
         " before_coverage, parse_ok, generated_at, method) VALUES (?,?,?,?,?,?,?,?,?,?,?)"
         " ON CONFLICT(profile_id, job_id) DO UPDATE SET folder=excluded.folder,"
         " resume_path=excluded.resume_path, cover_path=excluded.cover_path, notes_path=excluded.notes_path,"
         " coverage=excluded.coverage, before_coverage=excluded.before_coverage, parse_ok=excluded.parse_ok,"
         " generated_at=excluded.generated_at, method=excluded.method",
         (profile.id, job_id, str(paths["folder"]), str(paths["resume"]), str(paths["cover"]),
          str(paths["notes"]), rep.coverage, before_pct, int(ok), now, method))
    mark_saved_if_new(db, profile.id, job_id)
    return {"job_id": job_id, "folder": str(paths["folder"]), "resume_path": str(paths["resume"]),
            "cover_path": str(paths["cover"]), "notes_path": str(paths["notes"]),
            "coverage": rep.coverage, "before_coverage": before_pct, "parse_ok": ok,
            "pages": [*made, 1], "method": method, "generated_at": now, "reused": False, "notes": notes}


def kit_info(folder: str | Path | None) -> dict:
    """What a finished kit holds: form fields, gaps, and `files` as {key: path}."""
    f = Path(folder or "") / KIT_FILES["form_json"]
    if not folder or not f.is_file():
        return {}
    try:
        info = json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    info["files"] = {k: f.parent / Path(v).name for k, v in (info.get("files") or {}).items() if k in KIT_FILES}
    return info


def _check_resume(doc: ResumeDoc, t: Target, pdf: bytes) -> ParseReport:
    sections = to_sections(doc)
    headings = [s["heading"] for s in sections]
    c = doc.contact
    rep = check_pdf(pdf, must_contain=[c.get("name", ""), c.get("email", ""), c.get("linkedin", "")], ordered=headings,
                    page_limit=t.page_limit, keywords=t.keywords)
    lines = [x for s in sections for e in s.get("entries") or [] for x in
             ([e] if isinstance(e, str) else [e["line"], e["sub"], e.get("right"), e.get("sub_right"), e.get("note"), *e["bullets"]]) if x]
    rep.problems += [p for p in kit.page_problems(pdf, headings, lines, t.page_limit) if "instead of" not in p or rep.pages > t.page_limit]
    rep.ok = not rep.problems
    return rep


def write_notes(path: Path, t: Target, reps: list[ParseReport], crep: ParseReport, before: float,
                missing_in_master: list[str], dont_have: list[str], gaps: list[str], notes: list[str],
                method: str, pj: dict) -> None:
    rep = reps[0]
    lines = [
        f"# Match notes — {t.title} at {t.company}", "",
        f"- Job id: {t.job_id} | type: {t.job_type} | seniority: {t.seniority} | field: {t.field}",
        f"- Match score: {pj.get('score', '-')}",
        f"- Generated: {now_iso()} ({method}) | layout: {t.layout}", "",
        "## ATS keyword coverage", "",
        f"- **Tailored resume: {rep.coverage}%** (master resume before tailoring: {before}%)",
        f"- Matched keywords: {', '.join(rep.matched) or '-'}",
        f"- In your profile but didn't fit: {', '.join(missing_in_master) or '-'}",
        f"- You don't have this (not claimed anywhere): {', '.join(dont_have) or '-'}", "",
        "## Job keywords (weighted by where they appear)", "",
        "| keyword | weight | sections | must-have |", "|---|---|---|---|",
    ]
    lines += [f"| {k.term} | {k.weight:.1f} | {', '.join(k.sections)} | {'yes' if k.must else ''} |" for k in t.keywords]
    lines += ["", "## Parse test (pypdf text extraction)", "",
              *(f"- {r.page_limit}-page resume: {'PASS' if r.ok else 'FAIL'}, {r.pages} page(s)"
                + ("" if r.ok else f"; problems: {'; '.join(r.problems)}") for r in reps),
              f"- Cover letter: {'PASS' if crep.ok else 'FAIL'}"
              + ("" if crep.ok else f"; problems: {'; '.join(crep.problems)}"), ""]
    flags = json.loads(pj.get("flag_reasons_json") or "[]") if isinstance(pj.get("flag_reasons_json"), str) else []
    if gaps or flags:
        lines += ["## Gaps (requirements you may not meet — check before applying)", ""]
        lines += [f"- {g}" for g in gaps]
        lines += [f"- ⚑ {f['reason']}: “{f.get('sentence', '')}”" for f in flags]
        lines.append("")
    if notes:
        lines += ["## Notes", ""] + [f"- {n}" for n in notes] + [""]
    lines += ["## Honesty", "",
              "Every skill, licence, date and number in these documents comes from your profile. "
              "Missing requirements are listed above and were not added to the documents.", ""]
    path.write_text("\n".join(lines), encoding="utf-8")

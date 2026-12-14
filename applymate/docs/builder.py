"""Tailor a resume + cover letter (PDF) for one opening and write match_notes.md.

Pipeline: target (from data/jd/<id>.md + keywords) -> structured resume from master facts ->
optional Claude proposals (validated by the honesty rule) -> fit to page limit (drop lowest-
relevance bullets, never below 10.5pt) -> PDF -> pypdf parse test -> coverage check (retry once
with more relevant real content if < 70%) -> files + DB record.
"""
from __future__ import annotations

import json
from datetime import date
from pathlib import Path

from ..config import Settings, load_fields
from ..db import DB
from ..keywords import Keyword, coverage, extract_keywords, has_term, resume_terms, resume_text
from ..logging_setup import get_logger
from ..profiles import Profile
from ..store import read_jd
from ..tracker import mark_saved_if_new
from ..util import now_iso, safe_name
from . import llm
from .ats_check import ParseReport, check_pdf
from .cover import job_label, rule_cover_letter, salutation, title_with_label, trim_words, word_count
from .honesty import Facts, check_bullet, clean_sentences, unsupported
from .render import html_to_pdf, page_count, render_html
from .resume_model import (HEADINGS, Bullet, ResumeDoc, Target, build_resume, contact_line,
                           drop_lowest, page_limit_for, relevance, to_sections)

log = get_logger("builder")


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
                           fields, limit=30)
    req = [c["name"] for c in (job.get("credentials") or []) if c.get("required")]
    t = Target(job_id=job_id, title=job["title"], company=job["company"], city=job.get("city"),
               job_type=job.get("job_type") or "full-time", seniority=job.get("seniority") or "junior",
               field=job.get("field") or "other", term_start=job.get("term_start"),
               term_lengths=job.get("term_lengths") or [], keywords=kws, required_creds=req,
               hiring_manager=job.get("hiring_manager"), jd_md=body)
    t.page_limit = page_limit_for(t)
    return t


def output_paths(profile: Profile, t: Target) -> dict:
    contact = profile.master_resume().get("contact") or {}
    name = (contact.get("name") or profile.name or profile.id).split()
    first, last = (name[0], name[-1]) if len(name) > 1 else (name[0] if name else "Candidate", "")
    comp = safe_name(t.company, 60)
    folder = profile.applications_dir / comp / f"{safe_name(t.title, 70)}_{t.job_id}"
    stem = "_".join(x for x in [safe_name(first, 30), safe_name(last, 30)] if x).replace(" ", "_")
    comp_u = comp.replace(" ", "_")
    return {"folder": folder,
            "resume": folder / f"{stem}_Resume_{comp_u}.pdf",
            "cover": folder / f"{stem}_CoverLetter_{comp_u}.pdf",
            "notes": folder / "match_notes.md"}


# ----------------------------------------------------------------------------- LLM merge
def apply_llm(doc: ResumeDoc, t: Target, plan: dict, facts: Facts) -> tuple[list[str], list[str]]:
    """Merge Claude's proposals into the doc after honesty validation.
    Returns (cover_letter_paragraphs, rejected_notes)."""
    jk = [k.term for k in t.keywords]
    rejected: list[str] = []
    exempt = [t.title, t.company]
    h = (plan.get("headline") or "").strip()
    if h and not unsupported(h, facts, jk, exempt=[]):
        doc.headline = h[:120]
    elif h:
        rejected.append(f"headline rejected: {unsupported(h, facts, jk)}")
    s, removed = clean_sentences(plan.get("summary") or "", facts, jk, exempt=[])
    if s:
        doc.summary = s
    if removed:
        rejected.append(f"summary sentences removed for: {sorted(set(removed))}")
    # bullets: ids -> rewritten text; order = Claude's order within each item
    by_id = {b.id: (kind, it, b) for kind, it, b in doc.all_bullets()}
    order: dict[str, int] = {}
    for n, entry in enumerate(plan.get("bullets") or []):
        bid = str(entry.get("id", "")).strip("[] ")
        if bid not in by_id:
            continue
        kind, it, b = by_id[bid]
        order[bid] = n
        new = (entry.get("text") or "").strip()
        if new and new != b.text:
            if check_bullet(new, b.original, facts, jk):
                b.text = new
            else:
                rejected.append(f"bullet {bid} rewrite rejected (unsupported claim or new number)")
    if order:
        for kind, items in doc.items.items():
            for it in items:
                it.bullets.sort(key=lambda b: order.get(b.id, 10_000 - b.score))
                # bullets Claude didn't choose become the first to drop when fitting the page
                for b in it.bullets:
                    if b.id not in order:
                        b.score = min(b.score, -1.0)
    proj_order = [p for p in plan.get("projects") or []]
    if proj_order:
        rank = {pid: i for i, pid in enumerate(proj_order)}
        doc.items["projects"].sort(key=lambda it: rank.get(it.id, 999))
        for it in doc.items["projects"]:
            if it.id not in rank:
                it.score = -5
    skills = [s for s in plan.get("skills_order") or [] if isinstance(s, str)]
    if skills:
        rank = {s.lower(): i for i, s in enumerate(skills)}
        for g in doc.skill_groups:
            g["items"].sort(key=lambda v: rank.get(v.lower(), 999))
    paras = []
    for p in plan.get("cover_letter") or []:
        c, removed = clean_sentences(p, facts, jk, exempt=exempt)
        if removed:
            rejected.append(f"cover letter sentences removed for: {sorted(set(removed))}")
        if c:
            paras.append(c)
    return trim_words(paras, 360), rejected


# ----------------------------------------------------------------------------- rendering
def render_resume(settings: Settings, doc: ResumeDoc, t: Target) -> tuple[bytes, str]:
    """Render and fit to the page limit: try 11pt/0.75in, then 10.5pt/0.5in (never smaller),
    then drop lowest-relevance bullets until it fits."""
    attempts = [(11.0, 0.75), (10.5, 0.6), (10.5, 0.5)]
    for font, margin in attempts:
        html = render_html(settings.templates_dir, "resume.html", resume_ctx(doc, t, font, margin))
        pdf = html_to_pdf(html)
        if page_count(pdf) <= t.page_limit:
            return pdf, html
    for _ in range(80):
        if not drop_lowest(doc):
            break
        html = render_html(settings.templates_dir, "resume.html", resume_ctx(doc, t, 10.5, 0.5))
        pdf = html_to_pdf(html)
        if page_count(pdf) <= t.page_limit:
            return pdf, html
    return pdf, html


def resume_ctx(doc: ResumeDoc, t: Target, font: float, margin: float) -> dict:
    return {"contact": doc.contact, "headline": doc.headline, "contact_line": contact_line(doc.contact,
            include_portfolio=bool(doc.portfolio) or t.field == "design-creative"),
            "sections": to_sections(doc), "target": t, "font_pt": font, "margin": margin}


def render_cover(settings: Settings, doc: ResumeDoc, t: Target, paras: list[str]) -> bytes:
    recipient, sal = salutation(t)
    ctx = {"contact": doc.contact, "contact_line": contact_line(doc.contact), "target": t,
           "date": date.today().strftime("%B %d, %Y").replace(" 0", " "), "recipient": recipient,
           "salutation": sal, "paragraphs": paras, "re_line": title_with_label(t)}
    return html_to_pdf(render_html(settings.templates_dir, "cover_letter.html", ctx))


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
    from ..util import norm
    return has_term(norm(text), term)


# ----------------------------------------------------------------------------- main
def tailor_job(settings: Settings, db: DB, profile: Profile, job_id: int, force: bool = False,
               extra_instructions: str = "", use_llm: bool = True) -> dict:
    t = load_target(settings, db, profile, job_id)
    paths = output_paths(profile, t)
    existing = db.one("SELECT * FROM documents WHERE profile_id=? AND job_id=?", (profile.id, job_id))
    if existing and not force and Path(existing["resume_path"]).exists() and Path(existing["cover_path"]).exists():
        mark_saved_if_new(db, profile.id, job_id)
        return {**existing, "reused": True}
    master = profile.master_resume()
    contact = master.get("contact") or {}
    if not contact.get("name") or not contact.get("email"):
        raise TailorError("master_resume.yaml needs contact.name and contact.email")
    facts = Facts(master)
    fields = load_fields(settings)
    field_layout = (fields.get(t.field) or {}).get("layout", "professional")
    doc = build_resume(master, t, field_layout)
    t.layout = doc.layout

    method = "rule-based"
    notes: list[str] = []
    paras: list[str] = []
    gaps: list[str] = []
    want_llm = use_llm and settings.get("tailoring", "use_llm", default=True)
    if want_llm and llm.available():
        try:
            mres = master_with_ids(master)
            have = [k.term for k in t.keywords if facts.has(k.term)]
            miss = [k.term for k in t.keywords if not facts.has(k.term)]
            term = ""
            if t.job_type in ("co-op", "internship"):
                term = f" — term: {t.term_start or 'not stated'}" + (f", {'/'.join(map(str, t.term_lengths))} months" if t.term_lengths else "")
            system, user = llm.build_prompt(
                settings.prompts_dir, company=t.company, title=t.title, job_type=t.job_type, term=term,
                term_hint=" and term/length" if term else "",
                location=", ".join(x for x in [t.city] if x) or "see posting",
                hiring_manager=t.hiring_manager, layout=doc.layout,
                page_limit=f"{t.page_limit} page{'s' if t.page_limit > 1 else ''}",
                keywords="\n".join(f"- {k.term} (weight {k.weight:.1f}{', must' if k.must else ''})" for k in t.keywords),
                have=", ".join(have), missing=", ".join(miss), jd=t.jd_md[:24000], master=mres,
                voice=profile.cover_letter_base()[:3000], extra=extra_instructions)
            plan = llm.call_claude(system, user, settings.get("tailoring", "model", default="claude-opus-5-5"),
                                   settings.get("tailoring", "effort", default="medium"))
            paras, rejected = apply_llm(doc, t, plan, facts)
            notes.extend(rejected)
            gaps = [g for g in plan.get("gaps") or [] if isinstance(g, str)]
            method = "claude"
        except llm.LLMUnavailable as e:
            notes.append(f"Claude tailoring unavailable ({e}); used rule-based tailoring.")
    elif want_llm:
        notes.append("ANTHROPIC_API_KEY not set; used rule-based tailoring.")
    if not paras or word_count(paras) < 80:
        from ..util import norm
        paras = rule_cover_letter(doc, t, profile.cover_letter_base(), norm(facts.text))

    # ---- render, parse-test, coverage, one retry ----------------------------------------
    resume_pdf, _ = render_resume(settings, doc, t)
    cover_pdf = render_cover(settings, doc, t, paras)
    min_cov = float(settings.get("tailoring", "min_coverage", default=70))
    before_pct, _, _ = coverage(t.keywords, facts.text)
    rep, crep = _checks(doc, t, resume_pdf, cover_pdf)
    if rep.coverage < min_cov:
        missing_have = [m for m in rep.missing if facts.has(m)]
        if missing_have and boost_with_real_content(doc, master, t, missing_have):
            resume_pdf2, _ = render_resume(settings, doc, t)
            rep2, _ = _checks(doc, t, resume_pdf2, cover_pdf)
            notes.append(f"Coverage {rep.coverage}% < {min_cov:.0f}%: retried with more relevant real "
                         f"content -> {rep2.coverage}%.")
            if rep2.coverage >= rep.coverage and rep2.ok:
                resume_pdf, rep = resume_pdf2, rep2
        else:
            notes.append(f"Coverage {rep.coverage}% < {min_cov:.0f}%: nothing more in master_resume.yaml "
                         "matches the missing keywords (nothing was invented).")
    if not rep.ok:  # regenerate once with the plainest layout
        doc.order = [s for s in doc.order]
        resume_pdf, _ = render_resume(settings, doc, t)
        rep, crep = _checks(doc, t, resume_pdf, cover_pdf)
        if not rep.ok:
            notes.append("Parse test still reports problems after regenerating: " + "; ".join(rep.problems))

    # ---- final honesty audit of the actual PDF text ------------------------------------
    jk = [k.term for k in t.keywords]
    headings = list(HEADINGS.values()) + ["Clinical Experience", "Portfolio"]
    audit = unsupported(rep.text, facts, jk, exempt=[t.title, t.company, *headings])
    recipient, sal = salutation(t)
    caudit = unsupported(crep.text, facts, jk, exempt=[title_with_label(t), t.title, t.company, job_label(t), recipient, sal,
                                                       date.today().strftime("%B %d, %Y").replace(" 0", " "),
                                                       t.city or ""])
    if audit or caudit:
        # Should never happen (all content is validated); fail loudly rather than ship it.
        raise TailorError(f"honesty audit failed: resume {audit} cover {caudit}")

    paths["folder"].mkdir(parents=True, exist_ok=True)
    paths["resume"].write_bytes(resume_pdf)
    paths["cover"].write_bytes(cover_pdf)
    missing_in_master = [m for m in rep.missing if facts.has(m)]
    missing_dont_have = [m for m in rep.missing if not facts.has(m)]
    req_missing = [c for c in t.required_creds if c not in facts.creds]
    pj = db.one("SELECT score, flag_reasons_json FROM profile_jobs WHERE profile_id=? AND job_id=?",
                (profile.id, job_id)) or {}
    write_notes(paths["notes"], t, rep, crep, before_pct, missing_in_master,
                missing_dont_have + [f"licence: {c}" for c in req_missing], gaps, notes, method, pj)
    now = now_iso()
    db.x("INSERT INTO documents (profile_id, job_id, folder, resume_path, cover_path, notes_path, coverage,"
         " before_coverage, parse_ok, generated_at, method) VALUES (?,?,?,?,?,?,?,?,?,?,?)"
         " ON CONFLICT(profile_id, job_id) DO UPDATE SET folder=excluded.folder,"
         " resume_path=excluded.resume_path, cover_path=excluded.cover_path, notes_path=excluded.notes_path,"
         " coverage=excluded.coverage, before_coverage=excluded.before_coverage, parse_ok=excluded.parse_ok,"
         " generated_at=excluded.generated_at, method=excluded.method",
         (profile.id, job_id, str(paths["folder"]), str(paths["resume"]), str(paths["cover"]),
          str(paths["notes"]), rep.coverage, before_pct, int(rep.ok and crep.ok), now, method))
    mark_saved_if_new(db, profile.id, job_id)
    return {"job_id": job_id, "folder": str(paths["folder"]), "resume_path": str(paths["resume"]),
            "cover_path": str(paths["cover"]), "notes_path": str(paths["notes"]),
            "coverage": rep.coverage, "before_coverage": before_pct, "parse_ok": rep.ok and crep.ok,
            "pages": rep.pages, "method": method, "generated_at": now, "reused": False, "notes": notes}


def master_with_ids(master: dict) -> str:
    return llm.master_with_ids(master)


def _checks(doc: ResumeDoc, t: Target, resume_pdf: bytes, cover_pdf: bytes) -> tuple[ParseReport, ParseReport]:
    headings = [s["heading"] for s in to_sections(doc)]
    must = [doc.contact.get("name", ""), doc.contact.get("email", "")]
    rep = check_pdf(resume_pdf, must_contain=must, ordered=headings, page_limit=t.page_limit, keywords=t.keywords)
    crep = check_pdf(cover_pdf, must_contain=must + [t.company, t.title], ordered=[], page_limit=1,
                     keywords=t.keywords)
    return rep, crep


def write_notes(path: Path, t: Target, rep: ParseReport, crep: ParseReport, before: float,
                missing_in_master: list[str], dont_have: list[str], gaps: list[str], notes: list[str],
                method: str, pj: dict) -> None:
    lines = [
        f"# Match notes — {t.title} at {t.company}", "",
        f"- Job id: {t.job_id} | type: {t.job_type} | seniority: {t.seniority} | field: {t.field}",
        f"- Match score: {pj.get('score', '-')}",
        f"- Generated: {now_iso()} ({method}) | layout: {t.layout} | page limit: {t.page_limit}", "",
        "## ATS keyword coverage", "",
        f"- **Tailored resume: {rep.coverage}%** (master resume before tailoring: {before}%)",
        f"- Matched keywords: {', '.join(rep.matched) or '-'}",
        f"- In your master_resume but didn't fit: {', '.join(missing_in_master) or '-'}",
        f"- You don't have this (not claimed anywhere): {', '.join(dont_have) or '-'}", "",
        "## Job keywords (weighted by where they appear)", "",
        "| keyword | weight | sections | must-have |", "|---|---|---|---|",
    ]
    lines += [f"| {k.term} | {k.weight:.1f} | {', '.join(k.sections)} | {'yes' if k.must else ''} |" for k in t.keywords]
    lines += ["", "## Parse test (pypdf text extraction)", "",
              f"- Resume: {'PASS' if rep.ok else 'FAIL'} — {rep.pages} page(s), limit {rep.page_limit}"
              + ("" if rep.ok else f"; problems: {'; '.join(rep.problems)}"),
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
              "Every skill, licence, date and number in these documents comes from master_resume.yaml. "
              "Missing requirements are listed above and were not added to the documents.", ""]
    path.write_text("\n".join(lines), encoding="utf-8")

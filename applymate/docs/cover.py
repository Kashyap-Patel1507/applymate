"""Rule-based cover letter (used when Claude is unavailable, and as the honesty fallback).
Every sentence is assembled from master_resume facts and the job posting."""
from __future__ import annotations

import re

from ..keywords import has_term
from ..util import norm
from .resume_model import ResumeDoc, Target, core_title

MONTHS_FULL = ["January", "February", "March", "April", "May", "June", "July", "August",
               "September", "October", "November", "December"]


def job_label(t: Target) -> str:
    jt = {"co-op": "Co-op", "internship": "Internship", "new-grad": "New Graduate",
          "full-time": "Full-time", "part-time": "Part-time", "contract": "Contract",
          "temporary": "Temporary", "seasonal": "Seasonal", "casual": "Casual"}.get(t.job_type, t.job_type)
    if t.job_type in ("co-op", "internship") and (t.term_start or t.term_lengths):
        bits = []
        if t.term_start:
            y, m = t.term_start.split("-")
            bits.append(f"{MONTHS_FULL[int(m) - 1]} {y}")
        if t.term_lengths:
            bits.append("/".join(map(str, t.term_lengths)) + " months")
        return f"{jt}, {', '.join(bits)}"
    return jt


def _lower_first(b: str) -> str:
    return b if re.match(r"[A-Z]{2}", b) else b[:1].lower() + b[1:]


def _example_sentences(examples: list[tuple[str, "Item", str]]) -> list[str]:
    """Turn (kind, item, bullet) facts into sentences without repeating the same lead-in."""
    out, seen = [], set()
    for kind, it, bullet in examples:
        b = _lower_first(bullet.strip().rstrip("."))
        if not b:
            continue
        if it.id in seen:
            out.append(f"I also {b}.")
            continue
        seen.add(it.id)
        if kind == "projects":
            name = re.sub(r"\s*\(.*\)$", "", it.head).strip()
            out.append(f"In my {name} project, I {b}.")
        else:
            title, _, company = it.head.partition(", ")
            art = "an" if title[:1].lower() in "aeiou" else "a"
            out.append(f"As {art} {title} at {company}, I {b}." if company else f"In {title}, I {b}.")
    return out


def _join(items: list[str]) -> str:
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + f" and {items[-1]}"


def why_company(t: Target, voice: str) -> str:
    themes = [k.term for k in t.keywords if "resp" in k.sections][:2]
    s = f"I am drawn to this role at {t.company} because it focuses on "
    s += (_join(themes) if themes else "work I want to keep building on") + "."
    v = (voice or "").strip()
    first = next((ln.strip() for ln in v.splitlines() if ln.strip() and not ln.startswith("#")
                  and "ApplyMate" not in ln and "Write a few sentences" not in ln), "")
    if first:
        s += " " + first.rstrip(".") + "."
    return s


def title_with_label(t: Target) -> str:
    """'Data Analyst Co-op (May 2027)' already names the type/term; only add what's missing."""
    label = job_label(t)
    nt = norm(t.title)
    if t.job_type in nt.replace("coop", "co-op") or norm(t.job_type.replace("-", " ")) in nt:
        extra = [p for p in label.split(", ")[1:] if norm(p) not in nt]
        if not extra:
            return t.title
        if t.title.rstrip().endswith(")"):
            return t.title.rstrip()[:-1] + f", {', '.join(extra)})"
        return f"{t.title} ({', '.join(extra)})"
    return f"{t.title} ({label})"


def rule_cover_letter(doc: ResumeDoc, t: Target, voice: str, facts_norm: str) -> list[str]:
    have = [k.term for k in t.keywords if has_term(facts_norm, k.term)]
    top = have[:4]
    ed = doc.items.get("education") or []
    intro = f"I am applying for the {title_with_label(t)} position at {t.company}."
    if ed:
        intro += f" I bring my {ed[0].head.split(', ')[0]} education"
        intro += f" and hands-on experience with {_join(top[:3])}." if top else "."
    elif top:
        intro += f" I bring hands-on experience with {_join(top[:3])}."
    examples = []
    for kind in ("experience", "projects"):
        for it in doc.items.get(kind) or []:
            for b in it.bullets[:2]:
                if b.score > 0:
                    examples.append((b.score, kind, it, b.text))
    examples.sort(key=lambda x: -x[0])
    chosen = examples[:3]
    # keep each item's bullets together so "I also ..." follows its own lead-in
    order = []
    for _, kind, it, _ in chosen:
        if it.id not in order:
            order.append(it.id)
    chosen.sort(key=lambda x: order.index(x[2].id))
    body = " ".join(_example_sentences([(k, it, b) for _, k, it, b in chosen]))
    paras = [intro]
    if body:
        req = [k.term for k in t.keywords if k.must and has_term(facts_norm, k.term)][:2]
        lead = f"Your posting asks for {' and '.join(req)}, and I have applied both in real work. " if len(req) == 2 else \
            (f"Your posting asks for {req[0]}, which I have used in real work. " if req else "")
        paras.append(lead + body)
    paras.append(why_company(t, voice))
    paras.append(f"I would welcome the chance to discuss how I can contribute to {t.company} as your "
                 f"{core_title(t.title)}. Thank you for your time and consideration.")
    return trim_words(paras, 350)


def trim_words(paras: list[str], limit: int) -> list[str]:
    out, n = [], 0
    for p in paras:
        w = len(p.split())
        if n + w > limit:
            sents = re.split(r"(?<=[.!?])\s+", p)
            keep = []
            for s in sents:
                if n + len(s.split()) > limit:
                    break
                keep.append(s)
                n += len(s.split())
            if keep:
                out.append(" ".join(keep))
            break
        out.append(p)
        n += w
    return out


def word_count(paras: list[str]) -> int:
    return sum(len(p.split()) for p in paras)


def salutation(t: Target) -> tuple[str, str]:
    if t.hiring_manager:
        return t.hiring_manager, f"Dear {t.hiring_manager},"
    return "Hiring Team", f"Dear {t.company} Hiring Team,"


def norm_text(s: str) -> str:
    return norm(s)

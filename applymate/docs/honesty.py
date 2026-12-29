"""STRICT HONESTY RULE enforcement.

Generated text may only mention skills, tools, licences and numbers that exist in the
candidate's master_resume.yaml. Anything else is removed (sentence-level) or reverted to the
original wording. The job title and company name are exempt (they name the opening).
"""
from __future__ import annotations

import re

from ..classify import canonical_credentials, detect_credentials
from ..keywords import BUILTIN_TERMS, has_term, resume_terms, resume_text, tool_tokens
from ..util import norm

# postings that shout in capitals turn these into "keywords"; they are never a skill or a claim
COMMON_WORDS = frozenset(
    "a about all also an and any are as at be been but by can do for from had has have how i if in into "
    "is its me more my new no not of on or our out per so than that the their them then there these they "
    "this those to up us was we were what when where which who will with would you your".split())

# work that is the same thing under another name: having used one of these proves the first word, nothing more
IMPLIED = (("version control", ("git", "github", "gitlab", "bitbucket")),
           ("LLM", ("langgraph", "langchain", "rag", "gemini api", "openai api", "claude api")),
           ("generative AI", ("langgraph", "langchain", "rag", "gemini api", "openai api", "claude api")),
           ("data analysis", ("pandas", "power bi", "tableau")),
           ("data visualization", ("matplotlib", "power bi", "tableau", "seaborn")),
           ("machine learning", ("scikit-learn", "pytorch", "tensorflow", "keras")),
           ("deep learning", ("pytorch", "tensorflow", "keras")), ("REST API", ("rest apis",)))


def implied(text_norm: str) -> list[str]:
    return [t for t, proof in IMPLIED if any(has_term(text_norm, p) for p in proof)]


NUM_RX = re.compile(r"(?<![A-Za-z])\$?\d[\d,]*(?:\.\d+)?%?")


def numbers_in(text: str) -> set[str]:
    out = set()
    for m in NUM_RX.finditer(text or ""):
        n = re.sub(r"[,$%]", "", m.group(0)).rstrip(".")
        if n:
            out.add(n.lstrip("0") or "0")
    return out


def _strings(v) -> list[str]:
    if isinstance(v, dict):
        return [x for k, val in v.items() if k not in ("source", "added_from") for x in _strings(val)]
    if isinstance(v, (list, tuple)):
        return [x for val in v for x in _strings(val)]
    return [str(v)] if v not in (None, "") else []


class Facts:
    """Everything the candidate can truthfully claim."""

    def __init__(self, master: dict):
        self.master = master
        self.text = resume_text(master)
        # every value anywhere in master_resume.yaml is a fact the person wrote (licence numbers,
        # availability, GPA, dates, cities...), except the raw imported text of an uploaded resume
        self.text_all = self.text + "\n" + "\n".join(_strings({k: v for k, v in master.items()
                                                                if k != "imported_text"}))
        if isinstance(master.get("skills"), dict):  # their own group names, e.g. "AI / ML"
            self.text_all += "\n" + "\n".join(map(str, master["skills"]))
        self.norm = norm(self.text_all)
        self.implied = implied(self.norm)
        self.norm = norm("\n".join([self.text_all, *self.implied]))
        self.numbers = numbers_in(self.text_all)
        self.creds = canonical_credentials(resume_terms(master)) | \
            {c["name"] for c in detect_credentials(self.text_all)}
        self.terms = [t for t in resume_terms(master)]

    def has(self, term: str) -> bool:
        return has_term(self.norm, term)


def _exempt_rx(phrase: str) -> str:
    """Match a phrase even where the PDF wrapped it onto a new line (at a space, - or /)."""
    return r"\s+".join(re.sub(r"(\\-|[-–—/])(?=.)", r"\1\\s*", re.escape(w)) for w in phrase.split())


def unsupported(text: str, facts: Facts, job_keywords: list[str], exempt: list[str] = ()) -> list[str]:
    """Return claims in `text` not backed by the master resume."""
    t = text or ""
    for e in sorted((e for e in exempt if e), key=len, reverse=True):  # longest first
        if e.strip():
            t = re.sub(_exempt_rx(e), " ", t, flags=re.I)
    nt = norm(t)
    bad: list[str] = []
    candidates = set(job_keywords) | set(BUILTIN_TERMS) | tool_tokens(t)
    for term in candidates:
        n = norm(term)
        if len(n) < 2 or n in ("ai", "it", "hr") or n in COMMON_WORDS:
            continue
        if has_term(nt, term) and not facts.has(term):
            bad.append(term)
    for c in detect_credentials(t):
        if c["name"] not in facts.creds:
            bad.append(f"licence:{c['name']}")
    for n in numbers_in(t):
        if n not in facts.numbers and not (len(n) == 4 and n.startswith("20")):
            bad.append(f"number:{n}")
    return sorted(set(bad))


def clean_sentences(text: str, facts: Facts, job_keywords: list[str], exempt: list[str] = ()) -> tuple[str, list[str]]:
    """Drop sentences that contain unsupported claims. Returns (clean_text, removed_claims)."""
    sentences = re.split(r"(?<=[.!?])\s+", (text or "").strip())
    keep, removed = [], []
    for s in sentences:
        bad = unsupported(s, facts, job_keywords, exempt)
        if bad:
            removed.extend(bad)
        elif s:
            keep.append(s)
    return " ".join(keep), removed


def check_bullet(new: str, original: str, facts: Facts, job_keywords: list[str]) -> bool:
    """A rewritten bullet must keep the original's numbers only and add no unsupported terms."""
    if not new:
        return False
    if not numbers_in(new) <= numbers_in(original):
        return False
    return not unsupported(new, facts, job_keywords)

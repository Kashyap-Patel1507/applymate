"""ATS parse test: extract text from the PDF with pypdf and confirm the essentials are readable,
in order, within the page limit; compute keyword coverage."""
from __future__ import annotations

from dataclasses import dataclass, field

from ..keywords import Keyword, coverage
from ..util import norm
from .render import page_count, pdf_text


@dataclass
class ParseReport:
    ok: bool
    pages: int
    page_limit: int
    problems: list[str] = field(default_factory=list)
    coverage: float = 0.0
    matched: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    text: str = ""


def check_pdf(pdf: bytes, *, must_contain: list[str], ordered: list[str], page_limit: int,
              keywords: list[Keyword]) -> ParseReport:
    text = pdf_text(pdf)
    nt = norm(text)
    problems = []
    for s in must_contain:
        if s and norm(s) not in nt:
            problems.append(f"not readable in PDF text: {s!r}")
    pos = -1
    for h in ordered:
        i = nt.find(norm(h), pos + 1)
        if i == -1:
            problems.append(f"section missing or out of order: {h!r}")
        else:
            pos = i
    pages = page_count(pdf)
    if pages > page_limit:
        problems.append(f"{pages} pages > limit {page_limit}")
    pct, matched, missing = coverage(keywords, text)
    return ParseReport(ok=not problems, pages=pages, page_limit=page_limit, problems=problems,
                       coverage=pct, matched=matched, missing=missing, text=text)

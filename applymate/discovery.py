"""Auto-discovery: find which ATS (and which boards) a company uses from its careers page.

detect_boards(html)  -> board configs found in links / scripts of a page
discover(url)        -> fetch the page (+ a few same-site career links), detect, verify each
                        board with ONE live request, return a companies.yaml entry.
"""
from __future__ import annotations

import re
from urllib.parse import parse_qs, urljoin, urlsplit

from .adapters import AdapterError, FetchContext, get_adapter
from .http import FetchError, HttpClient
from .logging_setup import get_logger
from .util import now_iso, slugify

log = get_logger("discovery")

WD_RESERVED = {"wday", "en-us", "fr-ca", "en-ca", "fr-fr", "job", "jobs", "login", "d", "recruiting"}

PATTERNS: list[tuple[str, re.Pattern]] = [
    ("workday", re.compile(r"https?://([a-z0-9-]+)\.wd(\d+)\.myworkdayjobs\.com/(?:[a-z]{2}-[A-Za-z]{2}/)?([A-Za-z0-9_-]+)", re.I)),
    ("workday_site", re.compile(r"https?://(wd\d+)\.myworkdaysite\.com/(?:[a-z]{2}-[A-Za-z]{2}/)?recruiting/([a-z0-9-]+)/([A-Za-z0-9_-]+)", re.I)),
    ("greenhouse", re.compile(r"(?:boards|job-boards)(?:\.eu)?\.greenhouse\.io/(?:embed/job_board(?:/js)?\?for=)?([A-Za-z0-9_-]+)", re.I)),
    ("greenhouse", re.compile(r"greenhouse\.io/embed/job_board/js\?for=([A-Za-z0-9_-]+)", re.I)),
    ("lever", re.compile(r"jobs\.(?:eu\.)?lever\.co/([A-Za-z0-9_.-]+)", re.I)),
    ("ashby", re.compile(r"jobs\.ashbyhq\.com/([A-Za-z0-9_.%-]+)", re.I)),
    ("smartrecruiters", re.compile(r"(?:jobs|careers)\.smartrecruiters\.com/([A-Za-z0-9_-]+)", re.I)),
    ("icims", re.compile(r"https?://([a-z0-9-]+\.icims\.com)", re.I)),
    ("oracle", re.compile(r"https?://([a-z0-9-]+\.fa\.[a-z0-9-]+\.oraclecloud\.com)/hcmUI/CandidateExperience/[a-z]{2}/sites/([A-Za-z0-9_]+)", re.I)),
    ("taleo", re.compile(r"https?://([a-z0-9-]+\.taleo\.net)/careersection/([A-Za-z0-9_]+)/", re.I)),
    ("ultipro", re.compile(r"https?://(recruiting2?\.ultipro\.com)/([A-Z0-9]+)/JobBoard/([a-f0-9-]{36})", re.I)),
    ("dayforce", re.compile(r"jobs\.dayforcehcm\.com/(?:[a-z]{2}-[A-Za-z]{2}/)?([a-z0-9-]+)/([A-Za-z0-9_-]+)", re.I)),
    ("bamboohr", re.compile(r"https?://([a-z0-9-]+)\.bamboohr\.com/(?:careers|jobs)", re.I)),
    ("workable", re.compile(r"apply\.workable\.com/([a-z0-9-]+)", re.I)),
    ("jobvite", re.compile(r"jobs\.jobvite\.com/([a-z0-9-]+)", re.I)),
    ("adp", re.compile(r"workforcenow\.adp\.com/[^\"'\s]*?cid=([a-f0-9-]{36})", re.I)),
    ("eightfold", re.compile(r"https?://([a-z0-9.-]+\.eightfold\.ai)/careers[^\"'\s]*?domain=([a-z0-9.-]+)", re.I)),
    ("successfactors", re.compile(r"https?://(career\d*\.successfactors\.(?:com|eu))/career\?[^\"'\s]*company=([A-Za-z0-9_]+)", re.I)),
]

BAD_TOKENS = {"embed", "job_board", "js", "v1", "jobs", "careers", "api", "static", "assets",
              "search", "www", "share", "privacy", "apply"}


def board_kind(name: str) -> str:
    n = name.lower()
    if re.search(r"campus|student|early|grad|intern|university|coop|co-op|youth", n):
        return "early-talent"
    if re.search(r"store|retail|restaurant|branch", n):
        return "retail"
    if re.search(r"nurs|clinic|health|medical|pharm", n):
        return "clinical"
    if re.search(r"warehouse|distribution|supply|operations|dc|driver|hourly|plant", n):
        return "operations"
    return "corporate"


def detect_boards(page: str, page_url: str = "") -> list[dict]:
    found: dict[tuple, dict] = {}
    text = page or ""
    for ats, rx in PATTERNS:
        for m in rx.finditer(text):
            b: dict | None = None
            if ats == "workday":
                tenant, wd, site = m.group(1).lower(), int(m.group(2)), m.group(3)
                if site.lower() in WD_RESERVED:
                    continue
                b = {"ats": "workday", "tenant": tenant, "wd": wd, "site": site}
            elif ats == "workday_site":
                b = {"ats": "workday", "tenant": m.group(2).lower(), "wd": int(m.group(1)[2:]),
                     "site": m.group(3), "host": f"{m.group(1).lower()}.myworkdaysite.com"}
            elif ats in ("greenhouse", "lever", "ashby", "smartrecruiters", "workable", "jobvite"):
                tok = m.group(1).strip(".")
                if tok.lower() in BAD_TOKENS:
                    continue
                b = {"ats": ats, "token": tok}
                if ats == "lever" and ".eu." in m.group(0):
                    b["region"] = "eu"
            elif ats == "bamboohr":
                if m.group(1).lower() in ("www", "api"):
                    continue
                b = {"ats": ats, "token": m.group(1).lower()}
            elif ats == "icims":
                host = m.group(1).lower()
                if host.startswith(("www.", "cdn", "api")):
                    continue
                b = {"ats": ats, "host": host}
            elif ats == "oracle":
                b = {"ats": ats, "host": m.group(1).lower(), "site": m.group(2)}
            elif ats == "taleo":
                b = {"ats": ats, "host": m.group(1).lower(), "section": m.group(2)}
            elif ats == "ultipro":
                b = {"ats": ats, "host": m.group(1).lower(), "tenant": m.group(2),
                     "board_id": m.group(3)}
            elif ats == "dayforce":
                b = {"ats": ats, "tenant": m.group(1), "board": m.group(2)}
            elif ats == "adp":
                q = parse_qs(urlsplit(m.group(0)).query)
                b = {"ats": ats, "cid": m.group(1)}
                if q.get("ccId"):
                    b["cc_id"] = q["ccId"][0]
            elif ats == "eightfold":
                b = {"ats": ats, "host": m.group(1).lower(), "domain": m.group(2).lower()}
            elif ats == "successfactors":
                b = {"ats": ats, "host": m.group(1).lower(), "company_id": m.group(2)}
            if b:
                key = tuple(sorted((k, str(v).lower()) for k, v in b.items()))
                found.setdefault(key, b)
    # jobs2web (SuccessFactors Recruiting Marketing) sites are the page itself
    if re.search(r"rmkcdn\.successfactors\.com|jobs2web", text, re.I) and page_url:
        host = urlsplit(page_url).netloc
        found[("successfactors", host)] = {"ats": "successfactors", "host": host}
    out = list(found.values())
    for b in out:
        b["kind"] = board_kind(str(b.get("site") or b.get("token") or b.get("board") or ""))
    return out


CAREER_LINK_RX = re.compile(r"career|job|emploi|carri|join|work-with|opportunit|search", re.I)


def candidate_links(page: str, base: str, limit: int = 6) -> list[str]:
    host = urlsplit(base).netloc.split(":")[0]
    root = ".".join(host.split(".")[-2:])
    out: list[str] = []
    for m in re.finditer(r'href=["\']([^"\'#]+)["\']', page or "", re.I):
        u = urljoin(base, m.group(1))
        if not u.startswith("http"):
            continue
        h = urlsplit(u).netloc
        if root not in h:
            continue
        if CAREER_LINK_RX.search(u) and u not in out and u.rstrip("/") != base.rstrip("/"):
            out.append(u)
        if len(out) >= limit:
            break
    return out


def discover(url: str, http: HttpClient, settings, follow: int = 6, verify: bool = True,
             name: str | None = None) -> dict:
    """Return {'name', 'key', 'careers_url', 'boards': [...], 'notes': [...]}."""
    notes: list[str] = []
    boards: list[dict] = []
    pages = [url]
    visited = set()
    i = 0
    while i < len(pages) and len(visited) <= follow:
        u = pages[i]
        i += 1
        if u in visited:
            continue
        visited.add(u)
        try:
            r = http.get(u)
        except FetchError as e:
            notes.append(f"fetch failed {u}: {e}")
            continue
        found = detect_boards(r.text, u)
        for b in found:
            if b not in boards:
                boards.append(b)
        if not boards and len(pages) < follow + 1:
            for c in candidate_links(r.text, u):
                if c not in pages:
                    pages.append(c)
    if not boards:
        notes.append("no supported ATS link found; consider an html_jsonld board")
    cname = name or urlsplit(url).netloc.replace("www.", "").split(".")[0].title()
    company = {"name": cname, "key": slugify(cname), "careers_url": url}
    if verify:
        ctx = FetchContext(http=http, settings=settings, keywords=[])
        for b in boards:
            ok, note = verify_board(ctx, company, b)
            b["verified"] = ok
            b["verified_note"] = note
            b["verified_at"] = now_iso() if ok else None
    company["boards"] = boards
    company["verified"] = any(b.get("verified") for b in boards)
    company["notes"] = notes
    return company


def verify_board(ctx: FetchContext, company: dict, board: dict) -> tuple[bool, str]:
    try:
        adapter = get_adapter(board["ats"])
        adapter.check_config(board)
        return adapter.verify(ctx, company, board)
    except (AdapterError, FetchError, ValueError, KeyError) as e:
        return False, f"{type(e).__name__}: {e}"[:300]

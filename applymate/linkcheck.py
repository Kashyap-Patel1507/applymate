"""Make sure every job we show still opens on the employer's own site.

Job boards (LinkedIn, Indeed, aggregators) often keep listing a posting after the employer has
taken it down. ApplyMate treats the employer's careers site as the only source of truth:

* a job is shown only after it was seen on the employer's own system (store.upsert_job);
* a job disappears when the employer's listing no longer has it (store.close_missing);
* and this module re-opens each job's apply link every few days and closes the job when the
  employer's page answers 404/410 or says the posting is gone.

A page that blocks us (captcha, 403, robots.txt) is "unknown", never "dead": we don't close a
job on a guess, and we never try to get around a block.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from .db import DB
from .http import Blocked, FetchError, HttpClient, RobotsDisallowed
from .logging_setup import get_logger
from .util import now_iso

log = get_logger("linkcheck")

SCHEMA = """CREATE TABLE IF NOT EXISTS link_checks (
  job_id INTEGER PRIMARY KEY REFERENCES jobs(id) ON DELETE CASCADE,
  checked_at TEXT, result TEXT, http_status INTEGER, note TEXT
)"""

# Phrases employer pages show for a removed posting. Matched in the visible text only.
GONE_RX = re.compile(
    r"(job|position|posting|requisition|vacancy|opportunity|page)\s+(you('re| are)\s+looking\s+for\s+)?"
    r"(is\s+)?(no\s+longer\s+(available|active|open|accepting)|has\s+(been\s+)?(filled|closed|expired|removed))"
    r"|(job|posting|position)\s+(was\s+)?not\s+found"
    r"|no\s+longer\s+accepting\s+applications"
    r"|this\s+(job|posting|position)\s+(has\s+)?expired",
    re.I)
GONE_URL_RX = re.compile(r"[?&](error=true|jobNotFound|notfound)", re.I)


@dataclass
class LinkResult:
    result: str          # "live" | "gone" | "unknown"
    http_status: int | None
    note: str


def visible_text(html: str) -> str:
    html = re.sub(r"(?is)<(script|style|noscript|template)[^>]*>.*?</\1>", " ", html[:400_000])
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html))


def check_url(http: HttpClient, url: str) -> LinkResult:
    if not url or not url.startswith("http"):
        return LinkResult("unknown", None, "no link")
    if GONE_URL_RX.search(url):
        return LinkResult("gone", None, "link points to an error page")
    try:
        r = http.get(url, headers={"Accept": "text/html,application/xhtml+xml"})
    except (Blocked, RobotsDisallowed) as e:
        return LinkResult("unknown", getattr(e, "status", None), f"not checked: {str(e)[:120]}")
    except FetchError as e:
        st = getattr(e, "status", None)
        if st in (404, 410):
            return LinkResult("gone", st, f"employer page answered HTTP {st}")
        return LinkResult("unknown", st, str(e)[:160])
    final = getattr(r, "final_url", None) or ""
    if final and GONE_URL_RX.search(final):
        return LinkResult("gone", r.status, "redirected to an error page")
    m = GONE_RX.search(visible_text(r.text or ""))
    if m:
        return LinkResult("gone", r.status, f'page says: "{m.group(0)[:80]}"')
    return LinkResult("live", r.status, "")


def _record(db: DB, job_id: int, res: LinkResult) -> bool:
    """Store the result; close the job when the employer's page is gone. True if closed."""
    now = now_iso()
    with db.tx() as c:
        c.execute("INSERT INTO link_checks (job_id, checked_at, result, http_status, note) VALUES (?,?,?,?,?)"
                  " ON CONFLICT(job_id) DO UPDATE SET checked_at=excluded.checked_at, result=excluded.result,"
                  " http_status=excluded.http_status, note=excluded.note",
                  (job_id, now, res.result, res.http_status, res.note))
        if res.result == "gone":
            return c.execute("UPDATE jobs SET status='closed', closed_at=? WHERE id=? AND status='open'",
                             (now, job_id)).rowcount > 0
    return False


def check_job(db: DB, http: HttpClient, job_id: int) -> tuple[LinkResult, bool]:
    db.x(SCHEMA)
    j = db.one("SELECT apply_url FROM jobs WHERE id=?", (job_id,))
    res = check_url(http, (j or {}).get("apply_url") or "")
    return res, _record(db, job_id, res)


def check_links(db: DB, http: HttpClient, *, limit: int = 200, every_days: float = 3) -> dict:
    """Re-check the oldest-checked open jobs. Returns counts by result."""
    db.x(SCHEMA)
    rows = db.q("SELECT j.id, j.apply_url FROM jobs j LEFT JOIN link_checks l ON l.job_id=j.id"
                " WHERE j.status='open' AND j.apply_url LIKE 'http%'"
                " AND (l.checked_at IS NULL OR julianday('now') - julianday(l.checked_at) >= ?)"
                " ORDER BY l.checked_at IS NOT NULL, l.checked_at LIMIT ?", (every_days, limit))
    counts = {"checked": 0, "live": 0, "gone": 0, "unknown": 0, "closed": 0}
    for r in rows:
        res = check_url(http, r["apply_url"])
        counts["checked"] += 1
        counts[res.result] += 1
        if _record(db, r["id"], res):
            counts["closed"] += 1
            log.info("closed: employer page gone", extra={"data": {"job_id": r["id"], "note": res.note}})
    return counts

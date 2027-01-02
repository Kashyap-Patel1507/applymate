"""Job storage: fingerprinting, dedup/merge across sources, change detection, lifecycle,
and job description Markdown files (data/jd/<id>.md)."""
from __future__ import annotations

import json
import re
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .classify import Classified, PROV_NAMES
from .db import DB
from .models import RawJob
from .util import norm, now_iso, sha1

_WRITE_LOCK = threading.Lock()

COMPANY_SUFFIXES = r"\b(inc|incorporated|ltd|limited|llc|llp|corp|corporation|co|company|canada|canadian|group|holdings|plc|ulc|lp)\b"


def company_key(name: str) -> str:
    k = norm(name)
    k = re.sub(COMPANY_SUFFIXES, " ", k)
    k = re.sub(r"\s+", " ", k).strip()
    return k.replace(" ", "-") or norm(name).replace(" ", "-")


def title_key(title: str) -> str:
    t = norm(title)
    t = re.sub(r"\b(req|job id|requisition)\s*\w+\b", "", t)
    return re.sub(r"\s+", " ", t).strip()


def fingerprint(company: str, title: str, city: str | None, req_id: str | None) -> str:
    parts = [company_key(company), title_key(title), norm(city or "")]             # `city`: the country, for a job abroad without one
    if req_id:
        parts.append(norm(str(req_id)))
    return sha1("|".join(parts))


LISTING = ("company", "company_key", "title", "location_raw", "city", "province", "country", "locations_json",
           "posted_at", "posted_ts", "deadline", "apply_url", "source", "board", "req_id")   # known without the description
MEANINGFUL = ("deadline", "city", "province", "pay_min", "pay_max", "work_mode")


# Job boards whose jobs are shown, with a label, before the employer's own site has been seen to list them.
# The days: only while the board still lists them, since nothing else tells us that they are gone. Job Bank is read newest first,
# so a job that is still up moves out of what is read.
SHOWN_BOARDS = {"internlist": ("Intern List", 3), "jobbank": ("Job Bank", 14)}


def shown(t: str = "") -> str:
    """SQL for the jobs people see: `t` is the jobs table's prefix, such as "j."."""
    boards = " OR ".join(f"({t}source='{b}' AND {t}last_seen >= strftime('%Y-%m-%dT%H:%M:%S','now','-{days} days'))"
                         for b, (_, days) in SHOWN_BOARDS.items())
    return f"({t}status='open' OR ({t}status='unverified' AND ({boards})))"


def unconfirmed(j: dict) -> str:
    """Same rule, for a loaded job: shown, but only a job board lists it. Returns the board's name, or ""."""
    name, days = SHOWN_BOARDS.get(j.get("source") or "", ("", 0))
    since = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%S")
    return name if j.get("status") == "unverified" and (j.get("last_seen") or "") >= since else ""


def upsert_job(db: DB, raw: RawJob, c: Classified, jd_dir: Path,
               keywords: list | None = None) -> tuple[int, str, list[dict]]:
    """Insert or merge a job. Returns (job_id, 'new'|'updated'|'unchanged', changes)."""
    keywords = keywords or []
    loc = c.primary
    fp = fingerprint(raw.company, raw.title, loc.city or (loc.country if loc.country != "Canada" else None), raw.req_id)
    ck = company_key(raw.company)
    now = now_iso()
    pay = c.pay or {}
    row = {
        "company": raw.company, "company_key": ck, "title": raw.title,
        "location_raw": " | ".join(raw.locations or []),
        "city": loc.city, "province": loc.province, "country": loc.country,
        "locations_json": json.dumps([l.label() for l in c.locations]),
        "work_mode": c.work_mode, "job_type": c.job_type, "seniority": c.seniority,
        "field": c.field, "field_scores_json": json.dumps(c.field_scores),
        "term_start": c.term_start,
        "term_length_months": c.term_lengths[0] if c.term_lengths else None,
        "term_lengths_json": json.dumps(c.term_lengths),
        "keywords_json": json.dumps([k.as_dict() for k in keywords]),
        "posted_at": c.posted_at, "posted_ts": c.posted_ts, "first_posted": c.first_posted,
        "deadline": c.deadline,
        "pay_min": pay.get("min"), "pay_max": pay.get("max"), "pay_period": pay.get("period"),
        "pay_text": pay.get("text"), "pay_currency": pay.get("currency"), "apply_url": raw.url, "source": raw.source,
        "board": raw.board_key, "req_id": raw.req_id,
        "credentials_json": json.dumps(c.credentials), "yoe_min": c.yoe,
        "flags_json": json.dumps(c.flags),
        "grad_eligibility": c.grad, "languages_json": json.dumps(c.languages),
        "education_json": json.dumps(c.education), "hiring_manager": c.hiring_manager,
        "description_hash": sha1(c.description_md or ""),
    }
    with _WRITE_LOCK, db.tx() as conn:
        src = conn.execute("SELECT job_id FROM job_sources WHERE board_key=? AND external_id=?",
                           (raw.board_key, raw.external_id)).fetchone()
        existing = None
        if src:
            existing = conn.execute("SELECT * FROM jobs WHERE id=?", (src[0],)).fetchone()
        if existing is None:
            existing = conn.execute("SELECT * FROM jobs WHERE fingerprint=?", (fp,)).fetchone()
        if existing is None:
            # loose merge across sources: same company + title + city, open, req ids compatible
            cand = conn.execute(
                "SELECT * FROM jobs WHERE company_key=? AND status IN ('open','unverified') AND IFNULL(city,'')=? AND IFNULL(country,'')=?",
                (ck, loc.city or "", loc.country or "")).fetchall()
            for r in cand:
                if title_key(r["title"]) == title_key(raw.title) and \
                        (not r["req_id"] or not raw.req_id or norm(r["req_id"]) == norm(raw.req_id)):
                    existing = r
                    break
        if existing is None:
            cols = ["fingerprint", "first_seen", "last_seen", "updated_at", "status", *row.keys()]
            # Only a job seen on the employer's own careers system is 'open'. One found only on a job
            # board is 'unverified' until the employer's site lists it too (see shown()).
            vals = [fp, now, now, now, "open" if raw.is_employer_ats else "unverified", *row.values()]
            cur = conn.execute(f"INSERT INTO jobs ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})", vals)
            job_id = cur.lastrowid
            status, changes = "new", []
        else:
            job_id = existing["id"]
            changes = []
            if not c.description_md and existing["jd_path"]:
                # the description didn't load this time: keep everything that was read from it before
                row = {k: v for k, v in row.items() if k in LISTING and v is not None}
            for k in MEANINGFUL:
                old, new = existing[k], row.get(k)
                if new is not None and old != new and not (old is None and k in ("pay_min", "pay_max") and new is None):
                    changes.append({"field": k, "old": old, "new": new, "at": now})
            # employer ATS link wins over an aggregator link
            if not raw.is_employer_ats and existing["apply_url"]:
                row["apply_url"] = existing["apply_url"]
                row["source"] = existing["source"]
                row["board"] = existing["board"]
            if not raw.is_employer_ats:
                # aggregator data never overwrites employer-sourced classification
                row = {k: v for k, v in row.items() if k in ("apply_url", "source", "board")}
            if row.get("posted_at", 1) is None:          # no date this time: keep the one we have
                del row["posted_at"]
            prev = json.loads(existing["changes_json"] or "[]")
            sets = dict(row)
            sets["last_seen"] = now
            if raw.is_employer_ats:                 # the employer's site is the only thing that (re)opens a job
                sets["status"] = "open"
                sets["closed_at"] = None
            if any(k in row and row[k] != existing[k] for k in ("job_type", "seniority", "yoe_min", "field")):
                sets["updated_at"] = now            # matches are worked out again
            if changes:
                sets["updated_at"] = now
                sets["changes_json"] = json.dumps((prev + changes)[-50:])
            assign = ",".join(f"{k}=?" for k in sets)
            conn.execute(f"UPDATE jobs SET {assign} WHERE id=?", [*sets.values(), job_id])
            reopened = raw.is_employer_ats and existing["status"] in ("closed", "unverified")
            status = "updated" if changes or reopened else "unchanged"
            if reopened:
                changes.append({"field": "status", "old": "closed", "new": "open", "at": now})
        conn.execute(
            "INSERT INTO job_sources (job_id, source, board_key, external_id, url, sig, is_employer_ats,"
            " first_seen, last_seen, active) VALUES (?,?,?,?,?,?,?,?,?,1)"
            " ON CONFLICT(board_key, external_id) DO UPDATE SET job_id=excluded.job_id,"
            " url=excluded.url, sig=excluded.sig, last_seen=excluded.last_seen, active=1",
            (job_id, raw.source, raw.board_key, raw.external_id, raw.url,
             raw.extra.get("listing_sig"), 1 if raw.is_employer_ats else 0, now, now))
    if c.description_md and (status == "new" or row.get("description_hash")):
        write_jd(db, job_id, raw, c, jd_dir)
    return job_id, status, changes


def write_jd(db: DB, job_id: int, raw: RawJob, c: Classified, jd_dir: Path) -> Path:
    jd_dir.mkdir(parents=True, exist_ok=True)
    p = jd_dir / f"{job_id}.md"
    loc = c.primary
    prov = PROV_NAMES.get(loc.province or "", loc.province or "")
    header = [
        f"# {raw.title}", "",
        f"- **Company:** {raw.company}",
        f"- **Location:** {', '.join(x for x in [loc.city, prov] if x) or loc.label()}"
        + (f" ({c.work_mode})" if c.work_mode else ""),
        f"- **Job type:** {c.job_type}  |  **Seniority:** {c.seniority}  |  **Field:** {c.field}",
    ]
    if c.term_start or c.term_lengths:
        header.append(f"- **Term:** {c.term_start or 'unknown start'}"
                      + (f", {'/'.join(map(str, c.term_lengths))} months" if c.term_lengths else ""))
    if c.pay:
        header.append(f"- **Pay:** {c.pay.get('text') or format_pay(c.pay.get('min'), c.pay.get('max'), c.pay.get('period'))}")
    if c.deadline:
        header.append(f"- **Deadline:** {c.deadline}")
    header += [f"- **Apply:** {raw.url}", f"- **Source:** {raw.source} ({raw.board_key})", "", "---", ""]
    p.write_text("\n".join(header) + (c.description_md or ""), encoding="utf-8")
    db.x("UPDATE jobs SET jd_path=? WHERE id=?", (str(p), job_id))
    return p


def format_pay(lo, hi, period, currency: str | None = None) -> str:
    if lo is None and hi is None:
        return ""
    code = currency or "CAD"
    sign = {"GBP": "£", "EUR": "€", "INR": "₹", "JPY": "¥"}.get(code, "$" if code in ("CAD", "USD", "AUD", "NZD", "SGD", "HKD") else code + " ")

    def f(v):
        if v is None:
            return "?"
        return f"{sign}{v:,.2f}" if v < 300 else f"{sign}{v:,.0f}"
    per = {"hour": "/hr", "year": "/yr", "month": "/mo", "week": "/wk"}.get(period or "", "")
    return f"{f(lo)}{'–' + f(hi) if hi and hi != lo else ''}{per}{' ' + code if currency and sign == '$' else ''}"


def close_missing(db: DB, board_key: str, seen_ids: set[str], partial: bool = False,
                  stale_days: int = 14, newest_abroad: bool = False) -> int:
    """Mark sources not seen this run inactive; close jobs with no active source left.
    For partial (keyword-limited) fetches, only sources unseen for `stale_days` are closed. With `newest_abroad` that
    holds for jobs outside Canada, because only the newest of those were read."""
    now = now_iso()
    closed = 0
    with _WRITE_LOCK, db.tx() as conn:
        rows = conn.execute("SELECT s.job_id, s.external_id, s.last_seen, j.country FROM job_sources s JOIN jobs j ON j.id=s.job_id"
                            " WHERE s.board_key=? AND s.active=1", (board_key,)).fetchall()
        for r in rows:
            if r["external_id"] in seen_ids:
                continue
            if partial or newest_abroad and r["country"] != "Canada":
                cut = conn.execute("SELECT julianday('now') - julianday(?)", (r["last_seen"],)).fetchone()[0]
                if cut is None or cut < stale_days:
                    continue
            conn.execute("UPDATE job_sources SET active=0 WHERE board_key=? AND external_id=?",
                         (board_key, r["external_id"]))
            # gone from the employer's own site = closed, even if a job board still lists it
            left = conn.execute("SELECT COUNT(*) FROM job_sources WHERE job_id=? AND active=1"
                                " AND is_employer_ats=1", (r["job_id"],)).fetchone()[0]
            if left == 0:
                cur = conn.execute("UPDATE jobs SET status='closed', closed_at=? WHERE id=?"
                                   " AND status IN ('open','unverified')", (now, r["job_id"]))
                closed += cur.rowcount
    return closed


def listing_sig(raw: RawJob) -> str:
    return sha1("|".join([raw.title or "", "/".join(raw.locations or []), str(raw.posted_at or ""),
                          str(raw.deadline or ""), str(raw.employment_type or "")]))


def have_detail(db: DB, board_key: str, external_id: str, sig: str | None = None) -> bool:
    """True when the posting is stored with its description and its listing hasn't changed."""
    r = db.one("SELECT j.jd_path, s.sig FROM job_sources s JOIN jobs j ON j.id=s.job_id"
               " WHERE s.board_key=? AND s.external_id=?", (board_key, external_id))
    if not (r and r.get("jd_path") and Path(r["jd_path"]).exists()):
        return False
    return sig is None or not r.get("sig") or r["sig"] == sig


def touch_source(db: DB, board_key: str, external_id: str) -> int | None:
    """Mark a known posting as seen without refetching details. Returns job id."""
    now = now_iso()
    with _WRITE_LOCK, db.tx() as conn:
        r = conn.execute("SELECT job_id, is_employer_ats FROM job_sources WHERE board_key=? AND external_id=?",
                         (board_key, external_id)).fetchone()
        if not r:
            return None
        conn.execute("UPDATE job_sources SET last_seen=?, active=1 WHERE board_key=? AND external_id=?",
                     (now, board_key, external_id))
        if r[1]:
            conn.execute("UPDATE jobs SET last_seen=?, status='open', closed_at=NULL WHERE id=?", (now, r[0]))
        else:
            conn.execute("UPDATE jobs SET last_seen=? WHERE id=?", (now, r[0]))
        return r[0]


def read_jd(job: dict) -> str:
    p = job.get("jd_path")
    if p and Path(p).exists():
        return Path(p).read_text(encoding="utf-8")
    return ""


def was_skipped(db: DB, board_key: str, external_id: str, days: float = 14) -> bool:
    """A posting we opened recently and set aside (e.g. outside Canada): don't open it again yet."""
    r = db.one("SELECT 1 FROM skipped_postings WHERE board_key=? AND external_id=?"
               " AND julianday('now') - julianday(at) < ?", (board_key, external_id, days))
    return bool(r)


def mark_skipped(db: DB, board_key: str, external_id: str, reason: str) -> None:
    with _WRITE_LOCK, db.tx() as conn:
        conn.execute("INSERT INTO skipped_postings (board_key, external_id, reason, at) VALUES (?,?,?,?)"
                     " ON CONFLICT(board_key, external_id) DO UPDATE SET reason=excluded.reason, at=excluded.at",
                     (board_key, external_id, reason, now_iso()))

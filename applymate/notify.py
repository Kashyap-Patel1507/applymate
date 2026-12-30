"""Per-profile notifications: email (SMTP), Telegram, Discord.

What is sent (each profile separately, to that profile's own channels only):
- New matches since the last run (never the same job twice). The first run records a baseline
  and sends one setup message instead of hundreds of alerts.
- Instant alerts: watchlist companies or score >= 80, sent as their own message at the top.
- Saved-search alerts (saved searches with notify on).
- "Board opened": a board (e.g. an early-talent portal) that had 0 matching jobs now has some.
- Deadline reminders 3 days and 1 day before (configurable) for saved / strong matches.
- Weekly digest.

Message line format: Score - Company - Title - City - Type - Pay - Deadline - Apply link

Secrets come only from environment variables:
  APPLYMATE_SMTP_HOST / _PORT / _USER / _PASSWORD / _FROM, APPLYMATE_TELEGRAM_BOT_TOKEN,
  APPLYMATE_DISCORD_WEBHOOK_URL, each overridable per profile as APPLYMATE_<PROFILE_ID>_<NAME>.
A job is only recorded as notified after at least one channel accepted the message.
"""
from __future__ import annotations

import json
import os
import smtplib
import ssl
from datetime import date, datetime, timedelta, timezone
from email.message import EmailMessage

import requests

from .config import Settings
from .db import DB
from .logging_setup import get_logger
from .profiles import Profile, list_profiles
from .store import format_pay
from .util import norm, now_iso

log = get_logger("notify")
INSTANT_SCORE = 80
MAX_LINES = 25


# ----------------------------------------------------------------------------- formatting
def job_line(j: dict) -> str:
    score = j.get("score")
    city = ", ".join(x for x in [j.get("city"), j.get("province")] if x) or \
        (f"Remote ({j.get('country') or 'location not stated'})" if j.get("work_mode") == "remote" else (j.get("location_raw") or j.get("country") or "Location not stated"))
    jt = j.get("job_type") or "-"
    if j.get("term_start"):
        jt += f" {j['term_start']}"
    pay = j.get("pay_text") or format_pay(j.get("pay_min"), j.get("pay_max"), j.get("pay_period"), j.get("pay_currency")) or "pay n/a"
    parts = [f"{score:.0f}" if score is not None else "-", j.get("company") or "", j.get("title") or "", city, jt,
             pay, f"deadline {j['deadline']}" if j.get("deadline") else "no deadline", j.get("apply_url") or ""]
    return " - ".join(parts)


# ----------------------------------------------------------------------------- channels
def _env(profile_id: str, name: str) -> str | None:
    return os.environ.get(f"APPLYMATE_{profile_id.upper().replace('-', '_')}_{name}") or \
        os.environ.get(f"APPLYMATE_{name}")


def channels_for(settings: Settings, p: Profile) -> list[str]:
    cfg = p.data.get("notifications") or {}
    chans = cfg.get("channels") or settings.get("notifications", "default_channels", default=["email"])
    return [c for c in chans if c in ("email", "telegram", "discord")]


def send_email(p: Profile, subject: str, body: str) -> bool:
    to = (p.data.get("notifications") or {}).get("email") or p.data.get("email")
    host = _env(p.id, "SMTP_HOST")
    if not to or not host:
        log.info("email not configured", extra={"data": {"profile": p.id}})
        return False
    msg = EmailMessage()
    msg["Subject"], msg["To"] = subject, to
    msg["From"] = _env(p.id, "SMTP_FROM") or _env(p.id, "SMTP_USER") or "applymate@localhost"
    msg.set_content(body)
    port = int(_env(p.id, "SMTP_PORT") or 587)
    try:
        if port == 465:
            s = smtplib.SMTP_SSL(host, port, timeout=30, context=ssl.create_default_context())
        else:
            s = smtplib.SMTP(host, port, timeout=30)
            s.starttls(context=ssl.create_default_context())
        with s:
            user, pw = _env(p.id, "SMTP_USER"), _env(p.id, "SMTP_PASSWORD")
            if user and pw:
                s.login(user, pw)
            s.send_message(msg)
        return True
    except (OSError, smtplib.SMTPException) as e:
        log.warning("email failed", extra={"data": {"profile": p.id, "err": str(e)[:200]}})
        return False


def _chunks(text: str, size: int) -> list[str]:
    out, cur = [], ""
    for line in text.splitlines(keepends=True):
        if len(cur) + len(line) > size and cur:
            out.append(cur)
            cur = ""
        cur += line[:size]
    return out + ([cur] if cur else [])


def send_telegram(p: Profile, text: str) -> bool:
    token = _env(p.id, "TELEGRAM_BOT_TOKEN")
    chat = (p.data.get("notifications") or {}).get("telegram_chat_id") or _env(p.id, "TELEGRAM_CHAT_ID")
    if not token or not chat:
        log.info("telegram not configured", extra={"data": {"profile": p.id}})
        return False
    try:
        for part in _chunks(text, 3900):
            r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                              json={"chat_id": chat, "text": part, "disable_web_page_preview": True}, timeout=20)
            if r.status_code != 200:
                log.warning("telegram failed", extra={"data": {"profile": p.id, "status": r.status_code}})
                return False
        return True
    except requests.RequestException as e:
        log.warning("telegram failed", extra={"data": {"profile": p.id, "err": str(e)[:200]}})
        return False


def send_discord(p: Profile, text: str) -> bool:
    cfg = p.data.get("notifications") or {}
    url = (os.environ.get(cfg["discord_webhook_env"]) if cfg.get("discord_webhook_env") else None) or \
        _env(p.id, "DISCORD_WEBHOOK_URL")
    if not url:
        log.info("discord not configured", extra={"data": {"profile": p.id}})
        return False
    try:
        for part in _chunks(text, 1900):
            r = requests.post(url, json={"content": part, "allowed_mentions": {"parse": []}}, timeout=20)
            if r.status_code not in (200, 204):
                log.warning("discord failed", extra={"data": {"profile": p.id, "status": r.status_code}})
                return False
        return True
    except requests.RequestException as e:
        log.warning("discord failed", extra={"data": {"profile": p.id, "err": str(e)[:200]}})
        return False


def deliver(settings: Settings, p: Profile, subject: str, body: str, dry_run: bool = False) -> bool:
    """Send to every configured channel of this profile. True if at least one accepted it."""
    if dry_run:
        print(f"--- [{p.id}] {subject}\n{body}\n")
        return True
    ok = False
    for ch in channels_for(settings, p):
        if ch == "email":
            ok |= send_email(p, subject, body)
        elif ch == "telegram":
            ok |= send_telegram(p, f"{subject}\n\n{body}")
        elif ch == "discord":
            ok |= send_discord(p, f"**{subject}**\n{body}")
    return ok


# ----------------------------------------------------------------------------- bookkeeping
def _sent(db: DB, pid: str, kind: str) -> set[int]:
    return {r["job_id"] for r in db.q("SELECT job_id FROM notifications WHERE profile_id=? AND kind=?", (pid, kind))}


def _mark(db: DB, pid: str, kind: str, job_ids) -> None:
    now = now_iso()
    with db.tx() as c:
        c.executemany("INSERT OR IGNORE INTO notifications (profile_id, job_id, kind, sent_at) VALUES (?,?,?,?)",
                      [(pid, j, kind, now) for j in job_ids])


def _run_state(db: DB, pid: str) -> dict:
    r = db.one("SELECT * FROM profile_runs WHERE profile_id=?", (pid,))
    if not r:
        db.x("INSERT INTO profile_runs (profile_id) VALUES (?)", (pid,))
        r = {"profile_id": pid, "last_notified_at": None, "last_digest_at": None, "last_snapshot_at": None}
    return r


def _set_state(db: DB, pid: str, col: str) -> None:
    assert col in ("last_notified_at", "last_digest_at", "last_snapshot_at")
    _run_state(db, pid)
    db.x(f"UPDATE profile_runs SET {col}=? WHERE profile_id=?", (now_iso(), pid))


def _matches(db: DB, pid: str) -> list[dict]:
    return db.q("SELECT j.*, pj.score, pj.flagged FROM profile_jobs pj JOIN jobs j ON j.id=pj.job_id"
                " WHERE pj.profile_id=? AND pj.kept=1 AND pj.flagged=0 AND j.status='open'"
                " ORDER BY pj.score DESC", (pid,))


def _lines(rows: list[dict]) -> str:
    body = "\n".join(job_line(j) for j in rows[:MAX_LINES])
    if len(rows) > MAX_LINES:
        body += f"\n…and {len(rows) - MAX_LINES} more in the dashboard."
    return body


# ----------------------------------------------------------------------------- senders
def send_new_matches(settings: Settings, db: DB, p: Profile, dry_run: bool = False) -> int:
    state = _run_state(db, p.id)
    rows = _matches(db, p.id)
    sent_before = _sent(db, p.id, "match")
    cfg = p.data.get("notifications") or {}
    n = 0
    if not state.get("last_notified_at"):
        # first run: baseline, one setup message
        top = rows[:5]
        body = (f"ApplyMate is watching {len(rows)} current matches for you. From now on you'll only "
                f"hear about new ones.\n\nTop matches right now:\n{_lines(top)}")
        if deliver(settings, p, f"ApplyMate: {len(rows)} current matches", body, dry_run):
            if not dry_run:
                _mark(db, p.id, "match", [j["id"] for j in rows])
                _set_state(db, p.id, "last_notified_at")
                _baseline_boards(db, p)
            return 1
        return 0
    new = [j for j in rows if j["id"] not in sent_before]
    watch = {norm(c) for c in p.data.get("watchlist_companies") or []}
    instant = [j for j in new if (j["score"] or 0) >= INSTANT_SCORE or norm(j["company"]) in watch
               or j.get("company_key") in watch] if cfg.get("instant_alerts", True) else []
    rest = [j for j in new if j not in instant]
    for group, subject in ((instant, f"🔥 ApplyMate: {len(instant)} strong / watchlist match{'es' if len(instant) != 1 else ''}"),
                           (rest, f"ApplyMate: {len(rest)} new match{'es' if len(rest) != 1 else ''}")):
        if group and deliver(settings, p, subject, _lines(group), dry_run):
            n += 1
            if not dry_run:  # undelivered jobs stay pending and are retried next run
                _mark(db, p.id, "match", [j["id"] for j in group])
    n += send_saved_search_alerts(settings, db, p, dry_run)
    n += send_board_opened(settings, db, p, dry_run)
    if not dry_run:
        _set_state(db, p.id, "last_notified_at")
    return n


def send_saved_search_alerts(settings: Settings, db: DB, p: Profile, dry_run: bool = False) -> int:
    from .search import SearchParams, search
    n = 0
    for s in db.q("SELECT * FROM saved_searches WHERE profile_id=? AND notify=1", (p.id,)):
        kind = f"search:{s['id']}"
        rows = search(db, settings, p, SearchParams.from_dict(json.loads(s["params_json"])))
        already = _sent(db, p.id, kind)
        if not s.get("last_checked_at"):  # first check: baseline only
            if not dry_run:
                _mark(db, p.id, kind, [j["id"] for j in rows])
                db.x("UPDATE saved_searches SET last_checked_at=? WHERE id=?", (now_iso(), s["id"]))
            continue
        new = [j for j in rows if j["id"] not in already]
        if new and deliver(settings, p, f"ApplyMate saved search '{s['name']}': {len(new)} new", _lines(new), dry_run):
            n += 1
            if not dry_run:
                _mark(db, p.id, kind, [j["id"] for j in new])
        if not dry_run:
            db.x("UPDATE saved_searches SET last_checked_at=? WHERE id=?", (now_iso(), s["id"]))
    return n


def _board_counts(db: DB, pid: str) -> dict[str, int]:
    rows = db.q("SELECT s.board_key, COUNT(DISTINCT j.id) n FROM job_sources s JOIN jobs j ON j.id=s.job_id"
                " JOIN profile_jobs pj ON pj.job_id=j.id AND pj.profile_id=? AND pj.kept=1"
                " WHERE j.status='open' AND s.active=1 GROUP BY s.board_key", (pid,))
    return {r["board_key"]: r["n"] for r in rows}


def _known_boards(db: DB) -> list[str]:
    return [r["board_key"] for r in db.q("SELECT DISTINCT board_key FROM job_sources")]


def _baseline_boards(db: DB, p: Profile) -> None:
    counts = _board_counts(db, p.id)
    now = now_iso()
    with db.tx() as c:
        for b in set(_known_boards(db)) | set(counts):
            c.execute("INSERT INTO board_counts (profile_id, board_key, count, updated_at) VALUES (?,?,?,?)"
                      " ON CONFLICT(profile_id, board_key) DO UPDATE SET count=excluded.count,"
                      " updated_at=excluded.updated_at", (p.id, b, counts.get(b, 0), now))


def send_board_opened(settings: Settings, db: DB, p: Profile, dry_run: bool = False) -> int:
    """Alert when a board that had 0 matching openings for this profile now has some
    (e.g. a bank's summer-student portal opening for the season)."""
    prev = {r["board_key"]: r["count"] for r in db.q("SELECT * FROM board_counts WHERE profile_id=?", (p.id,))}
    now_counts = _board_counts(db, p.id)
    opened = [(b, n) for b, n in now_counts.items() if n > 0 and prev.get(b) == 0]
    n = 0
    if opened:
        lines = []
        for b, cnt in opened:
            src, comp, board = (b.split(":", 2) + ["", ""])[:3]
            lines.append(f"{comp} ({src} board {board}) just opened {cnt} matching role{'s' if cnt > 1 else ''}")
        if deliver(settings, p, "ApplyMate: a job board just opened", "\n".join(lines), dry_run):
            n = 1
    if not dry_run and (n or not opened):
        _baseline_boards(db, p)
    return n


def send_reminders(settings: Settings, db: DB, p: Profile, dry_run: bool = False) -> int:
    days = sorted(settings.get("notifications", "deadline_reminder_days", default=[3, 1]), reverse=True)
    today = date.today()
    rows = db.q("SELECT j.*, pj.score, COALESCE(a.status,'new') AS app_status FROM jobs j"
                " JOIN profile_jobs pj ON pj.job_id=j.id AND pj.profile_id=? AND pj.kept=1"
                " LEFT JOIN applications a ON a.job_id=j.id AND a.profile_id=pj.profile_id"
                " WHERE j.status='open' AND j.deadline IS NOT NULL AND j.deadline >= ?"
                " AND (COALESCE(a.status,'new')='saved' OR (COALESCE(a.status,'new')='new' AND pj.score>=70))",
                (p.id, today.isoformat()))
    n = 0
    for d in days:
        kind = f"deadline:{d}"
        sent = _sent(db, p.id, kind)
        due = [j for j in rows if j["id"] not in sent and
               (date.fromisoformat(j["deadline"]) - today).days <= d]
        # don't send the 3-day reminder on the same day as the 1-day one
        smaller = [x for x in days if x < d]
        if smaller:
            due = [j for j in due if (date.fromisoformat(j["deadline"]) - today).days > max(smaller)]
        if due and deliver(settings, p, f"⏰ ApplyMate: {len(due)} deadline{'s' if len(due) > 1 else ''} within {d} day{'s' if d > 1 else ''}",
                           _lines(due), dry_run):
            n += 1
            if not dry_run:
                _mark(db, p.id, kind, [j["id"] for j in due])
    return n


def send_digest(settings: Settings, db: DB, p: Profile, dry_run: bool = False, force: bool = False) -> int:
    cfg = p.data.get("notifications") or {}
    if not force and not cfg.get("weekly_digest", True):
        return 0
    state = _run_state(db, p.id)
    last = state.get("last_digest_at")
    if not force and last and datetime.fromisoformat(last) > datetime.now(timezone.utc) - timedelta(days=7):
        return 0
    from .tracker import closing_soon, stats
    week = db.q("SELECT j.*, pj.score FROM profile_jobs pj JOIN jobs j ON j.id=pj.job_id WHERE pj.profile_id=?"
                " AND pj.kept=1 AND pj.flagged=0 AND j.status='open' AND pj.first_matched_at >= ?"
                " ORDER BY pj.score DESC", (p.id, (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()))
    st = stats(db, p.id)["by_status"]
    closing = closing_soon(db, p.id, 7)
    body = [f"New matches this week: {len(week)}", "", "Top 10:", _lines(week[:10]) or "(none)", "",
            "Tracker: " + (", ".join(f"{k} {v}" for k, v in st.items()) or "nothing tracked yet")]
    if closing:
        body += ["", "Closing in the next 7 days:", _lines(closing)]
    if deliver(settings, p, "ApplyMate weekly digest", "\n".join(body), dry_run):
        if not dry_run:
            _set_state(db, p.id, "last_digest_at")
        return 1
    return 0


def notify_after_run(settings: Settings, db: DB, rr=None, profile_ids: list[str] | None = None,
                     dry_run: bool = False) -> dict:
    """Called after each scheduled fetch: every profile gets only its own alerts."""
    out = {}
    if not settings.get("notifications", "enabled", default=True):
        return out
    for p in list_profiles(settings):
        if profile_ids and p.id not in profile_ids:
            continue
        try:
            out[p.id] = (send_new_matches(settings, db, p, dry_run) + send_reminders(settings, db, p, dry_run)
                         + send_digest(settings, db, p, dry_run))
        except Exception as e:  # one profile's bad config must not stop the others
            log.error("notify failed", extra={"data": {"profile": p.id, "err": f"{type(e).__name__}: {e}"[:300]}})
            out[p.id] = 0
    return out

"""Per-profile application tracker."""
from __future__ import annotations

from .db import DB
from .util import now_iso

STATUSES = ["new", "saved", "applied", "assessment", "interview", "offer", "rejected", "withdrawn"]


class TrackerError(Exception):
    pass


def applied_count(db: DB, job_id: int) -> int:
    """How many people using this ApplyMate have applied. Employers don't publish their own totals."""
    return db.one("SELECT COUNT(*) n FROM applications WHERE job_id=? AND status IN"
                  " ('applied','assessment','interview','offer','rejected')", (job_id,))["n"]


def get_status(db: DB, profile_id: str, job_id: int) -> str:
    r = db.one("SELECT status FROM applications WHERE profile_id=? AND job_id=?", (profile_id, job_id))
    return r["status"] if r else "new"


def set_status(db: DB, profile_id: str, job_id: int, status: str, note: str | None = None) -> str:
    status = status.lower().strip()
    if status not in STATUSES:
        raise TrackerError(f"unknown status {status!r}; choose from {', '.join(STATUSES)}")
    if not db.one("SELECT id FROM jobs WHERE id=?", (job_id,)):
        raise TrackerError(f"job {job_id} not found")
    now = now_iso()
    with db.tx() as c:
        prev = c.execute("SELECT notes FROM applications WHERE profile_id=? AND job_id=?",
                         (profile_id, job_id)).fetchone()
        notes = (prev[0] + "\n" if prev and prev[0] else "") + (f"[{now[:10]}] {status}: {note}" if note else "")
        c.execute("INSERT INTO applications (profile_id, job_id, status, updated_at, notes) VALUES (?,?,?,?,?)"
                  " ON CONFLICT(profile_id, job_id) DO UPDATE SET status=excluded.status,"
                  " updated_at=excluded.updated_at, notes=excluded.notes",
                  (profile_id, job_id, status, now, notes.strip() or None))
        c.execute("INSERT INTO application_events (profile_id, job_id, status, at, note) VALUES (?,?,?,?,?)",
                  (profile_id, job_id, status, now, note))
    return status


def mark_saved_if_new(db: DB, profile_id: str, job_id: int) -> None:
    if get_status(db, profile_id, job_id) == "new":
        set_status(db, profile_id, job_id, "saved", "documents generated")


def list_by_status(db: DB, profile_id: str, status: str | None = None) -> list[dict]:
    sql = ("SELECT j.*, a.status AS app_status, a.updated_at AS app_updated, a.notes,"
           " pj.score FROM applications a JOIN jobs j ON j.id=a.job_id"
           " LEFT JOIN profile_jobs pj ON pj.job_id=j.id AND pj.profile_id=a.profile_id"
           " WHERE a.profile_id=?")
    args: list = [profile_id]
    if status:
        sql += " AND a.status=?"
        args.append(status)
    return db.q(sql + " ORDER BY a.updated_at DESC", args)


def stats(db: DB, profile_id: str) -> dict:
    by_status = {r["status"]: r["n"] for r in db.q(
        "SELECT status, COUNT(*) n FROM applications WHERE profile_id=? GROUP BY status", (profile_id,))}
    weekly = db.q(
        "SELECT strftime('%Y-%W', j.first_seen) AS week, j.field, j.job_type, j.company, COUNT(*) n"
        " FROM profile_jobs pj JOIN jobs j ON j.id=pj.job_id WHERE pj.profile_id=? AND pj.kept=1"
        " AND j.first_seen >= date('now','-56 days') GROUP BY week, j.field, j.job_type, j.company",
        (profile_id,))
    return {"by_status": by_status, "weekly": weekly}


def closing_soon(db: DB, profile_id: str, days: int = 7) -> list[dict]:
    return db.q(
        "SELECT j.*, COALESCE(a.status,'new') AS app_status, pj.score FROM jobs j"
        " JOIN profile_jobs pj ON pj.job_id=j.id AND pj.profile_id=? AND pj.kept=1"
        " LEFT JOIN applications a ON a.job_id=j.id AND a.profile_id=pj.profile_id"
        " WHERE j.status='open' AND j.deadline IS NOT NULL AND j.deadline >= date('now')"
        " AND j.deadline <= date('now', ?) AND COALESCE(a.status,'new') IN ('new','saved')"
        " ORDER BY j.deadline", (profile_id, f"+{days} days"))


# ---------------------------------------------------------------- likes / hides
def set_mark(db: DB, profile_id: str, job_id: int, *, liked: bool | None = None,
             hidden: bool | None = None) -> dict:
    """Heart or hide a job for one profile. Returns the job's marks after the change."""
    if not db.one("SELECT id FROM jobs WHERE id=?", (job_id,)):
        raise TrackerError(f"job {job_id} not found")
    cur = marks(db, profile_id, [job_id]).get(job_id, {"liked": 0, "hidden": 0})
    new = {"liked": int(cur["liked"] if liked is None else bool(liked)),
           "hidden": int(cur["hidden"] if hidden is None else bool(hidden))}
    with db.tx() as c:
        c.execute("INSERT INTO job_marks (profile_id, job_id, liked, hidden, updated_at) VALUES (?,?,?,?,?)"
                  " ON CONFLICT(profile_id, job_id) DO UPDATE SET liked=excluded.liked,"
                  " hidden=excluded.hidden, updated_at=excluded.updated_at",
                  (profile_id, job_id, new["liked"], new["hidden"], now_iso()))
    return new


def marks(db: DB, profile_id: str, job_ids: list[int] | None = None) -> dict[int, dict]:
    rows = db.q("SELECT job_id, liked, hidden FROM job_marks WHERE profile_id=?", (profile_id,))
    want = set(job_ids) if job_ids is not None else None
    return {r["job_id"]: {"liked": r["liked"], "hidden": r["hidden"]} for r in rows
            if want is None or r["job_id"] in want}


APPLY_MODES = ("original", "tailored")


def record_submission(db: DB, profile_id: str, job_id: int, mode: str,
                      resume_path: str | None, cover_path: str | None) -> None:
    """Remember which resume was used to apply (your own, or one built for this job)."""
    if mode not in APPLY_MODES:
        raise TrackerError(f"unknown apply mode {mode!r}")
    with db.tx() as c:
        c.execute("INSERT INTO submissions (profile_id, job_id, mode, resume_path, cover_path, chosen_at)"
                  " VALUES (?,?,?,?,?,?) ON CONFLICT(profile_id, job_id) DO UPDATE SET mode=excluded.mode,"
                  " resume_path=excluded.resume_path, cover_path=excluded.cover_path, chosen_at=excluded.chosen_at",
                  (profile_id, job_id, mode, resume_path, cover_path, now_iso()))


def applications_by_company(db: DB, profile_id: str) -> list[dict]:
    """Every job you started an application for or built documents for, grouped by company."""
    rows = db.q(
        "SELECT j.id, j.title, j.company, j.apply_url, j.status AS job_status,"
        " COALESCE(a.status, 'new') AS app_status, a.updated_at AS app_updated,"
        " s.mode, s.chosen_at, s.resume_path AS s_resume, d.resume_path AS d_resume, d.cover_path AS d_cover,"
        " d.generated_at"
        " FROM jobs j"
        " LEFT JOIN submissions s ON s.job_id=j.id AND s.profile_id=?"
        " LEFT JOIN documents d ON d.job_id=j.id AND d.profile_id=?"
        " LEFT JOIN applications a ON a.job_id=j.id AND a.profile_id=?"
        " WHERE s.job_id IS NOT NULL OR d.job_id IS NOT NULL"
        " ORDER BY j.company COLLATE NOCASE, COALESCE(s.chosen_at, d.generated_at) DESC",
        (profile_id, profile_id, profile_id))
    groups: dict[str, list[dict]] = {}
    for r in rows:
        groups.setdefault(r["company"], []).append(r)
    return [{"company": k, "jobs": v} for k, v in groups.items()]

"""CSV import (jobs from login-only portals, e.g. university co-op boards) and CSV export."""
from __future__ import annotations

import csv
import io
from pathlib import Path

from .classify import classify
from .config import Settings, load_fields
from .db import DB
from .keywords import extract_keywords
from .models import RawJob
from .profiles import Profile
from .store import upsert_job
from .tracker import set_status
from .util import sha1

IMPORT_COLUMNS = ["company", "title", "location", "url", "description", "job_type", "deadline",
                  "posted", "pay", "req_id", "status", "notes"]


def import_csv(settings: Settings, db: DB, profile: Profile, path: Path) -> list[int]:
    """Columns (header row required): company, title, location, url, description, job_type,
    deadline, posted, pay, req_id, status, notes. Only company + title are mandatory."""
    fields = load_fields(settings)
    ids = []
    with open(path, newline="", encoding="utf-8-sig") as fh:
        for row in csv.DictReader(fh):
            row = {(k or "").strip().lower(): (v or "").strip() for k, v in row.items()}
            if not row.get("company") or not row.get("title"):
                continue
            ext = row.get("req_id") or sha1(f"{row['company']}|{row['title']}|{row.get('url', '')}")[:16]
            raw = RawJob(source="import", company=row["company"],
                         board_key=f"import:{profile.id}:csv", external_id=ext,
                         title=row["title"], url=row.get("url") or "",
                         locations=[row["location"]] if row.get("location") else [],
                         country="Canada", description_text=row.get("description") or "",
                         posted_at=row.get("posted") or None, deadline=row.get("deadline") or None,
                         employment_type=row.get("job_type") or None, req_id=row.get("req_id") or None,
                         extra={"pay_text": row.get("pay") or ""})
            c = classify(raw, fields)
            if not c.description_md:
                c.description_md = f"{raw.title} at {raw.company}"
            kws = extract_keywords(raw.title, c.description_md, profile.data.get("skills"), fields)
            job_id, _, _ = upsert_job(db, raw, c, settings.jd_dir, kws)
            ids.append(job_id)
            st = (row.get("status") or "saved").lower()
            set_status(db, profile.id, job_id, st if st else "saved", row.get("notes") or "imported")
    return ids


EXPORT_COLUMNS = ["id", "score", "status", "company", "title", "city", "province", "work_mode",
                  "job_type", "seniority", "field", "term_start", "term_length_months", "pay",
                  "posted_at", "deadline", "grad_eligibility", "flagged", "apply_url"]


def export_rows(rows: list[dict]) -> str:
    from .store import format_pay
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(EXPORT_COLUMNS)
    for r in rows:
        w.writerow([r.get("id"), r.get("score"), r.get("app_status") or "new", r.get("company"),
                    r.get("title"), r.get("city"), r.get("province"), r.get("work_mode"),
                    r.get("job_type"), r.get("seniority"), r.get("field"), r.get("term_start"),
                    r.get("term_length_months"),
                    format_pay(r.get("pay_min"), r.get("pay_max"), r.get("pay_period"), r.get("pay_currency")),
                    r.get("posted_at"), r.get("deadline"), r.get("grad_eligibility"),
                    r.get("flagged"), r.get("apply_url")])
    return buf.getvalue()

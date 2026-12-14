"""Share fetched jobs between machines without sharing anyone's personal data.

`export_bundle` writes a .tar.gz with a jobs-only SQLite file (jobs, job_sources, runs, health,
board_health, discovered_companies) plus data/jd/*.md. No profile tables, resumes, trackers or
documents are ever included. GitHub Actions uses it to publish fetched jobs to a data branch.

`import_bundle` merges a bundle (file path or https URL) into the local DB by job fingerprint,
so it is safe to use alongside local fetching. Profiles are then rescored locally.
"""
from __future__ import annotations

import io
import os
import shutil
import sqlite3
import tarfile
import tempfile
from pathlib import Path

import requests

from .config import Settings
from .db import DB
from .logging_setup import get_logger

log = get_logger("sync")
PUBLIC_TABLES = ["jobs", "job_sources", "runs", "health", "board_health", "discovered_companies"]
MAX_BUNDLE = 500 * 1024 * 1024


def export_bundle(settings: Settings, db: DB, out: Path) -> Path:
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        jobs_db = Path(tmp) / "jobs.db"
        src = sqlite3.connect(settings.db_path)
        dst = sqlite3.connect(jobs_db)
        for t in PUBLIC_TABLES:
            sql = src.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (t,)).fetchone()
            if not sql:
                continue
            dst.execute(sql[0])
            cols = [r[1] for r in src.execute(f"PRAGMA table_info({t})")]
            rows = src.execute(f"SELECT {','.join(cols)} FROM {t}").fetchall()
            dst.executemany(f"INSERT INTO {t} ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})", rows)
        dst.commit()
        dst.close()
        src.close()
        with tarfile.open(out, "w:gz") as tar:
            tar.add(jobs_db, arcname="jobs.db")
            if settings.jd_dir.exists():
                for f in sorted(settings.jd_dir.glob("*.md")):
                    tar.add(f, arcname=f"jd/{f.name}")
    return out


def _download(url: str) -> bytes:
    headers = {"User-Agent": "ApplyMate/0.1 (job-search tool)"}
    token = os.environ.get("APPLYMATE_GITHUB_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if token and urlparse_host(url).endswith(("github.com", "githubusercontent.com")):
        headers["Authorization"] = f"Bearer {token}"
    with requests.get(url, headers=headers, timeout=120, stream=True) as r:
        r.raise_for_status()
        buf = io.BytesIO()
        for chunk in r.iter_content(1 << 16):
            buf.write(chunk)
            if buf.tell() > MAX_BUNDLE:
                raise ValueError("bundle too large")
        return buf.getvalue()


def urlparse_host(url: str) -> str:
    from urllib.parse import urlparse
    return (urlparse(url).hostname or "").lower()


def import_bundle(settings: Settings, db: DB, src: str) -> dict:
    data = _download(src) if src.startswith("https://") else Path(src).read_bytes()
    stats = {"jobs_new": 0, "jobs_updated": 0, "jd_files": 0}
    with tempfile.TemporaryDirectory() as tmp:
        tmpd = Path(tmp)
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
            for m in tar.getmembers():
                # only regular files with expected names: no links, no path traversal
                if not m.isfile():
                    continue
                if m.name == "jobs.db" or (m.name.startswith("jd/") and m.name.count("/") == 1
                                           and m.name.endswith(".md") and m.name[3:-3].isdigit()):
                    target = tmpd / m.name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with tar.extractfile(m) as fh, open(target, "wb") as out:
                        shutil.copyfileobj(fh, out)
        remote = sqlite3.connect(tmpd / "jobs.db")
        remote.row_factory = sqlite3.Row
        local_cols = {r["name"] for r in db.q("PRAGMA table_info(jobs)")}
        src_cols = [r[1] for r in remote.execute("PRAGMA table_info(jobs)") if r[1] in local_cols and r[1] != "id"]
        idmap: dict[int, int] = {}
        settings.jd_dir.mkdir(parents=True, exist_ok=True)
        with db.tx() as c:
            for row in remote.execute("SELECT * FROM jobs"):
                existing = c.execute("SELECT id, updated_at FROM jobs WHERE fingerprint=?", (row["fingerprint"],)).fetchone()
                vals = [row[k] for k in src_cols]
                if existing:
                    lid = existing[0]
                    if (row["updated_at"] or "") >= (existing[1] or "") or row["status"] != "open":
                        c.execute(f"UPDATE jobs SET {', '.join(f'{k}=?' for k in src_cols)} WHERE id=?", [*vals, lid])
                        stats["jobs_updated"] += 1
                else:
                    cur = c.execute(f"INSERT INTO jobs ({','.join(src_cols)}) VALUES ({','.join('?' * len(src_cols))})", vals)
                    lid = cur.lastrowid
                    stats["jobs_new"] += 1
                idmap[row["id"]] = lid
            s_cols = [r[1] for r in remote.execute("PRAGMA table_info(job_sources)")]
            for row in remote.execute("SELECT * FROM job_sources"):
                d = dict(zip(s_cols, row))
                if d["job_id"] not in idmap:
                    continue
                d["job_id"] = idmap[d["job_id"]]
                c.execute(f"INSERT OR REPLACE INTO job_sources ({','.join(d)}) VALUES ({','.join('?' * len(d))})",
                          list(d.values()))
            for t in ("board_health", "discovered_companies"):
                cols = [r[1] for r in remote.execute(f"PRAGMA table_info({t})")]
                for row in remote.execute(f"SELECT * FROM {t}"):
                    c.execute(f"INSERT OR REPLACE INTO {t} ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                              list(row))
        remote.close()
        # JD files: renumber to local ids, rewrite jd_path
        for rid, lid in idmap.items():
            f = tmpd / "jd" / f"{rid}.md"
            if f.exists():
                dest = settings.jd_dir / f"{lid}.md"
                shutil.copyfile(f, dest)
                stats["jd_files"] += 1
                db.x("UPDATE jobs SET jd_path=? WHERE id=?", (str(dest), lid))
    return stats

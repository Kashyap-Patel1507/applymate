"""SQLite storage.

Shared tables: jobs, job_sources, runs, health, board_health.
Per-profile tables (always keyed by profile_id): profile_jobs, applications, application_events,
documents, saved_searches, notifications, board_counts, profile_runs.
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterable

SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS jobs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  fingerprint TEXT UNIQUE NOT NULL,
  company TEXT NOT NULL,
  company_key TEXT NOT NULL,
  title TEXT NOT NULL,
  location_raw TEXT,
  city TEXT, province TEXT, country TEXT,
  locations_json TEXT,
  work_mode TEXT,
  job_type TEXT,
  seniority TEXT,
  field TEXT,
  field_scores_json TEXT,
  term_start TEXT,
  term_length_months INTEGER,
  term_lengths_json TEXT,
  keywords_json TEXT,
  posted_at TEXT,
  posted_ts TEXT,                -- exact UTC time, when the source gives one
  first_posted TEXT,             -- original date written in the posting itself (feeds often restamp posted_at)
  deadline TEXT,
  pay_min REAL, pay_max REAL, pay_period TEXT, pay_text TEXT, pay_currency TEXT,
  apply_url TEXT,
  source TEXT,
  board TEXT,
  req_id TEXT,
  credentials_json TEXT,
  yoe_min REAL,
  flags_json TEXT,
  grad_eligibility TEXT,
  languages_json TEXT,
  education_json TEXT,
  hiring_manager TEXT,
  description_hash TEXT,
  jd_path TEXT,
  status TEXT NOT NULL DEFAULT 'open',
  first_seen TEXT NOT NULL,
  last_seen TEXT NOT NULL,
  closed_at TEXT,
  updated_at TEXT,
  changes_json TEXT
);
CREATE INDEX IF NOT EXISTS idx_jobs_company ON jobs(company_key);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);
CREATE INDEX IF NOT EXISTS idx_jobs_first_seen ON jobs(first_seen);

CREATE TABLE IF NOT EXISTS job_sources (
  job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
  source TEXT NOT NULL,          -- adapter name (workday, greenhouse, ... jobbank)
  board_key TEXT NOT NULL,       -- source:company:board
  external_id TEXT NOT NULL,
  url TEXT,
  sig TEXT,                      -- listing signature; detail refetched only when it changes
  is_employer_ats INTEGER NOT NULL DEFAULT 1,
  first_seen TEXT, last_seen TEXT,
  active INTEGER NOT NULL DEFAULT 1,
  PRIMARY KEY (board_key, external_id)
);
CREATE INDEX IF NOT EXISTS idx_sources_job ON job_sources(job_id);

CREATE TABLE IF NOT EXISTS runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  started_at TEXT, finished_at TEXT, dry_run INTEGER, args_json TEXT, stats_json TEXT
);
CREATE TABLE IF NOT EXISTS health (
  run_id INTEGER, source TEXT, company TEXT, board TEXT,
  fetched INTEGER, new INTEGER, updated INTEGER, closed INTEGER, kept INTEGER,
  errors INTEGER, error_msg TEXT, status TEXT
);
CREATE TABLE IF NOT EXISTS board_health (
  board_key TEXT PRIMARY KEY, consecutive_failures INTEGER NOT NULL DEFAULT 0,
  needs_fixing INTEGER NOT NULL DEFAULT 0, last_status TEXT, last_count INTEGER,
  last_run_at TEXT, last_error TEXT
);
CREATE TABLE IF NOT EXISTS discovered_companies (
  name TEXT PRIMARY KEY, seen_via TEXT, sample_url TEXT, first_seen TEXT, resolved INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS profile_jobs (
  profile_id TEXT NOT NULL,
  job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
  score REAL, kept INTEGER, flagged INTEGER,
  flag_reasons_json TEXT, matched_json TEXT, missing_json TEXT, breakdown_json TEXT,
  computed_at TEXT, first_matched_at TEXT, drop_reason TEXT,
  PRIMARY KEY (profile_id, job_id)
);
CREATE INDEX IF NOT EXISTS idx_pj_score ON profile_jobs(profile_id, score);

CREATE TABLE IF NOT EXISTS applications (
  profile_id TEXT NOT NULL, job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
  status TEXT NOT NULL DEFAULT 'new', updated_at TEXT, notes TEXT,
  PRIMARY KEY (profile_id, job_id)
);
CREATE TABLE IF NOT EXISTS application_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  profile_id TEXT NOT NULL, job_id INTEGER NOT NULL, status TEXT, at TEXT, note TEXT
);
CREATE TABLE IF NOT EXISTS skipped_postings (
  board_key TEXT NOT NULL, external_id TEXT NOT NULL, reason TEXT, at TEXT,
  PRIMARY KEY (board_key, external_id)
);
CREATE TABLE IF NOT EXISTS submissions (
  profile_id TEXT NOT NULL, job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
  mode TEXT NOT NULL, resume_path TEXT, cover_path TEXT, chosen_at TEXT,
  PRIMARY KEY (profile_id, job_id)
);
CREATE TABLE IF NOT EXISTS auto_applications (
  profile_id TEXT NOT NULL, job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
  state TEXT NOT NULL, note TEXT, updated_at TEXT, sent_at TEXT,
  PRIMARY KEY (profile_id, job_id)
);
CREATE TABLE IF NOT EXISTS ai_fit (                 -- Claude's view of a job title, for what this person wants (ai_match.py)
  profile_id TEXT NOT NULL, title TEXT NOT NULL, about TEXT NOT NULL, fit INTEGER NOT NULL, field TEXT, at TEXT NOT NULL,
  PRIMARY KEY (profile_id, title)
);
CREATE INDEX IF NOT EXISTS idx_ai_fit_title ON ai_fit(title, field);
CREATE TABLE IF NOT EXISTS ai_similar (query TEXT PRIMARY KEY, titles_json TEXT NOT NULL, at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS job_marks (
  profile_id TEXT NOT NULL, job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
  liked INTEGER NOT NULL DEFAULT 0, hidden INTEGER NOT NULL DEFAULT 0, updated_at TEXT,
  PRIMARY KEY (profile_id, job_id)
);
CREATE TABLE IF NOT EXISTS documents (
  profile_id TEXT NOT NULL, job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
  folder TEXT, resume_path TEXT, cover_path TEXT, notes_path TEXT,
  coverage REAL, before_coverage REAL, parse_ok INTEGER, generated_at TEXT, method TEXT,
  PRIMARY KEY (profile_id, job_id)
);
CREATE TABLE IF NOT EXISTS saved_searches (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  profile_id TEXT NOT NULL, name TEXT NOT NULL, params_json TEXT NOT NULL,
  notify INTEGER NOT NULL DEFAULT 0, created_at TEXT, last_checked_at TEXT
);
CREATE TABLE IF NOT EXISTS notifications (
  profile_id TEXT NOT NULL, job_id INTEGER NOT NULL, kind TEXT NOT NULL, sent_at TEXT,
  PRIMARY KEY (profile_id, job_id, kind)
);
CREATE TABLE IF NOT EXISTS board_counts (
  profile_id TEXT NOT NULL, board_key TEXT NOT NULL, count INTEGER, updated_at TEXT,
  PRIMARY KEY (profile_id, board_key)
);
CREATE TABLE IF NOT EXISTS profile_runs (
  profile_id TEXT PRIMARY KEY, last_notified_at TEXT, last_digest_at TEXT, last_snapshot_at TEXT
);
"""

JSON_COLS = {"term_lengths_json", "keywords_json", "locations_json", "field_scores_json", "credentials_json", "flags_json",
             "languages_json", "education_json", "changes_json", "flag_reasons_json",
             "matched_json", "missing_json", "breakdown_json", "params_json", "args_json",
             "stats_json"}


def row_to_dict(row: sqlite3.Row | None) -> dict | None:
    if row is None:
        return None
    d = dict(row)
    for k in list(d):
        if k in JSON_COLS and isinstance(d[k], str):
            try:
                d[k[:-5]] = json.loads(d[k])
            except ValueError:
                d[k[:-5]] = None
    return d


class DB:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()
        self._open_schema()
        self._relink_descriptions()

    def _relink_descriptions(self) -> None:
        """jobs.jd_path is absolute, so it breaks when the project folder is moved or renamed.
        Point such rows at the same file in the current data folder, if it is there."""
        jd = self.path.resolve().parent / "jd"
        prefix = f"{jd}{os.sep}"
        with self.tx() as c:
            rows = c.execute("SELECT id, jd_path FROM jobs WHERE jd_path IS NOT NULL"
                             " AND substr(jd_path,1,?)<>?", (len(prefix), prefix)).fetchall()
            c.executemany("UPDATE jobs SET jd_path=? WHERE id=?", [
                (str(jd / f"{i}.md"), i) for i, old in rows
                if not os.path.exists(old) and (jd / f"{i}.md").exists()])

    def _open_schema(self) -> None:
        with self.connect() as c:
            c.executescript(SCHEMA)
            for col in ("posted_ts", "first_posted", "pay_currency"):
                if col in {r[1] for r in c.execute("PRAGMA table_info(jobs)")}:
                    continue
                try:                                       # older database
                    c.execute(f"ALTER TABLE jobs ADD COLUMN {col} TEXT")
                except sqlite3.OperationalError as e:      # another process added it first
                    if "duplicate column" not in str(e):
                        raise
                    continue
                if col == "first_posted":
                    self._fill_first_posted(c)

    @staticmethod
    def _fill_first_posted(c) -> None:
        from .util import original_date
        found = []
        for i, posted, path in c.execute("SELECT id, posted_at, jd_path FROM jobs WHERE jd_path IS NOT NULL").fetchall():
            try:
                text = Path(path).read_text(encoding="utf-8").split("\n---\n", 1)[-1]
            except OSError:
                continue
            if day := original_date(text, posted):
                found.append((day, i))
        c.executemany("UPDATE jobs SET first_posted=? WHERE id=?", found)

    def connect(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(self.path, timeout=30, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys=ON")
            self._local.conn = conn
        return conn

    @contextmanager
    def tx(self):
        c = self.connect()
        try:
            yield c
            c.commit()
        except Exception:
            c.rollback()
            raise

    def q(self, sql: str, params: Iterable[Any] = ()) -> list[dict]:
        return [row_to_dict(r) for r in self.connect().execute(sql, tuple(params)).fetchall()]

    def one(self, sql: str, params: Iterable[Any] = ()) -> dict | None:
        return row_to_dict(self.connect().execute(sql, tuple(params)).fetchone())

    def x(self, sql: str, params: Iterable[Any] = ()) -> sqlite3.Cursor:
        with self.tx() as c:
            return c.execute(sql, tuple(params))

    def close(self) -> None:
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            conn.close()
            self._local.conn = None

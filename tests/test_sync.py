import io
import sqlite3
import tarfile

from applymate.db import DB
from applymate.pipeline import score_profile
from applymate.sync import export_bundle, import_bundle
from applymate.tracker import set_status
from test_matching import job_row


def test_bundle_has_no_personal_data(settings, db, fields, profile, tmp_path):
    j, _ = job_row(db, settings, fields, "Data Analyst", "SQL and Power BI")
    score_profile(settings, db, profile)
    set_status(db, "jordan", j["id"], "applied", "private note")
    out = export_bundle(settings, db, tmp_path / "jobs.tar.gz")
    with tarfile.open(out) as tar:
        names = tar.getnames()
        tar.extract("jobs.db", tmp_path, filter="data")
    assert "jobs.db" in names and f"jd/{j['id']}.md" in names
    assert not any("profiles" in n or n.endswith(".pdf") or n.endswith(".yaml") for n in names)
    tables = {r[0] for r in sqlite3.connect(tmp_path / "jobs.db").execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert "jobs" in tables and not tables & {"applications", "profile_jobs", "documents", "notifications",
                                              "saved_searches", "application_events"}


def test_import_merges_by_fingerprint(settings, db, fields, profile, tmp_path):
    j, _ = job_row(db, settings, fields, "Data Analyst", "SQL and Power BI")
    out = export_bundle(settings, db, tmp_path / "b.tar.gz")
    # a second machine with its own DB already holding a different job
    other = DB(tmp_path / "other.db")
    job_row(other, settings, fields, "Payroll Clerk", "payroll")
    st = import_bundle(settings, other, str(out))
    assert st["jobs_new"] == 1 and st["jd_files"] == 1
    titles = {r["title"] for r in other.q("SELECT title FROM jobs")}
    assert titles == {"Data Analyst", "Payroll Clerk"}
    again = import_bundle(settings, other, str(out))
    assert again["jobs_new"] == 0                       # idempotent


def test_import_ignores_unsafe_members(settings, db, fields, tmp_path):
    job_row(db, settings, fields, "Data Analyst", "SQL")
    good = export_bundle(settings, db, tmp_path / "g.tar.gz")
    evil = tmp_path / "evil.tar.gz"
    with tarfile.open(good) as src, tarfile.open(evil, "w:gz") as dst:
        for m in src.getmembers():
            dst.addfile(m, src.extractfile(m))
        payload = b"pwned"
        for name in ("../../escape.md", "jd/../../x.md", "jd/abc.md"):
            ti = tarfile.TarInfo(name)
            ti.size = len(payload)
            dst.addfile(ti, io.BytesIO(payload))
    import_bundle(settings, DB(tmp_path / "o.db"), str(evil))
    assert not (tmp_path.parent / "escape.md").exists() and not (settings.root / "x.md").exists()

from applymate.classify import classify
from applymate.models import RawJob
from applymate.store import close_missing, fingerprint, upsert_job


def mk(ext="1", title="Data Analyst", loc="Toronto, ON", body="SQL and Power BI. Salary $60,000 - $70,000 per year.",
       source="greenhouse", board="greenhouse:co:co", employer=True, req=None, deadline=None, company="Acme Inc."):
    return RawJob(source=source, company=company, board_key=board, external_id=ext, title=title, url=f"https://{source}/{ext}",
                  locations=[loc], description_text=body, is_employer_ats=employer, req_id=req, deadline=deadline)


def test_fingerprint_normalizes():
    assert fingerprint("Acme Inc.", "Data Analyst", "Toronto", "R1") == fingerprint("ACME", "data  analyst", "toronto", "r1")
    assert fingerprint("Acme", "Data Analyst", "Toronto", None) != fingerprint("Acme", "Data Analyst", "Ottawa", None)


def test_dedup_across_sources_keeps_employer_link(settings, db, fields):
    j1, s1, _ = upsert_job(db, mk(), classify(mk(), fields), settings.jd_dir)
    agg = mk(ext="jb9", source="jobbank", board="jobbank:jobbank:search", employer=False)
    j2, s2, _ = upsert_job(db, agg, classify(agg, fields), settings.jd_dir)
    assert j1 == j2 and s1 == "new"
    row = db.one("SELECT * FROM jobs WHERE id=?", (j1,))
    assert row["apply_url"] == "https://greenhouse/1" and row["source"] == "greenhouse"
    assert db.one("SELECT COUNT(*) n FROM job_sources WHERE job_id=?", (j1,))["n"] == 2
    assert (settings.jd_dir / f"{j1}.md").exists()


def test_changes_reported_and_lifecycle(settings, db, fields):
    a = mk(deadline="2026-12-20")
    jid, _, _ = upsert_job(db, a, classify(a, fields), settings.jd_dir)
    b = mk(deadline="2026-12-31", body="SQL. Salary $65,000 - $75,000 per year.")
    _, status, changes = upsert_job(db, b, classify(b, fields), settings.jd_dir)
    assert status == "updated" and {c["field"] for c in changes} >= {"deadline", "pay_min"}
    # disappears from source -> closed, never deleted
    assert close_missing(db, "greenhouse:co:co", seen_ids=set()) == 1
    row = db.one("SELECT * FROM jobs WHERE id=?", (jid,))
    assert row["status"] == "closed" and row["closed_at"]
    # comes back -> reopened and reported as updated
    _, status, _ = upsert_job(db, b, classify(b, fields), settings.jd_dir)
    assert status == "updated" and db.one("SELECT status FROM jobs WHERE id=?", (jid,))["status"] == "open"


def test_partial_fetch_does_not_close_recent(settings, db, fields):
    a = mk()
    upsert_job(db, a, classify(a, fields), settings.jd_dir)
    assert close_missing(db, "greenhouse:co:co", set(), partial=True) == 0


def test_job_board_only_jobs_wait_until_employer_site_lists_them(settings, db, fields):
    agg = mk(ext="az1", source="adzuna", board="adzuna:adzuna:search", employer=False)
    jid, _, _ = upsert_job(db, agg, classify(agg, fields), settings.jd_dir)
    assert db.one("SELECT status FROM jobs WHERE id=?", (jid,))["status"] == "unverified"   # hidden
    upsert_job(db, agg, classify(agg, fields), settings.jd_dir)                              # seen again
    assert db.one("SELECT status FROM jobs WHERE id=?", (jid,))["status"] == "unverified"
    emp = mk()                                                                                # employer lists it
    jid2, _, _ = upsert_job(db, emp, classify(emp, fields), settings.jd_dir)
    row = db.one("SELECT status, apply_url FROM jobs WHERE id=?", (jid,))
    assert jid2 == jid and row == {"status": "open", "apply_url": "https://greenhouse/1"}


def test_gone_from_employer_site_closes_even_if_job_board_still_lists_it(settings, db, fields):
    emp = mk()
    jid, _, _ = upsert_job(db, emp, classify(emp, fields), settings.jd_dir)
    agg = mk(ext="li7", source="jobbank", board="jobbank:jobbank:search", employer=False)
    upsert_job(db, agg, classify(agg, fields), settings.jd_dir)
    assert close_missing(db, "greenhouse:co:co", set()) == 1                  # employer dropped it
    assert db.one("SELECT status FROM jobs WHERE id=?", (jid,))["status"] == "closed"
    upsert_job(db, agg, classify(agg, fields), settings.jd_dir)                # board still shows it
    assert db.one("SELECT status FROM jobs WHERE id=?", (jid,))["status"] == "closed"


def test_older_database_gets_posted_ts_column(tmp_path):
    from applymate.db import DB
    d = DB(tmp_path / "old.db")
    d.x("ALTER TABLE jobs DROP COLUMN posted_ts")
    d.close()
    d = DB(tmp_path / "old.db")
    assert "posted_ts" in {r["name"] for r in d.q("PRAGMA table_info(jobs)")}


def test_upgrade_survives_processes_starting_together(tmp_path):
    import subprocess
    import sys
    from applymate.db import DB
    d = DB(tmp_path / "old.db")
    d.x("ALTER TABLE jobs DROP COLUMN posted_ts")
    d.close()
    code = "import sys; from pathlib import Path; from applymate.db import DB; DB(Path(sys.argv[1]))"
    ps = [subprocess.Popen([sys.executable, "-c", code, str(tmp_path / "old.db")]) for _ in range(6)]
    assert [p.wait() for p in ps] == [0] * 6


def test_descriptions_survive_moving_the_project_folder(tmp_path):
    import shutil
    from applymate.db import DB
    from applymate.store import read_jd
    old, new = tmp_path / "Projects" / "data", tmp_path / "Project" / "data"
    d = DB(old / "a.db")
    (old / "jd").mkdir()
    (old / "jd" / "1.md").write_text("the description")
    d.x("INSERT INTO jobs (id, fingerprint, company, company_key, title, first_seen, last_seen, jd_path)"
        " VALUES (1,'f','A','a','T','2026-01-01','2026-01-01',?)", (str((old / "jd" / "1.md").resolve()),))
    d.close()
    new.parent.mkdir()
    shutil.move(old, new)
    d = DB(new / "a.db")
    assert read_jd(d.one("SELECT * FROM jobs")) == "the description"


def test_older_database_gets_original_dates(settings, db, fields):
    from applymate.db import DB
    from test_matching import job_row
    job_row(db, settings, fields, "Analyst", "Posted Date: 2026-12-01", posted_at="2026-12-20")
    db.x("ALTER TABLE jobs DROP COLUMN first_posted")
    db.close()
    assert DB(settings.db_path).one("SELECT first_posted FROM jobs")["first_posted"] == "2026-12-01"

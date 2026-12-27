import os
import yaml

from applymate.pipeline import run_fetch

from conftest import FakeHttp


def _page(title, city, region, country):
    return ('<script type="application/ld+json">{"@type":"JobPosting","title":"%s","description":"<p>SQL</p>",'
            '"jobLocation":{"@type":"Place","address":{"addressLocality":"%s","addressRegion":"%s",'
            '"addressCountry":"%s"}}}</script>' % (title, city, region, country))


def test_sitemap_fetch_keeps_canada_and_does_not_reopen_foreign_pages(settings, db):
    settings.companies_path.write_text(yaml.safe_dump({"companies": [{"name": "Maple Bank", "key": "maple", "boards": [
        {"ats": "sitemap_jsonld", "sitemap_url": "https://jobs.maple.com/sitemap.xml", "link_pattern": "/job/"}]}]}))
    sm = ("<urlset><url><loc>https://jobs.maple.com/job/A1/Analyst</loc></url>"
          "<url><loc>https://jobs.maple.com/job/B2/Engineer</loc></url></urlset>")
    http = FakeHttp({"sitemap.xml": sm, "/job/A1": _page("Analyst", "Toronto", "ON", "CA"),
                     "/job/B2": _page("Engineer", "Bangalore", "KA", "IN")})
    rr = run_fetch(settings, db, http)
    assert rr.totals()["kept"] == 1
    assert db.one("SELECT COUNT(*) n FROM skipped_postings")["n"] == 1
    opened = [u for u, _ in http.calls if "/job/" in u]
    rr2 = run_fetch(settings, db, http)
    again = [u for u, _ in http.calls if "/job/" in u][len(opened):]
    assert again == []                                     # neither page opened a second time
    assert db.one("SELECT status FROM jobs WHERE title='Analyst'")["status"] == "open"


def test_recheck_locations_closes_california_jobs_for_good(settings, db):
    from applymate.pipeline import recheck_locations
    settings.companies_path.write_text(yaml.safe_dump({"companies": [{"name": "Maple Bank", "key": "maple", "boards": [
        {"ats": "sitemap_jsonld", "sitemap_url": "https://jobs.maple.com/sitemap.xml", "link_pattern": "/job/"}]}]}))
    sm = ("<urlset><url><loc>https://jobs.maple.com/job/A1/Analyst</loc></url>"
          "<url><loc>https://jobs.maple.com/job/B2/Engineer</loc></url></urlset>")
    http = FakeHttp({"sitemap.xml": sm, "/job/A1": _page("Analyst", "Toronto", "ON", "CA"),
                     "/job/B2": _page("Engineer", "Ottawa", "ON", "CA")})
    run_fetch(settings, db, http)
    db.x("UPDATE jobs SET location_raw='San Jose, CA, US' WHERE title='Engineer'")   # stored by the old rules
    status = lambda t: db.one("SELECT status FROM jobs WHERE title=?", (t,))["status"]
    assert [j["title"] for j in recheck_locations(db, dry_run=True)] == ["Engineer"]
    assert status("Engineer") == "open"
    recheck_locations(db)
    assert (status("Engineer"), status("Analyst")) == ("closed", "open")
    run_fetch(settings, db, http)
    assert (status("Engineer"), status("Analyst")) == ("closed", "open")


def test_boards_read_longest_ago_come_first(settings, db):
    from applymate.pipeline import oldest_first
    B = [({"name": n, "key": n.lower()}, {"ats": "lever", "token": n.lower()}) for n in ("Aa", "Bb", "Cc")]
    run = db.x("INSERT INTO runs (started_at, finished_at) VALUES ('2026-12-01','2026-12-02')").lastrowid
    db.x("INSERT INTO health (run_id, source, company, board, status) VALUES (?,?,?,?,?)", (run, "lever", "Aa", "aa", "ok"))
    for name, why in (("Bb", "x asked us to slow down; trying again later"), ("Cc", "HTTP 429 with captcha")):
        db.x("INSERT INTO health (run_id, source, company, board, status, error_msg) VALUES (?,?,?,?,?,?)",
             (run, "lever", name, name.lower(), "blocked", why))
    assert [c["name"] for c, _ in oldest_first(db, B)] == ["Bb", "Aa", "Cc"]        # Bb was never tried


def test_closed_jobs_do_not_force_a_full_rescore(settings, db, fields, profile):
    from applymate.pipeline import score_profile
    from test_matching import job_row
    a, _ = job_row(db, settings, fields, "Data Analyst", "## Requirements\n- SQL", company="One")
    job_row(db, settings, fields, "Data Analyst II", "## Requirements\n- SQL", company="Two")
    assert score_profile(settings, db, profile) == 2
    for f in ("profile.yaml", "master_resume.yaml"):
        os.utime(profile.path(f), (1_700_000_000, 1_700_000_000))
    db.x("UPDATE jobs SET status='closed' WHERE id=?", (a["id"],))
    db.x("UPDATE profile_jobs SET computed_at='2020-01-01T00:00:00+00:00' WHERE job_id=?", (a["id"],))
    assert score_profile(settings, db, profile) == 0

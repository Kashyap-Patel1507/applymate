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

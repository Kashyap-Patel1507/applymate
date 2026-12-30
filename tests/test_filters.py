"""Every filter means the same on every list, and a wrong value in the address never breaks a page."""
import pytest

from applymate.classify import parse_location
from applymate.pipeline import due, record_health, set_aside_unconfirmed, score_profile, BoardStats, RunResult
from applymate.search import SearchParams, default_list, search, stored_list
from applymate.store import touch_source
from test_matching import job_row
from test_web import local  # noqa: F401


@pytest.fixture
def lists(settings, db, fields, profile):
    profile.data.update(anywhere_in_canada=True, seniority=[], job_types=[], fields=[], student_info={})
    add = lambda title, body="", loc="Toronto, ON", **kw: job_row(db, settings, fields, title, "SQL and Power BI required. " + body, loc, **kw)
    add("Data Analyst A", "Pay: $25.00 per hour")
    add("Data Analyst B", "The salary range is $90,000 to $110,000 annually.", "Montréal, Québec")
    add("Data Analyst C", "", "North York, ON", company="Nimbus Ltd")
    add("Data Analyst Co-op D", "Work term: May 2027 (4 months).", company="TD Bank")
    add("Data Analyst Co-op E", "Work term: September 2027 (8 months).", "New York, NY; Toronto, ON")
    two, _ = add("Data Analyst F", "", "Calgary, AB")
    db.x("UPDATE jobs SET locations_json='[\"Calgary, AB\", \"Windsor, ON\"]' WHERE id=?", (two["id"],))
    score_profile(settings, db, profile, force=True)

    def names(**kw):
        got = {}
        for name, f in (("public", lambda q: search(db, settings, None, q)), ("all", lambda q: stored_list(db, profile, q)),
                        ("matches", lambda q: search(db, settings, profile, q)), ("default", lambda q: default_list(db, profile, q))):
            got[name] = "".join(sorted(r["title"][-1] for r in f(SearchParams.from_dict(kw))))
        assert len(set(got.values())) == 1, got                    # the same answer everywhere
        return got["public"]
    return names


@pytest.mark.parametrize("kw,expected", [
    ({"min_pay": "30"}, "B"), ({"min_pay": "50000"}, "AB"), ({"min_pay": "100000"}, "B"),        # hourly and yearly are compared as yearly
    ({"term": "May 2027"}, "D"), ({"term_length": "8"}, "E"), ({"job_type": "co-op"}, "DE"),
    ({"location": "Montreal"}, "B"), ({"location": "Montréal"}, "B"), ({"location": "Quebec"}, "B"),
    ({"location": "Toronto Ontario"}, "ACDE"), ({"location": "North York"}, "C"), ({"location": "York"}, ""),
    ({"location": "GTA"}, "ACDE"), ({"location": "Windsor, ON"}, "F"), ({"location": "Windsor, NS"}, ""),
    ({"location": "Ontario"}, "ACDEF"), ({"location": "Canada"}, "ABCDEF"),
    ({"company": "TD"}, "D"), ({"keywords": "analyst in Calgary"}, "F"),
    ({"min_pay": "abc", "limit": "x", "term_length": "-1"}, "ABCDEF"), ({"min_pay": "nan", "min_score": "inf"}, "ABCDEF"),
    ({"posted_within_days": "99999999", "deadline_before": "soon", "seniority": "boss"}, "ABCDEF"),
])
def test_a_filter_gives_the_same_jobs_on_every_list(lists, kw, expected):
    assert lists(**kw) == expected


def test_pages_survive_nonsense_in_the_address(local):  # noqa: F811
    c, _ = local
    bad = "min_pay=abc&posted_within_days=x&min_score=nan&term_length=9e99&page=zz&sel=q&sort=boo&dir=up&location=%25&keywords=%27%22%3C"
    for url in ("/jobs", "/p/jordan/jobs", "/p/jordan/jobs?tab=flagged", "/p/jordan/jobs?tab=applied", "/p/jordan/search?run=1"):
        assert c.get(url + ("&" if "?" in url else "?") + bad).status_code == 200, url


@pytest.mark.parametrize("raw,city,prov", [
    ("(CAN) BC VICTORIA 03109 WM SUPERCENTER", "Victoria", "BC"), ("(CAN) QC VILLE DE QUEBEC 01201 WM SUPERCENTER", "Quebec City", "QC"),
    ("Mississauga Ontario Canada", "Mississauga", "ON"), ("COURTENAY STORE - 7177", "Courtenay", "BC"), ("St. John's, NL", "St. John's", "NL"),
    ("Remote (Canada)", None, None),
])
def test_places_written_in_other_ways(raw, city, prov):
    loc = parse_location(raw, "Canada")
    assert (loc.city, loc.province, loc.country) == (city, prov, "Canada")


def test_jobs_of_an_unreadable_site_leave_the_lists_until_it_is_back(settings, db, fields, profile):
    j, _ = job_row(db, settings, fields, "Data Analyst", "SQL")
    state = lambda: db.one("SELECT status FROM jobs WHERE id=?", (j["id"],))["status"]
    assert set_aside_unconfirmed(db, ["greenhouse:acme:acme"], 14) == 0 and state() == "open"
    db.x("UPDATE jobs SET last_seen='2020-01-01T00:00:00+00:00'")
    assert set_aside_unconfirmed(db, ["greenhouse:other:x"], 14) == 0
    assert set_aside_unconfirmed(db, ["greenhouse:acme:acme"], 14) == 1 and state() == "unverified"
    touch_source(db, "greenhouse:acme:acme", "Data AnalystWindsor, ON")
    assert state() == "open"


def test_a_board_is_not_read_again_too_soon(settings, db):
    boards = [({"name": n, "key": n.lower()}, {"ats": "lever", "token": n.lower()}) for n in ("Read", "Paused", "Broken", "New")]
    for _ in range(3):
        rows = [BoardStats("lever", "Read", "read", status="ok"), BoardStats("lever", "Paused", "paused", status="blocked"),
                BoardStats("lever", "Broken", "broken", status="error")]
        run = db.x("INSERT INTO runs (started_at) VALUES ('2026-12-01')").lastrowid
        record_health(settings, db, RunResult(run_id=run, boards=rows, started_at="", finished_at="", new_job_ids=[], updated_job_ids=[]), False)
    left = lambda: [c["name"] for c, _ in due(db, boards, 24)]
    assert left() == ["Paused", "New"]
    db.x("UPDATE board_health SET last_run_at=strftime('%Y-%m-%dT%H:%M:%S+00:00','now','-1 hour')")
    assert left() == ["Read", "Paused", "New"]                     # a broken one is tried once a day

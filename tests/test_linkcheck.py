from applymate.classify import classify
from applymate.http import Blocked, FetchError
from applymate.linkcheck import check_job, check_links, check_url
from applymate.store import upsert_job

from conftest import FakeResponse
from test_store import mk


class Http:
    def __init__(self, routes):
        self.routes = routes

    def get(self, url, **kw):
        v = self.routes[url]
        if isinstance(v, Exception):
            raise v
        r = FakeResponse(url, v)
        r.final_url = url
        return r


def test_check_url_outcomes():
    live = "<html><h1>Data Analyst</h1><p>Apply now</p></html>"
    gone = "<html><body><h2>Sorry, this job is no longer available.</h2></body></html>"
    script_only = "<script>var msg='job not found'</script><h1>Data Analyst</h1>"
    h = Http({"https://e/1": live, "https://e/2": gone, "https://e/3": FetchError("x", 404),
              "https://e/4": Blocked("captcha", 429), "https://e/5": FetchError("x", 503),
              "https://e/6": script_only})
    assert check_url(h, "https://e/1").result == "live"
    assert check_url(h, "https://e/2").result == "gone"
    assert check_url(h, "https://e/3").result == "gone"
    assert check_url(h, "https://e/4").result == "unknown"          # blocked: never close on a guess
    assert check_url(h, "https://e/5").result == "unknown"
    assert check_url(h, "https://e/6").result == "live"             # text inside scripts is ignored
    assert check_url(h, "https://boards.greenhouse.io/x?error=true").result == "gone"


def test_check_links_closes_dead_jobs_and_respects_interval(settings, db, fields):
    a, b = mk(ext="1"), mk(ext="2", title="Business Analyst")
    ja, _, _ = upsert_job(db, a, classify(a, fields), settings.jd_dir)
    jb, _, _ = upsert_job(db, b, classify(b, fields), settings.jd_dir)
    h = Http({"https://greenhouse/1": "<h1>Open role</h1>", "https://greenhouse/2": FetchError("x", 410)})
    c = check_links(db, h, limit=10, every_days=3)
    assert c == {"checked": 2, "live": 1, "gone": 1, "unknown": 0, "closed": 1}
    assert db.one("SELECT status FROM jobs WHERE id=?", (jb,))["status"] == "closed"
    assert check_links(db, h, limit=10, every_days=3)["checked"] == 0     # checked recently
    res, closed = check_job(db, h, ja)
    assert res.result == "live" and not closed

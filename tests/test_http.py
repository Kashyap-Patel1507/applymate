import requests

from applymate.http import Blocked, HttpClient, RobotsDisallowed, rate_key


class Resp:
    def __init__(self, status=200, text="", headers=None):
        self.status_code, self.text, self.headers = status, text, headers or {}


class Session:
    def __init__(self, responses):
        self.responses = responses
        self.headers = {}
        self.calls = []

    def get(self, url, **kw):
        return self.request("GET", url, **kw)

    def request(self, method, url, **kw):
        self.calls.append(url)
        for key, resp in self.responses.items():
            if key in url:
                return resp.pop(0) if isinstance(resp, list) else resp
        return Resp(404, "")


def client(responses, **kw):
    sleeps = []
    c = HttpClient("TestAgent/1.0", min_interval=0, session=Session(responses), sleep=sleeps.append, **kw)
    return c, sleeps


def test_robots_disallow():
    c, _ = client({"/robots.txt": Resp(200, "User-agent: *\nDisallow: /private\n"),
                   "/private": Resp(200, "secret")})
    try:
        c.get("https://ex.com/private/x")
        assert False, "should be disallowed"
    except RobotsDisallowed:
        pass
    assert "https://ex.com/private/x" not in c.session.calls


def test_robots_429_means_disallow_for_now():
    c, _ = client({"/robots.txt": Resp(429, "busy"), "/jobs": Resp(200, "{}")}, backoff_base=0)
    ok, why = c.robots_status("https://ex.com/jobs")
    assert not ok and "429" in why


def test_retry_after_honoured_then_success():
    c, sleeps = client({"/robots.txt": Resp(404), "/api": [Resp(429, "", {"Retry-After": "3"}), Resp(200, '{"a":1}')]})
    assert c.get_json("https://ex.com/api") == {"a": 1}
    assert any(abs(s - 3) < 0.01 for s in sleeps)


def test_captcha_is_blocked_not_bypassed():
    page = '<html><div class="captcha-box">verify</div></html>'
    c, _ = client({"/robots.txt": Resp(404), "/api": Resp(429, page)})
    try:
        c.get("https://ex.com/api")
        assert False
    except Blocked:
        pass


def test_shared_rate_limit_key():
    assert rate_key("rbc.wd3.myworkdayjobs.com") == rate_key("td.wd3.myworkdayjobs.com") == "myworkdayjobs.com"
    assert rate_key("boards-api.greenhouse.io") == "boards-api.greenhouse.io"


def test_connection_error_retries(monkeypatch):
    class Flaky(Session):
        n = 0

        def request(self, method, url, **kw):
            if "robots" in url:
                return Resp(404)
            Flaky.n += 1
            if Flaky.n < 3:
                raise requests.ConnectionError("boom")
            return Resp(200, "ok")
    c = HttpClient("T", min_interval=0, session=Flaky({}), sleep=lambda s: None, backoff_base=0)
    assert c.get("https://ex.com/x").text == "ok"


def test_a_shared_provider_is_left_alone_after_too_many_requests():
    page = "<html>please solve this g-recaptcha</html>"
    c, _ = client({"/robots.txt": Resp(404), "a.wd3": Resp(429, page), "b.wd3": Resp(200, "{}"), "a.wd5": Resp(200, "{}")}, backoff_base=0)
    for url in ("https://a.wd3.myworkdayjobs.com/jobs", "https://b.wd3.myworkdayjobs.com/jobs"):
        try:
            c.get(url)
            assert False, "should stop"
        except Blocked:
            pass
    assert not [u for u in c.session.calls if "b.wd3" in u] and 290 < c.cooling("b.wd3.myworkdayjobs.com") <= 300
    assert c.get("https://a.wd5.myworkdayjobs.com/jobs").status == 200                  # another data centre isn't stopped
    assert 290 < c.next_ready("myworkdayjobs.com") <= 300
    c._cooling["wd3.myworkdayjobs.com"] = (0.0, 300)         # the pause is over
    assert c.get("https://b.wd3.myworkdayjobs.com/jobs").status == 200
    assert c.cooling("other.example.com") == 0


def test_a_refusal_is_not_repeated_and_is_remembered_after_a_restart(tmp_path):
    db = tmp_path / "cache.db"
    pages = {"a.wd3.myworkdayjobs.com/robots": Resp(200, "User-agent: *\nDisallow: /private\n"), "b.wd3.myworkdayjobs.com/robots": Resp(429, "busy"),
             "a.wd3": Resp(429, "busy")}
    c, _ = client(pages, cache_path=db)
    for _ in range(2):
        try:
            c.get("https://a.wd3.myworkdayjobs.com/jobs")
            assert False, "should stop"
        except Blocked:
            pass
    assert len(c.session.calls) == 2                                            # the rules once, the page once
    again, _ = client(pages, cache_path=db)
    assert 290 < again.cooling("b.wd3.myworkdayjobs.com") <= 300
    assert again.robots_status("https://a.wd3.myworkdayjobs.com/private")[0] is False and again.robots_status("https://a.wd3.myworkdayjobs.com/jobs")[0]
    assert again.session.calls == []                                            # nothing had to be asked again
    again._cooling.clear()
    assert again.robots_status("https://b.wd3.myworkdayjobs.com/jobs")[0] is False
    assert len(again.session.calls) == 1 and again.cooling("a.wd3.myworkdayjobs.com") > 290


def test_a_provider_that_refused_gets_a_slower_pace_and_shorter_pauses_come_once():
    c, sleeps = client({"/robots.txt": Resp(404), "/jobs": Resp(200, "{}")})
    c.min_interval, key = 0.001, "wd3.myworkdayjobs.com"
    c._cool(key), c._cool(key)
    assert c._cooling[key][1] == 300                                            # one pause for refusals that come together
    c._cooling[key] = (0.0, 1200)
    for _ in range(3):
        c.get("https://a.wd3.myworkdayjobs.com/jobs")
    assert c._cooling[key][1] == 600 and max(sleeps) > 4
    sleeps.clear()
    c.get("https://a.wd10.myworkdayjobs.com/jobs")
    assert max(sleeps, default=0) < 3                                           # its neighbour keeps the usual pace

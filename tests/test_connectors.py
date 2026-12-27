"""Connected accounts: GitHub, portfolio, review and merge, address safety."""
import threading
from http.server import BaseHTTPRequestHandler
from socketserver import TCPServer

import pytest
import requests
from fastapi.testclient import TestClient

from applymate import connectors as c
from applymate.web import auth
from applymate.web.app import create_app
from conftest import FakeHttp
from test_web import csrf_of

README = """# Rent Finder
![badge](x.svg)
A Java search engine that helps students compare rentals across **ten** sites.

## Features
- Autocomplete built on a trie with a min-heap
- Dataset link: https://example.com/data

## Installation
- Clone this repository and run maven package
"""
GITHUB = {
    "/users/sam/repos": [
        {"name": "rent-finder", "language": "Java", "topics": ["search-engine"], "description": None, "pushed_at": "2026-07-01T00:00:00Z"},
        {"name": "forked", "fork": True}, {"name": "sam.github.io", "homepage": "https://sam.github.io"},
        {"name": "empty-one", "language": "Python", "pushed_at": "2025-01-01T00:00:00Z"}],
    "/users/sam": {"login": "sam", "blog": "", "location": "Windsor, Ontario"},
    "rent-finder/HEAD/README.md": README, "empty-one/HEAD/README.md": "# empty"}
PAGE = """<html><body><p>Based in Windsor, Ontario</p><a href="https://github.com/sam">GitHub</a>
<h2>Projects</h2><h3>Budget Buddy</h3><p>Built an expense tracker used by two student clubs.</p><ul><li>React</li></ul>
<h2>Contact</h2><h3>Email</h3><p>Write to me whenever you would like to talk.</p>
<script>const e=s=>s.replace(/[&]/g,'x');const P=[{id:'t',t:'Tutor AI',yr:'2024 \\u2013 2026',s:'Study assistant that answers from your own notes.',
 tags:['Flask','RAG'],res:['Built flashcards with spaced repetition','Next on the roadmap: voice'],n:go(1,2)}];steal(P)</script></body></html>"""


def test_github_projects_come_from_public_repos_and_readmes():
    f = c.fetch_github("https://github.com/sam/", FakeHttp(GITHUB))
    rent, empty = f["items"]["projects"]
    assert rent["name"] == "Rent Finder" and rent["tech"] == ["Java", "search engine"]
    assert rent["bullets"] == ["A Java search engine that helps students compare rentals across ten sites.",
                               "Autocomplete built on a trie with a min-heap"]
    assert not empty["suggest"]                                    # nothing to say about it: not ticked
    assert f["items"]["contact"] == {"github": "github.com/sam", "portfolio": "sam.github.io", "city": "Windsor", "province": "ON"}
    with pytest.raises(c.ConnectorError):
        c.fetch_github("not a user!", FakeHttp({}))


def test_portfolio_reads_html_and_script_data_without_running_it():
    f = c.fetch_portfolio("sam.dev", FakeHttp({"sam.dev": PAGE}))
    a, b = f["items"]["projects"]
    assert a["name"] == "Budget Buddy" and a["tech"] == ["React"]
    assert (b["name"], b["start"], b["end"], b["tech"]) == ("Tutor AI", "2024", "2026", ["Flask", "RAG"])
    assert b["bullets"] == ["Study assistant that answers from your own notes.", "Built flashcards with spaced repetition"]
    assert f["items"]["contact"]["city"] == "Windsor" and f["items"]["contact"]["github"] == "github.com/sam"


@pytest.mark.parametrize("bad", ["https://www.linkedin.com/in/sam", "http://sam.dev:8080", "http://u:p@sam.dev", "localhost", "http://sam.dev:x"])
def test_portfolio_address_rules(bad):
    with pytest.raises(c.ConnectorError):
        c.fetch_portfolio(bad, FakeHttp({}))


def test_private_addresses_are_refused_before_anything_is_sent(settings):
    hits = []

    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            hits.append(self.path)
            self.send_response(200)
            self.end_headers()

        def log_message(self, *a):
            pass
    srv = TCPServer(("127.0.0.1", 0), H)          # HTTPServer does a slow name lookup
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        for host in ("127.0.0.1", "localhost"):
            with pytest.raises(requests.ConnectionError):
                c.client(settings).session.get(f"http://{host}:{srv.server_address[1]}/secret", timeout=5)
    finally:
        srv.shutdown()
    assert hits == []


def test_merge_adds_to_matching_project_and_can_be_undone():
    master = {"projects": [{"name": "Rent Finder (Web)", "bullets": ["Built a search engine for student rentals"]}],
              "skills": {"Languages": ["Java"]}, "contact": {"city": "Toronto"}}
    items = c.fetch_github("sam", FakeHttp(GITHUB))["items"]
    rows = c.review(items, master)
    assert next(r for r in rows if r["title"] == "Rent Finder")["into"] == "Rent Finder (Web)"
    assert not any(r["title"] == "Java" or r["title"].startswith("Windsor") for r in rows)     # already known
    c.apply_items(items, {r["id"] for r in rows if r["kind"] == "projects"}, master, "github")
    p = master["projects"][0]
    assert len(master["projects"]) == 2 and p["link"] == "github.com/sam/rent-finder" and len(p["bullets"]) > 1
    c.remove_source(master, "github")
    assert [x["name"] for x in master["projects"]] == ["Rent Finder (Web)"]
    assert master["projects"][0]["bullets"] == ["Built a search engine for student rentals"]


def test_connections_page_flow(settings, db, profile):
    auth.add_user(settings, "jordan", "correct horse battery", ["jordan"])
    web = TestClient(create_app(settings, db, connector_http=lambda s: FakeHttp(GITHUB)))
    assert "/login" in str(web.get("/p/jordan/connections").url)
    tok = csrf_of(web.get("/login").text)
    web.post("/login", data={"username": "jordan", "password": "correct horse battery", "csrf": tok})
    tok = csrf_of(web.get("/p/jordan/connections").text)
    before = profile.path("master_resume.yaml").read_text()
    assert web.post("/p/jordan/connections/github", data={"address": "sam"}).status_code == 403          # no CSRF token
    page = web.post("/p/jordan/connections/github", data={"address": "sam", "csrf": tok}).text
    assert "LinkedIn" not in page and "Rent Finder" in page and profile.path("master_resume.yaml").read_text() == before           # review first
    web.post("/p/jordan/connections/apply", data={"source": "github", "item": ["projects:0"], "csrf": tok})
    assert any(p["name"] == "Rent Finder" for p in profile.master_resume()["projects"])
    bad = web.post("/p/jordan/connections/portfolio", data={"address": "localhost", "csrf": tok})
    assert bad.status_code == 400 and "web address" in bad.text
    web.post("/p/jordan/connections/disconnect", data={"source": "github", "remove": "1", "csrf": tok})
    assert not any(p["name"] == "Rent Finder" for p in profile.master_resume()["projects"])
    assert web.post("/p/someone/connections/github", data={"address": "sam", "csrf": tok}).status_code == 404

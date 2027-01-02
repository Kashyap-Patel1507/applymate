"""Dashboard: pages render, per-login profile isolation, CSRF, document download safety."""
import re

import pytest
from fastapi.testclient import TestClient

from applymate.profiles import create_profile
from applymate.web import auth
from applymate.web.app import create_app
from test_matching import job_row


def csrf_of(html: str) -> str:
    return re.search(r'<meta name="csrf" content="([^"]+)"', html).group(1)


@pytest.fixture
def local(settings, db, fields, profile):
    j, _ = job_row(db, settings, fields, "Data Analyst Co-op (May 2027)",
                   "## Requirements\n- SQL\n- Power BI\n4 month work term.", company="Acme Bank")
    from applymate.pipeline import score_profile
    score_profile(settings, db, profile)
    auth.add_user(settings, "jordan", "correct horse battery", ["jordan"])
    c = TestClient(create_app(settings, db))
    tok = csrf_of(c.get("/login").text)
    assert c.post("/login", data={"username": "jordan", "password": "correct horse battery", "csrf": tok},
                  follow_redirects=False).status_code == 303
    return c, j["id"]


def test_pages_render_locally(local):
    c, jid = local
    for url in ["/p/jordan/jobs", "/p/jordan/jobs?tab=flagged", f"/p/jordan/job/{jid}", "/p/jordan/search",
                "/p/jordan/search?run=1&keywords=analyst", "/p/jordan/search?run=1&keywords=analyst&no_profile=1",
                "/p/jordan/tracker", "/p/jordan/profile", "/p/jordan/company/acme-bank", "/jobs", f"/job/{jid}",
                f"/job/{jid}/pane"]:
        r = c.get(url)
        assert r.status_code == 200, url
    for url in ("/jobs", "/p/jordan/jobs", "/p/jordan/search"):                   # one field or a whole industry
        page = c.get(url + "?field=automotive").text
        assert 'value="automotive" selected' in page and 'value="banking-finance"' in page, url
        assert "Mechanical Engineering</option>" in page, url
    page = c.get("/p/jordan/profile").text
    assert 'name="fields" value="banking"' in page and 'value="data-analytics" checked' in page
    page = c.get("/p/jordan/jobs").text
    assert "Data Analyst Co-op" in page and 'id="drawer" hidden' in page           # feed; drawer closed
    page = c.get(f"/p/jordan/jobs?sel={jid}").text                                # deep link opens it
    assert "Not generated yet" in page and "disabled" in page and 'id="drawer" hidden' not in page


def test_generate_then_download(local):
    c, jid = local
    tok = csrf_of(c.get("/p/jordan/jobs").text)
    assert c.get(f"/p/jordan/doc/{jid}/resume").status_code == 404           # not generated yet
    r = c.post(f"/p/jordan/job/{jid}/generate", data={"csrf": tok}, headers={"X-Requested-With": "fetch"})
    assert r.status_code == 200 and r.json()["ok"], r.text
    pdf = c.get(f"/p/jordan/doc/{jid}/resume")
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
    assert "Jordan_Lee_Resume_Acme_Bank_1pg.pdf" in pdf.headers["content-disposition"]
    assert c.get(f"/p/jordan/doc/{jid}/cover?inline=1").headers["content-disposition"].startswith("inline")
    z = c.get(f"/p/jordan/doc/{jid}/zip")
    assert z.status_code == 200 and z.content[:2] == b"PK"
    assert "Not generated yet" not in c.get(f"/p/jordan/job/{jid}").text.split("Resume &amp; cover letter")[1][:600]
    assert c.get("/p/jordan/tracker").text.count("Data Analyst Co-op") >= 1   # status became "saved"


def test_post_requires_csrf_and_same_origin(local):
    c, jid = local
    tok = csrf_of(c.get("/p/jordan/jobs").text)
    assert c.post(f"/p/jordan/job/{jid}/status", data={"status": "applied"}).status_code == 403
    assert c.post(f"/p/jordan/job/{jid}/status", data={"status": "applied", "csrf": tok},
                  headers={"Origin": "https://evil.example"}).status_code == 403
    ok = c.post(f"/p/jordan/job/{jid}/status", data={"status": "applied", "csrf": tok},
                headers={"X-Requested-With": "fetch"})
    assert ok.json() == {"ok": True, "status": "applied"}


def test_document_paths_must_stay_in_profile(local, db, settings):
    c, jid = local
    db.x("INSERT INTO documents (profile_id, job_id, folder, resume_path, cover_path, notes_path)"
         " VALUES ('jordan', ?, '/etc', '/etc/hosts', '/etc/hosts', '/etc/hosts')", (jid,))
    assert c.get(f"/p/jordan/doc/{jid}/resume").status_code == 404
    assert c.get("/p/..%2Fsam/jobs").status_code == 404


def test_login_isolates_profiles(settings, db, profile, monkeypatch):
    create_profile(settings, "Sam Roe", "sam")
    settings.raw["dashboard"]["require_login"] = True
    monkeypatch.setenv("APPLYMATE_SECRET_KEY", "test-secret-key-123456")
    auth.add_user(settings, "jordan", "correct horse battery", ["jordan"])
    auth.add_user(settings, "sam", "another long password", ["sam"])
    assert "correct horse" not in settings.root.joinpath("users.yaml").read_text()   # hashed only
    c = TestClient(create_app(settings, db))
    assert c.get("/p/jordan/jobs", follow_redirects=False).status_code == 303       # login required
    tok = csrf_of(c.get("/login").text)
    bad = c.post("/login", data={"username": "jordan", "password": "wrong", "csrf": tok})
    assert bad.status_code == 401
    c.post("/login", data={"username": "jordan", "password": "correct horse battery", "csrf": tok})
    assert c.get("/p/jordan/jobs").status_code == 200
    assert c.get("/p/sam/jobs").status_code == 404           # another person's profile: invisible
    assert c.get("/p/sam/tracker").status_code == 404
    assert c.get("/p/sam/profile").status_code == 404
    assert c.get("/p/sam/doc/1/resume").status_code == 404
    assert "Sam Roe" not in c.get("/p/jordan/jobs").text      # not in the profile switcher either
    assert TestClient(create_app(settings, db)).get("/signup").status_code == 403   # hosted: admin creates accounts


def test_hosted_mode_needs_secret(settings, db, monkeypatch):
    settings.raw["dashboard"]["require_login"] = True
    monkeypatch.delenv("APPLYMATE_SECRET_KEY", raising=False)
    with pytest.raises(RuntimeError):
        create_app(settings, db)


def test_jd_markdown_is_escaped():
    from applymate.web.md import render
    out = render("## Hi\n- <script>alert(1)</script>\n[x](javascript:alert(1)) [ok](https://a.ca)")
    assert "<script>" not in out and "&lt;script&gt;" in out
    assert 'href="javascript' not in out
    assert 'href="https://a.ca"' in out


def test_inbox_tabs_like_hide_and_pane(local):
    c, jid = local
    for tab in ["matches", "all", "liked", "applied", "hidden", "flagged", "bogus"]:
        assert c.get(f"/p/jordan/jobs?tab={tab}").status_code == 200, tab
    pane = c.get(f"/p/jordan/job/{jid}/pane").text
    assert "Data Analyst Co-op" in pane and "Ask the copilot" in pane and "<html" not in pane
    tok = csrf_of(c.get("/p/jordan/jobs").text)
    fetch = {"X-Requested-With": "fetch"}
    assert c.post(f"/p/jordan/job/{jid}/mark", data={"liked": "1"}).status_code == 403      # CSRF
    assert c.post(f"/p/jordan/job/{jid}/mark", data={"liked": "1", "csrf": tok}, headers=fetch).json() == \
        {"ok": True, "liked": 1, "hidden": 0}
    assert "Data Analyst Co-op" in c.get("/p/jordan/jobs?tab=liked").text
    c.post(f"/p/jordan/job/{jid}/mark", data={"hidden": "1", "csrf": tok}, headers=fetch)
    assert 'data-row="%d"' % jid not in c.get("/p/jordan/jobs?tab=all").text       # hidden from lists
    assert 'data-row="%d"' % jid in c.get("/p/jordan/jobs?tab=hidden").text
    c.post(f"/p/jordan/job/{jid}/mark", data={"hidden": "0", "csrf": tok}, headers=fetch)
    c.post(f"/p/jordan/job/{jid}/status", data={"status": "applied", "csrf": tok}, headers=fetch)
    assert 'data-row="%d"' % jid in c.get("/p/jordan/jobs?tab=applied").text
    assert 'data-row="%d"' % jid not in c.get("/p/jordan/jobs?tab=all&hide_applied=1").text
    assert c.post("/p/jordan/job/999999/mark", data={"liked": "1", "csrf": tok}, headers=fetch).status_code == 400


def test_copilot_endpoint(local, monkeypatch):
    c, jid = local
    tok = csrf_of(c.get("/p/jordan/jobs").text)
    seen = {}

    def fake_ask(question, history, job, jd, master, match, model):
        seen.update(question=question, history=history, title=job["title"], match=match, model=model)
        return "You match SQL."
    monkeypatch.setattr("applymate.copilot.ask", fake_ask)
    r = c.post(f"/p/jordan/job/{jid}/ask", data={"csrf": tok, "question": "Am I a fit?",
                                                  "history": '[{"role":"user","content":"hi"}]'})
    assert r.json() == {"ok": True, "answer": "You match SQL."}
    assert seen["title"].startswith("Data Analyst") and "matched_skills" in seen["match"]
    assert c.post(f"/p/jordan/job/{jid}/ask", data={"question": "x"}).status_code == 403


def test_copilot_history_is_sanitised():
    from applymate.copilot import clean_history
    h = [{"role": "assistant", "content": "orphan"}, {"role": "user", "content": "a"},
         {"role": "user", "content": "dup"}, {"role": "system", "content": "evil"},
         {"role": "assistant", "content": "b"}, "junk", {"role": "user", "content": "pending"}]
    assert clean_history(h) == [{"role": "user", "content": "a"}, {"role": "assistant", "content": "b"}]
    assert clean_history("nope") == []


def test_copilot_without_credentials_gives_clear_error(monkeypatch):
    from applymate import copilot
    for k in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_PROFILE", "ANTHROPIC_CONFIG_DIR"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("HOME", "/nonexistent-applymate-test")
    with pytest.raises(copilot.CopilotError, match="credentials"):
        copilot.ask("Am I a fit?", [], {"id": 1, "title": "X"}, "jd", {}, {})


def test_public_board_needs_no_account(settings, db, fields, profile):
    j, _ = job_row(db, settings, fields, "Data Analyst Co-op (May 2027)",
                   "## Requirements\n- SQL\n- Power BI\n4 month work term.", company="Acme Bank")
    c = TestClient(create_app(settings, db))
    assert c.get("/", follow_redirects=False).headers["location"] == "/jobs"
    page = c.get("/jobs").text
    assert "Data Analyst Co-op" in page and "Sign up free" in page and "Ask the copilot" not in page
    assert "Data Analyst Co-op" in c.get("/jobs?keywords=analyst&location=canada").text
    assert "Data Analyst Co-op" not in c.get("/jobs?keywords=plumber").text
    assert "See how well you match" in c.get(f"/job/{j['id']}/pane").text
    r = c.get("/p/jordan/jobs", follow_redirects=False)                       # profiles need a login
    assert r.status_code == 303 and r.headers["location"].startswith("/login")
    assert c.get(f"/p/jordan/job/{j['id']}/pane", follow_redirects=False).status_code == 303


def test_signup_creates_account_profile_and_logs_in(settings, db, fields):
    j, _ = job_row(db, settings, fields, "Data Analyst Co-op (May 2027)",
                   "## Requirements\n- SQL\n- Power BI\n4 month work term.", company="Acme Bank")
    c = TestClient(create_app(settings, db))
    tok = csrf_of(c.get("/signup").text)
    form = {"csrf": tok, "username": "alex", "password": "long enough pw", "password2": "long enough pw",
            "name": "Alex Kim", "city": "Toronto", "skills": "SQL, Power BI", "target_titles": "Data Analyst",
            "job_types": "co-op", "anywhere": "1", "linkedin": "https://www.linkedin.com/in/alexkim/"}
    assert "Enter your LinkedIn" in c.post("/signup", data={**form, "linkedin": ""}).text
    assert c.post("/signup", data={**form, "password2": "different pw!"}).status_code == 400
    assert c.post("/signup", data={**form, "username": "No Spaces!"}).status_code == 400
    assert c.post("/signup", data={**form, "password": "short", "password2": "short"}).status_code == 400
    r = c.post("/signup", data=form, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/p/alex/jobs?welcome=1"
    page = c.get("/p/alex/jobs?welcome=1").text
    assert "Welcome, Alex" in page and "Data Analyst Co-op" in page
    assert "linkedin: linkedin.com/in/alexkim" in settings.profiles_dir.joinpath("alex", "master_resume.yaml").read_text()
    tok = csrf_of(c.get("/p/alex/profile").text)
    post = lambda **d: c.post("/p/alex/resume-settings", data={"csrf": tok, **d}).text
    assert "Enter your LinkedIn" in post(linkedin="nope", resume_prompt="x")
    assert "Lead with SQL" in post(linkedin="linkedin.com/in/alexk", resume_prompt="Lead with SQL")
    page = post(linkedin="linkedin.com/in/alexk", resume_prompt="x", style="centered", earliest_start="2027-05", extra_skills="Kafka, Terraform,Kafka")
    assert 'value="2027-05"' in page and "Kafka, Terraform</textarea>" in page and 'value="centered" selected' in page
    page = post(linkedin="linkedin.com/in/alexk", resume_prompt="x", style="odd", earliest_start="soon", extra_skills="Kafka")
    assert 'value="centered" selected' in page and "soon" not in page and "Terraform" not in page
    assert "correct" not in settings.root.joinpath("users.yaml").read_text()
    c2 = TestClient(create_app(settings, db))
    tok2 = csrf_of(c2.get("/signup").text)
    assert "taken" in c2.post("/signup", data={**form, "csrf": tok2}).text
    assert c2.get("/p/alex/jobs", follow_redirects=False).status_code == 303   # other browser: not logged in


def test_apply_with_my_resume_or_built_resume(local):
    c, jid = local
    tok = csrf_of(c.get("/p/jordan/jobs").text)
    fetch = {"X-Requested-With": "fetch"}
    pane = c.get(f"/p/jordan/job/{jid}/pane").text
    assert 'data-apply-mode="original"' in pane and 'data-apply-mode="tailored"' in pane
    # no resume uploaded yet -> clear error, nothing recorded
    r = c.post(f"/p/jordan/job/{jid}/apply", data={"csrf": tok, "mode": "original"}, headers=fetch).json()
    assert r == {"ok": False, "need_resume": True, "error": "Upload your resume on your Profile page first."}
    assert c.post("/p/jordan/resume", data={"csrf": tok}, files={"resume": ("r.txt", b"hello", "text/plain")},
                  headers=fetch).status_code == 400
    up = c.post("/p/jordan/resume", data={"csrf": tok}, files={"resume": ("r.pdf", b"%PDF-1.4 test", "application/pdf")},
                follow_redirects=False)
    assert up.status_code == 303
    assert c.get("/p/jordan/resume.pdf").content == b"%PDF-1.4 test"
    r = c.post(f"/p/jordan/job/{jid}/apply", data={"csrf": tok, "mode": "original"}, headers=fetch).json()
    assert r["ok"] and r["resume_url"] == "/p/jordan/resume.pdf" and r["apply_url"].startswith("http")
    prof = c.get("/p/jordan/profile").text
    assert "Applications by company" in prof and "Acme Bank" in prof and "Applied with my resume" in prof
    # built-for-this-job: generates documents, saves them under the company, switches the record
    r = c.post(f"/p/jordan/job/{jid}/apply", data={"csrf": tok, "mode": "tailored"}, headers=fetch).json()
    assert r["ok"] and r["cover_url"] == f"/p/jordan/doc/{jid}/cover", r
    assert c.get(r["resume_url"]).content.startswith(b"%PDF")
    prof = c.get("/p/jordan/profile").text
    assert "Applied with resume built for this job" in prof and "Tailored resume" in prof
    assert c.post(f"/p/jordan/job/{jid}/apply", data={"csrf": tok, "mode": "bogus"}, headers=fetch).status_code == 400


def test_filter_labels_are_sentence_case_but_values_unchanged(settings, db, fields, profile):
    c = TestClient(create_app(settings, db))
    page = c.get("/jobs").text
    assert '<option value="full-time" >Full-time</option>' in page
    assert '<option value="new-grad" >New grad</option>' in page and '<option value="on-site" >On-site</option>' in page
    assert 'value=\\"' not in page


def test_hosted_env_settings_and_health(tmp_path, monkeypatch):
    from applymate.config import load_settings
    (tmp_path / "config.yaml").write_text("dashboard: {port: 8000}\n")
    state = tmp_path / "state"
    monkeypatch.setenv("APPLYMATE_STATE_DIR", str(state))
    monkeypatch.setenv("APPLYMATE_HOSTED", "1")
    monkeypatch.setenv("APPLYMATE_ALLOW_SIGNUP", "1")
    monkeypatch.setenv("APPLYMATE_SECRET_KEY", "x" * 40)
    s = load_settings(tmp_path)
    assert s.data_dir == state / "data" and s.profiles_dir == state / "profiles"
    d = s["dashboard"]
    assert d["require_login"] and d["host"] == "0.0.0.0" and d["https_cookies"] and d["allow_signup"]
    from applymate.web import auth
    assert auth.users_path(s) == state / "users.yaml"
    from applymate.db import DB
    s.data_dir.mkdir(parents=True)
    c = TestClient(create_app(s, DB(s.db_path)))
    r = c.get("/healthz")
    assert r.status_code == 200 and r.json()["ok"] is True
    assert c.get("/signup").status_code == 200            # opened explicitly


def test_login_attempts_are_rate_limited(settings, db, monkeypatch):
    monkeypatch.setenv("APPLYMATE_SECRET_KEY", "k" * 40)
    settings.raw["dashboard"]["require_login"] = True
    c = TestClient(create_app(settings, db))
    c.get("/login")
    tok = c.cookies.get("applymate_session")
    codes = []
    for _ in range(12):
        page = c.get("/login").text
        import re
        csrf = re.search(r'name="csrf" value="([^"]+)"', page)
        codes.append(c.post("/login", data={"username": "nobody", "password": "bad",
                                            "csrf": csrf.group(1) if csrf else ""}).status_code)
    assert codes[0] == 401 and codes[-1] == 429


def test_backup_packs_database_and_rotates(settings, db, tmp_path):
    import tarfile
    from applymate.backup import make_backup
    dest = tmp_path / "bk"
    for i in range(3):
        p = make_backup(settings, dest, keep=2)
        (dest / f"applymate-0000000{i}-000000.tar.gz").write_bytes(b"") if i < 2 else None
    names = tarfile.open(p).getnames()
    assert "data/applymate.db" in names
    assert len(list(dest.glob("applymate-*.tar.gz"))) == 2


def test_posted_age_24h_filter_and_trust_label(local, db, settings, fields):
    from datetime import datetime, timedelta, timezone
    c, jid = local
    now = datetime.now(timezone.utc)
    iso = lambda **kw: (now - timedelta(**kw)).replace(microsecond=0).isoformat()
    def add(title, **cols):
        j, _ = job_row(db, settings, fields, title, "SQL", company=title + " Co")
        db.x(f"UPDATE jobs SET {','.join(k + '=?' for k in cols)} WHERE id=?", [*cols.values(), j["id"]])
    add("Fresh Analyst", posted_ts=iso(hours=5), posted_at=iso(hours=5)[:10])
    add("Stale Analyst", posted_ts=iso(hours=30), posted_at=iso(hours=30)[:10])
    # future "posted" date: fall back to when it was found
    add("Future Analyst", posted_at=(now + timedelta(days=30)).date().isoformat(), first_seen=iso(days=10))
    page = c.get("/jobs").text
    assert "Posted 5 hours ago" in page and "Posting date unknown · found 1 week ago" in page
    assert page.index("Fresh Analyst") < page.index("Stale Analyst") < page.index("Future Analyst")
    day = c.get("/jobs?posted_within_days=1").text
    assert "Fresh Analyst" in day and "Stale Analyst" not in day and "Future Analyst" not in day
    assert "applied on ApplyMate" not in page                        # our own count says nothing about the posting
    db.x("INSERT INTO job_sources (job_id, source, board_key, external_id, last_seen) VALUES (?,'lever','lever:acme','1',?)", (jid, iso()))
    assert "✓ on the employer" in c.get(f"/job/{jid}/pane").text and "✓ On employer site" in c.get("/jobs").text
    db.x("UPDATE job_sources SET last_seen=? WHERE job_id=?", (iso(days=20), jid))
    assert "last confirmed" in c.get(f"/job/{jid}/pane").text


def test_every_tab_lists_and_explains(local, db, settings, fields, profile):
    from applymate.pipeline import score_profile
    c, jid = local
    job_row(db, settings, fields, "Senior Director, Sales", "Sales. 15 years of experience.", company="Far Co")
    job_row(db, settings, fields, "Data Analyst", "SQL, Power BI. Must hold a security clearance.", company="Guard Co")
    score_profile(settings, db, profile)
    page = c.get("/p/jordan/jobs?tab=all").text
    assert "Senior Director, Sales" in page and "Not in your matches" in page and 'class="count"' not in page and "tabhelp" not in page
    flagged = c.get("/p/jordan/jobs?tab=flagged").text
    assert "Guard Co" in flagged and "security clearance" in flagged.lower() and "Check it before you apply" in flagged
    find = c.get("/p/jordan/search?run=1&keywords=sales").text
    assert "0 results" in find and "1 more match" in find
    assert "Senior Director, Sales" in c.get("/p/jordan/search?run=1&keywords=sales&everything=1").text


def test_education_is_saved(local):
    c, _ = local
    page = c.get("/p/jordan/profile").text
    form = {"csrf": csrf_of(page), "school1": "Fanshawe College", "credential1": "Electrician apprenticeship", "start1": "09/2020", "end1": "01/2020"}
    assert "with the end after the start" in c.post("/p/jordan/education", data=form).text
    after = c.post("/p/jordan/education", data={**form, "end1": "04/2022"}).text
    assert "Saved." in after and 'value="Fanshawe College"' in after and 'value="04/2022"' in after and 'value="University of Windsor"' in after
    assert c.post("/p/jordan/education", data={**form, "csrf": "x"}).status_code == 403


def test_job_board_lists_every_open_job(local, db):
    c, jid = local
    cols = [r["name"] for r in db.q("PRAGMA table_info(jobs)") if r["name"] not in ("id", "fingerprint", "title", "jd_path")]
    with db.tx() as conn:
        conn.executemany(f"INSERT INTO jobs (fingerprint, title, {','.join(cols)})"
                         f" SELECT ?, ?, {','.join(cols)} FROM jobs WHERE id=?",
                         [(f"fp{i}", f"Bulk {i}", jid) for i in range(5100)])
        conn.execute("UPDATE jobs SET posted_at=NULL, first_seen='2999-01-01T00:00:00+00:00' WHERE title='Bulk 5099'")
    page = c.get("/jobs").text
    with db.tx() as conn:
        conn.execute("INSERT INTO profile_jobs (profile_id, job_id, score, kept, flagged, computed_at)"
                     " SELECT 'jordan', id, 50, 1, 0, '2999-01-01' FROM jobs WHERE title LIKE 'Bulk %'")
    assert "5101 jobs matched" in c.get("/p/jordan/jobs").text
    assert "5101 jobs" in page and "Bulk 5099" in page       # the last one added is listed first


def test_new_jobs_bar(local, db):
    c, jid = local
    assert f'data-fresh="{jid}"' in c.get("/jobs").text and 'data-fresh=' in c.get("/p/jordan/jobs").text
    assert c.get(f"/fresh?after={jid}").json() == {"new": 0}
    assert c.get(f"/fresh?after={jid - 1}").json() == {"new": 1}


def test_reposted_label_and_hide_filter(local, db, settings, fields):
    from datetime import datetime, timedelta, timezone
    c, jid = local
    ago = lambda n: (datetime.now(timezone.utc) - timedelta(days=n)).replace(microsecond=0).isoformat()
    def add(title, listings, posted=2):               # listings: (first seen days ago, still active)
        j, _ = job_row(db, settings, fields, title, "SQL", company=title + " Co")
        db.x("UPDATE jobs SET first_seen=?, posted_at=?, posted_ts=NULL WHERE id=?",
             (ago(max(d for d, _a in listings)), (datetime.now().date() - timedelta(days=posted)).isoformat(), j["id"]))
        db.x("DELETE FROM job_sources WHERE job_id=?", (j["id"],))
        for n, (d, active) in enumerate(listings):
            db.x("INSERT INTO job_sources (job_id, source, board_key, external_id, url, is_employer_ats, first_seen,"
                 " last_seen, active) VALUES (?,'x','x',?,'https://x',1,?,?,?)", (j["id"], f"{title}{n}", ago(d), ago(0), active))
        return j["id"]
    moved = add("Moved Date", [(20, 1)])
    add("Replaced Listing", [(20, 0), (2, 1)])
    add("Second Opening", [(20, 1), (2, 1)])
    add("Plain New", [(2, 1)])
    page = c.get("/jobs").text
    assert page.count("Reposted 2 days ago · first seen") == 2
    assert "Reposted 2 days ago (first seen" in c.get(f"/job/{moved}/pane").text
    assert "Reposted 2 days ago (first seen" in c.get(f"/p/jordan/job/{moved}/pane").text
    for url in ("/jobs?hide_reposts=1", "/p/jordan/jobs?tab=all&hide_reposts=1"):
        page = c.get(url).text
        assert "Second Opening" in page and "Plain New" in page
        assert "Moved Date" not in page and "Replaced Listing" not in page


def test_original_date_in_the_posting_wins_over_a_restamped_feed(local, db, settings, fields):
    from datetime import date, timedelta
    c, _ = local
    day = lambda n: (date.today() - timedelta(days=n)).isoformat()

    def add(title, body, posted):
        j, _ = job_row(db, settings, fields, title, "SQL\n\n" + body, company=title + " Co", posted_at=posted)
        return j["id"]
    add("Restamped Dev", f"**Posted Date:**\n\n{day(10)}", day(0))
    add("Honest Dev", f"Posted Date: {day(0)}", day(0))
    add("Undated Dev", "No date here", None)
    page = c.get("/jobs").text
    assert "Posted 1 week ago · reposted today" in page.replace("Today", "today") and "Posting date unknown · found" in page
    for url in ("/jobs?posted_within_days=1", "/p/jordan/jobs?tab=all&posted_within_days=1"):
        page = c.get(url).text
        assert "Honest Dev" in page and "Restamped Dev" in page and "Undated Dev" not in page          # reposted today counts as new
        assert "Restamped Dev" not in c.get(url + "&hide_reposts=1").text
    page = c.get("/jobs?hide_reposts=1").text
    assert "Restamped Dev" not in page and "Undated Dev" in page


def test_reading_the_original_date():
    from applymate.util import original_date
    assert original_date("**Posted Date:**\n\n2026-12-16", "2026-12-26") == "2026-12-16"
    assert original_date("**Date Posted: **11/20/2026", "2026-11-30") == "2026-11-20"
    assert original_date("posted on: 05/12/2026", "2026-12-06") == "2026-12-05"
    assert original_date("Posted: December 7, 2026", "2026-12-07") == "2026-12-07"
    assert original_date("**Posting Start Date:** 5/1/26") == "2026-05-01"
    assert original_date("**Posting Period: **16-DEC-2026 to 08-Jan-2027", "2026-12-20") == "2026-12-16"
    assert original_date("**Posted: **October 19th, 2026", "2026-10-27") == "2026-10-19"
    assert original_date("will be posted from December 14, 2026 - January 3") == "2026-12-14"
    assert original_date("Date de début de la publication: 2026-07-07") == "2026-07-07"
    assert original_date("Fecha de inicio de publicación: 11/09/26") == "2026-09-11"
    assert original_date("**Posting End Date** 2026-12-06") is None
    assert original_date("Posted Date: 2027-05-01") is None and original_date("We posted 2026-12-01 results") is None


def test_browsers_get_the_newest_script(local):
    c, _ = local
    src = re.search(r'/static/app\.js\?v=[0-9a-f]{10}', c.get("/p/jordan/jobs").text).group(0)
    assert "data-auto" in c.get(src).text


def test_profile_forms_have_no_files_and_lose_nothing(local, settings):
    import html
    from applymate.connectors import read_master
    from applymate.profiles import load_profile
    c, _ = local
    load = lambda: (load_profile(settings, "jordan").data, read_master(load_profile(settings, "jordan")))
    data, master = load()

    def form(page, action):
        """What a browser would send if the person only pressed Save."""
        body = re.search(rf'<form method="post" action="/p/jordan/{action}".*?</form>', page, re.S).group(0)
        out = {}
        for tag in re.findall(r"<input[^>]*>", body):
            at = dict(re.findall(r'([\w-]+)="([^"]*)"', tag))
            if at.get("type") != "checkbox" or " checked" in tag:
                out.setdefault(at["name"], []).append(html.unescape(at.get("value", "")))
        for name, text in re.findall(r'<textarea name="(\w+)"[^>]*>(.*?)</textarea>', body, re.S):
            out[name] = [html.unescape(text)]
        for name, opts in re.findall(r'<select name="(\w+)">(.*?)</select>', body, re.S):
            out[name] = re.findall(r'value="(\w+)" selected', opts) or re.findall(r'value="(\w+)"', opts)[:1]
        return out
    page = c.get("/p/jordan/profile").text
    assert ".yaml" not in page and ".md" not in page and "yaml" not in c.get("/p/jordan/connections").text
    look, det = form(page, "profile"), form(page, "details")
    assert "Saved" in c.post("/p/jordan/profile", data=look).text and "Saved." in c.post("/p/jordan/details", data=det).text
    after, m = load()
    assert {k: v for k, v in after.items() if v} == {k: v for k, v in data.items() if v}                  # pressing Save changes nothing
    assert {k: v for k, v in m.items() if v} == {k: ({**v, "portfolio": ""} if k == "contact" else v) for k, v in master.items() if v}
    c.post("/p/jordan/profile", data={**look, "target_titles": "Electrician", "pay": "$32", "pay_period": "hour", "flags": ["french"]})
    c.post("/p/jordan/details", data={**det, "projects_0_name": "", "projects_1_name": "Shed wiring", "projects_1_bullets": "- Wired it", "skills0": "SQL (Postgres, MySQL), R"})
    after, m = load()
    assert after["target_titles"] == ["Electrician"] and after["min_pay"] == {"amount": 32.0, "period": "hour", "currency": "CAD"} and after["student_info"] == data["student_info"]
    assert after["work_eligibility_flags"] == ["french"] and m["projects"] == [{"name": "Shed wiring", "bullets": ["Wired it"]}]
    assert m["skills"]["Technical"] == ["SQL (Postgres, MySQL)", "R"] and m["experience"] == master["experience"]
    assert "numbers only" in c.post("/p/jordan/profile", data={**look, "pay": "lots"}).text
    assert c.post("/p/jordan/details", data={**det, "csrf": "x"}).status_code == 403


def test_a_confirmed_skill_goes_to_the_job_it_was_used_in(local, settings):
    from applymate.connectors import read_master
    from applymate.profiles import load_profile
    from applymate.config import load_fields
    from applymate.db import DB
    from test_matching import job_row
    c, _ = local
    jid = job_row(DB(settings.db_path), settings, load_fields(settings), "Data Analyst Co-op", "## Requirements\n- SQL, Kafka and Snowflake\n",
                  loc="Windsor, ON", company="Acme Bank")[0]["id"]
    page = c.get(f"/p/jordan/job/{jid}").text
    lack = re.findall(r'name="have" value="([^"]+)"', page)
    tok = re.search(r'name="csrf" value="([^"]+)"', page).group(1)
    assert lack
    url = f"/p/jordan/job/{jid}/skills"
    c.post(url, data={"csrf": tok, "have": [lack[0], "Invented"], "where_0": "e0"})
    p = load_profile(settings, "jordan")
    m = read_master(p)
    assert lack[0] in m["experience"][0]["tech"] and m["skills"]["Additional skills"] == [lack[0]] and lack[0] in p.data["skills"]
    assert f'value="{lack[0]}"' not in c.get(f"/p/jordan/job/{jid}").text and "Invented" not in str(m)
    assert c.post(url, data={"csrf": "x"}).status_code == 403


def test_jobs_open_with_the_country_the_person_is_in(local, settings, db, fields):
    from applymate.pipeline import score_profile
    from applymate.profiles import load_profile
    from applymate.world import country_of_zone
    assert [country_of_zone(z) for z in ("America/Toronto", "Asia/Calcutta", "Europe/London", "UTC", "", None)] == ["Canada", "India", "United Kingdom", None, None, None]
    c, _ = local
    job_row(db, settings, fields, "Data Analyst", "## Requirements\n- SQL", loc="Mumbai, India", company="Mumbai Co")
    score_profile(settings, db, load_profile(settings, "jordan"))
    seen = lambda url: tuple(x in c.get(url).text for x in ("Acme Bank", "Mumbai Co"))
    every = "/p/jordan/jobs?tab=all"
    assert seen(every) == (True, True) and "data-locate" in c.get(every).text        # not known yet: everything
    c.cookies.set("tz", "Asia%2FKolkata")
    page = c.get(every).text
    assert seen(every) == (False, True) and 'name="country"' not in page
    assert seen("/jobs") == (False, True) and "Showing jobs in India" in c.get("/jobs").text
    assert seen(every + "&country=Canada") == (False, True)                          # an old link: the country comes from the profile
    assert seen(every + "&location=Windsor") == seen("/jobs?location=Canada") == (True, False)                    # a typed place wins
    assert seen("/p/jordan/jobs") == (True, False)                                   # India isn't where this person can work
    tok = csrf_of(c.get("/p/jordan/profile").text)
    form = {"csrf": tok, "target_titles": "Data Analyst", "skills": "SQL", "countries": "Canada", "browse_country": "Canada"}
    c.post("/p/jordan/profile", data=form)
    assert seen(every) == (True, False)
    c.post("/p/jordan/profile", data={**form, "browse_country": "any"})
    assert seen(every) == (True, True)
    c.post("/p/jordan/profile", data={**form, "browse_country": "auto"})
    assert seen(every) == (False, True)


def test_an_empty_day_says_what_a_longer_time_shows(local, db):
    from datetime import timedelta
    from applymate.util import today
    c, jid = local
    db.x("UPDATE jobs SET posted_at=?, posted_ts=NULL, first_posted=NULL WHERE id=?", ((today() - timedelta(days=5)).isoformat(), jid))
    page = c.get("/p/jordan/jobs?posted_within_days=1").text
    assert "Nothing new in the past 24 hours." in page and "You have 1 match from the past week." in page and "posted_within_days=7" in page
    assert "Acme Bank" in c.get("/p/jordan/jobs?posted_within_days=7").text
    db.x("UPDATE jobs SET posted_at='2020-01-01' WHERE id=?", (jid,))
    assert "from any date" in c.get("/p/jordan/jobs?posted_within_days=30").text
    assert "No openings match" in c.get("/p/jordan/jobs?posted_within_days=1&keywords=plumber").text


def test_every_filter_is_on_the_page_and_shows_what_is_chosen(local):
    c, _ = local
    plain = c.get("/p/jordan/jobs?tab=all").text
    assert "Clear all" not in plain and "All filters" not in plain and "<details class=\"fb" not in plain
    for url in ("/p/jordan/jobs?tab=all&", "/jobs?"):
        page = c.get(url + "work_mode=remote&seniority=student&hide_reposts=1&min_pay=25&currency=USD&min_score=90&country=India").text
        assert "Clear all" in page and 'value="remote" selected' in page and 'value="student" selected' in page
        assert 'name="hide_reposts" value="1" checked' in page
        for name in ("keywords", "location", "posted_within_days", "job_type", "seniority", "work_mode", "field", "hide_reposts"):
            assert page.count(f'name="{name}"') == 1, name
        for name in ("country", "min_pay", "currency", "min_score"):                           # set in the profile, or not at all
            assert f'name="{name}"' not in page, name


def test_sign_up_starts_with_the_country_the_person_is_in(local):
    c, _ = local
    c.cookies.clear()
    assert "data-locate" in c.get("/signup").text
    c.cookies.set("tz", "Asia%2FKolkata")
    assert 'name="countries" value="India"' in c.get("/signup").text


def test_intern_list_jobs_are_shown_with_a_label_and_never_auto_applied(local, db, settings, profile):
    c, jid = local
    from applymate.autoapply.service import CantApply, Service
    from applymate.pipeline import score_profile
    from applymate.util import now_iso

    def board_only(source, seen):
        db.x("UPDATE jobs SET status='unverified', source=?, last_seen=? WHERE id=?", (source, seen, jid))
        return c.get("/jobs").text, c.get("/p/jordan/jobs?tab=all").text
    title = db.one("SELECT title FROM jobs WHERE id=?", (jid,))["title"]
    for page in board_only("internlist", now_iso()):
        assert title in page and "Not confirmed on employer site" in page and "No longer listed" not in page
    db.x("DELETE FROM profile_jobs")
    assert score_profile(settings, db, profile) == 1                      # it gets a score like any other job
    pane = c.get(f"/p/jordan/job/{jid}/pane").text
    assert "data-auto>" not in pane and "Auto apply is off for it" in pane and "data-apply-mode" in pane
    with pytest.raises(CantApply, match="own site"):
        Service(settings, db).add(profile, jid)
    for source, seen in (("internlist", "2026-01-01T00:00:00+00:00"), ("workday", now_iso())):     # gone from the list; gone from the employer
        assert all(title not in page for page in board_only(source, seen))


def test_a_search_says_when_similar_titles_are_looked_up(local, db, monkeypatch):
    c, _ = local
    from applymate import ai_match as A
    assert "data-similar" not in c.get("/p/jordan/jobs?keywords=reporting").text           # no Claude here
    monkeypatch.setattr(A, "look_up", lambda *a: True)
    assert 'data-similar="/p/jordan/similar?q=reporting"' in c.get("/p/jordan/jobs?keywords=reporting").text
    assert c.get("/p/jordan/similar?q=reporting").json() == {"ready": False}
    monkeypatch.undo()
    db.x("INSERT INTO ai_similar VALUES ('reporting', '[\"data analyst\"]', 'x')")
    page = c.get("/p/jordan/jobs?tab=all&keywords=reporting").text
    assert "Includes 1 job with other titles" in page and "Data Analyst Co-op" in page


def test_a_typed_search_in_recommended_shows_everything_and_matches_first(local, db, settings, fields, profile):
    from applymate.pipeline import score_profile
    c, _ = local
    job_row(db, settings, fields, "Senior Director, Data Analytics", "15 years of experience.", company="Far Co")
    score_profile(settings, db, profile)
    assert "Far Co" not in c.get("/p/jordan/jobs").text
    page = c.get("/p/jordan/jobs?keywords=data+analytics").text
    assert "Acme Bank" in page and page.index("Acme Bank") < page.index("Far Co") and "1 matched to you" in page

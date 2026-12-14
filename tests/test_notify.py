import json
from datetime import date, timedelta

import pytest

from applymate import notify
from applymate.pipeline import score_profile
from applymate.profiles import create_profile
from test_matching import job_row


@pytest.fixture
def outbox(monkeypatch):
    sent = []
    state = {"ok": True}

    def fake(settings, p, subject, body, dry_run=False):
        if state["ok"]:
            sent.append((p.id, subject, body))
        return state["ok"]
    monkeypatch.setattr(notify, "deliver", fake)
    return sent, state


def analyst(db, settings, fields, title="Data Analyst", company="Acme", **kw):
    j, _ = job_row(db, settings, fields, title, "## Requirements\n- SQL\n- Power BI\n- Excel", company=company, **kw)
    return j["id"]


def test_baseline_then_only_new_matches(settings, db, fields, profile, outbox):
    sent, _ = outbox
    analyst(db, settings, fields)
    score_profile(settings, db, profile)
    assert notify.send_new_matches(settings, db, profile) == 1
    assert "1 current matches" in sent[0][1]
    assert notify.send_new_matches(settings, db, profile) == 0          # nothing new: silence
    jid = analyst(db, settings, fields, "BI Analyst", company="Beta Corp")
    score_profile(settings, db, profile)
    notify.send_new_matches(settings, db, profile)
    body = sent[-1][2]
    assert "BI Analyst" in body and "Data Analyst" not in body          # only the new one
    # Score - Company - Title - City - Type - Pay - Deadline - Apply link
    parts = body.split(" - ")
    assert parts[1] == "Beta Corp" and parts[2] == "BI Analyst" and parts[3] == "Windsor, ON"
    assert body.endswith("https://x")


def test_instant_alert_for_watchlist(settings, db, fields, profile, outbox):
    sent, _ = outbox
    profile.data["watchlist_companies"] = ["Watch Co"]
    score_profile(settings, db, profile)
    notify.send_new_matches(settings, db, profile)                      # baseline (empty)
    analyst(db, settings, fields, "Junior Data Analyst", company="Watch Co")
    job_row(db, settings, fields, "Reporting Analyst", "## Requirements\n- SQL\n- SAS\n- SPSS\n- Stata\n- Looker",
            loc="LaSalle, ON", company="Other Co")                       # weaker match, < 80
    score_profile(settings, db, profile)
    notify.send_new_matches(settings, db, profile)
    subjects = [s for _, s, _ in sent[1:]]
    assert subjects[0].startswith("🔥") and "Watch Co" in sent[1][2] and "Other Co" not in sent[1][2]
    assert "new match" in subjects[1] and "Other Co" in sent[2][2]


def test_undelivered_is_retried(settings, db, fields, profile, outbox):
    sent, state = outbox
    score_profile(settings, db, profile)
    notify.send_new_matches(settings, db, profile)
    analyst(db, settings, fields)
    score_profile(settings, db, profile)
    state["ok"] = False
    notify.send_new_matches(settings, db, profile)
    state["ok"] = True
    notify.send_new_matches(settings, db, profile)
    assert "Data Analyst" in sent[-1][2]


def test_profiles_only_get_their_own_alerts(settings, db, fields, profile, outbox):
    sent, _ = outbox
    nurse = create_profile(settings, "Pat Nurse", "pat", data={
        "fields": ["healthcare-nursing"], "target_titles": ["Registered Nurse"], "preferred_locations": ["Windsor"],
        "job_types": ["full-time", "part-time"], "seniority": ["entry", "junior", "intermediate"]})
    for p in (profile, nurse):
        score_profile(settings, db, p)
    notify.notify_after_run(settings, db)
    analyst(db, settings, fields)
    job_row(db, settings, fields, "Registered Nurse", "Patient care. Medical-surgical unit.", company="Hospital")
    for p in (profile, nurse):
        score_profile(settings, db, p)
    sent.clear()
    notify.notify_after_run(settings, db)
    by = {}
    for pid, _, body in sent:
        by.setdefault(pid, "")
        by[pid] += body
    assert "Data Analyst" in by["jordan"] and "Registered Nurse" not in by["jordan"]
    assert "Registered Nurse" in by["pat"] and "Data Analyst" not in by["pat"]


def test_per_profile_secrets_from_env(monkeypatch, profile):
    monkeypatch.setenv("APPLYMATE_DISCORD_WEBHOOK_URL", "https://default")
    monkeypatch.setenv("APPLYMATE_JORDAN_DISCORD_WEBHOOK_URL", "https://jordan-only")
    assert notify._env("jordan", "DISCORD_WEBHOOK_URL") == "https://jordan-only"
    assert notify._env("sam", "DISCORD_WEBHOOK_URL") == "https://default"


def test_deadline_reminders_3_and_1_days(settings, db, fields, profile, outbox):
    sent, _ = outbox
    d3 = (date.today() + timedelta(days=3)).isoformat()
    jid = analyst(db, settings, fields, deadline=d3)
    score_profile(settings, db, profile)
    from applymate.tracker import set_status
    set_status(db, "jordan", jid, "saved")
    assert notify.send_reminders(settings, db, profile) == 1 and "within 3 days" in sent[-1][1]
    assert notify.send_reminders(settings, db, profile) == 0            # not twice
    db.x("UPDATE jobs SET deadline=? WHERE id=?", ((date.today() + timedelta(days=1)).isoformat(), jid))
    assert notify.send_reminders(settings, db, profile) == 1 and "within 1 day" in sent[-1][1]


def test_board_opened_and_saved_search(settings, db, fields, profile, outbox):
    sent, _ = outbox
    db.x("INSERT INTO saved_searches (profile_id, name, params_json, notify, created_at) VALUES"
         " ('jordan','BI roles', ?, 1, 'x')", (json.dumps({"keywords": "BI"}),))
    analyst(db, settings, fields, "Payroll Clerk", company="Other")      # creates the board, no match
    score_profile(settings, db, profile)
    notify.send_new_matches(settings, db, profile)                      # baseline: board count 0
    notify.send_new_matches(settings, db, profile)                      # saved-search baseline
    analyst(db, settings, fields, "BI Analyst")
    score_profile(settings, db, profile)
    notify.send_new_matches(settings, db, profile)
    subjects = [s for _, s, _ in sent]
    assert any("saved search 'BI roles'" in s for s in subjects)
    assert any("board just opened" in s for s in subjects)


def test_weekly_digest_once_a_week(settings, db, fields, profile, outbox):
    sent, _ = outbox
    analyst(db, settings, fields)
    score_profile(settings, db, profile)
    assert notify.send_digest(settings, db, profile) == 1 and "weekly digest" in sent[-1][1]
    assert notify.send_digest(settings, db, profile) == 0
    assert notify.send_digest(settings, db, profile, force=True) == 1

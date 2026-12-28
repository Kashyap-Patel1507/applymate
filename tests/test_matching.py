import json

import pytest

from applymate.classify import classify
from applymate.keywords import coverage, extract_keywords
from applymate.matching import ProfileMatcher
from applymate.models import RawJob
from applymate.profiles import ProfileError, create_profile, load_profile, profile_dir
from applymate.store import upsert_job


def job_row(db, settings, fields, title, body, loc="Windsor, ON", **kw):
    r = RawJob(source="greenhouse", company=kw.pop("company", "Acme"), board_key="greenhouse:acme:acme",
               external_id=title + loc, title=title, url="https://x", locations=[loc], description_text=body, **kw)
    c = classify(r, fields)
    jid, _, _ = upsert_job(db, r, c, settings.jd_dir, extract_keywords(title, c.description_md, fields=fields))
    return db.one("SELECT * FROM jobs WHERE id=?", (jid,)), c.description_md


def test_good_match_scores_high_and_shows_skills(settings, db, fields, profile):
    j, md = job_row(db, settings, fields, "Data Analyst",
                    "## Requirements\n- SQL and Power BI required\n- Python an asset\n## Responsibilities\n- Build dashboards")
    r = ProfileMatcher(profile, settings).evaluate(j, md)
    assert r.kept and not r.flagged and r.score >= 70
    assert {"SQL", "Power BI"} <= set(r.matched)


def test_bad_match_dropped(settings, db, fields, profile):
    j, md = job_row(db, settings, fields, "Senior Director of Nursing", "RN required. 10+ years of experience.")
    r = ProfileMatcher(profile, settings).evaluate(j, md)
    assert not r.kept


def test_flagged_not_deleted_shows_sentence(settings, db, fields, profile):
    j, md = job_row(db, settings, fields, "Data Analyst",
                    "SQL required. Candidates must obtain Secret level security clearance.")
    r = ProfileMatcher(profile, settings).evaluate(j, md)
    assert r.kept and r.flagged
    assert any("security clearance" in f["sentence"].lower() for f in r.flag_reasons)


def test_missing_licence_flagged(settings, db, fields, profile):
    j, md = job_row(db, settings, fields, "Data Analyst", "SQL. A CPA designation is required.")
    r = ProfileMatcher(profile, settings).evaluate(j, md)
    assert r.flagged and any("CPA" in f["reason"] for f in r.flag_reasons)


def test_exclude_keywords_location_and_terms(settings, db, fields, profile):
    m = ProfileMatcher(profile, settings)
    j, md = job_row(db, settings, fields, "Data Analyst", "SQL. This is a commission only role.")
    assert m.evaluate(j, md).drop_reason.startswith("excluded keyword")
    j, md = job_row(db, settings, fields, "Data Analyst", "SQL", loc="Calgary, AB")
    assert m.evaluate(j, md).drop_reason == "outside preferred locations"
    j, md = job_row(db, settings, fields, "Data Analyst", "SQL", loc="LaSalle, ON")   # ~10 km from Windsor
    assert m.evaluate(j, md).kept
    j, md = job_row(db, settings, fields, "Data Analyst Co-op (January 2027)", "SQL. 4 month work term.")
    assert "eligible terms" in m.evaluate(j, md).drop_reason
    j, md = job_row(db, settings, fields, "Data Analyst Co-op (May 2027)", "SQL. 4 month work term.")
    assert m.evaluate(j, md).kept
    j, md = job_row(db, settings, fields, "Data Analyst Co-op (May 2027)", "SQL. 16 month work term.")
    assert "term length" in m.evaluate(j, md).drop_reason


def test_outside_canada_dropped(settings, db, fields, profile):
    j, md = job_row(db, settings, fields, "Data Analyst", "SQL", loc="Austin, TX")
    assert ProfileMatcher(profile, settings).evaluate(j, md).drop_reason == "outside Canada"


def test_keyword_only_mode(settings, db, fields):
    j, md = job_row(db, settings, fields, "Registered Nurse", "Patient care", loc="Toronto, ON")
    r = ProfileMatcher(None, settings, keyword_mode_terms=["nurse"]).evaluate(j, md)
    assert r.kept and r.score > 0


def test_keyword_weighting_and_coverage():
    md = ("## Requirements\n- Advanced SQL\n- Tableau\n## Responsibilities\n- Use Excel\n"
          "## Nice to have\n- Python\n## About us\n- We love Kubernetes")
    kws = {k.term: k for k in extract_keywords("BI Analyst - SQL", md)}
    assert kws["SQL"].weight > kws["Excel"].weight
    assert "Kubernetes" not in kws          # only mentioned in "About us" -> not a job requirement
    assert kws["SQL"].must and not kws["Python"].must
    pct, matched, missing = coverage(list(kws.values()), "SQL and Excel")
    assert 0 < pct < 100 and "SQL" in matched and "Tableau" in missing


def test_profile_isolation(settings, profile):
    other = create_profile(settings, "Sam Roe", "sam")
    with pytest.raises(ProfileError):
        profile.path("..", "sam", "master_resume.yaml")
    with pytest.raises(ProfileError):
        load_profile(settings, "../sam")
    with pytest.raises(ProfileError):
        profile_dir(settings, "Sam/../../etc")
    assert other.master_resume()["contact"]["name"] == "Sam Roe"
    assert profile.master_resume()["contact"]["name"] == "Jordan Lee"


def test_scores_stored_per_profile(settings, db, fields, profile):
    from applymate.pipeline import score_profile
    other = create_profile(settings, "Nurse Pat", "pat", data={"fields": ["healthcare-nursing"],
                           "target_titles": ["Registered Nurse"], "preferred_locations": ["Windsor"]})
    job_row(db, settings, fields, "Data Analyst", "SQL and Power BI")
    score_profile(settings, db, profile)
    score_profile(settings, db, other)
    rows = {r["profile_id"]: r for r in db.q("SELECT * FROM profile_jobs")}
    assert rows["jordan"]["kept"] == 1 and rows["pat"]["kept"] == 0


def test_experience_years_and_seniority_gap(settings, db, fields, profile):
    from applymate.matching import experience_years
    m = {"experience": [{"start": "2024-01", "end": "2024-12"},
                        {"start": "2024-06", "end": "2025-05"},            # overlaps -> merged
                        {"start": "2022-01", "end": "2023-12", "type": "part-time"}]}
    assert experience_years(m) == 2.4   # 17 full-time months + 24 part-time months at half
    j, md = job_row(db, settings, fields, "Data Analyst", "SQL and Power BI. 7+ years of experience required.")
    r = ProfileMatcher(profile, settings).evaluate(j, md)
    assert not r.kept and r.drop_reason.startswith("needs 7+ years")


def test_skills_gate_lowers_title_only_matches(settings, db, fields, profile):
    good, md1 = job_row(db, settings, fields, "Data Analyst", "## Requirements\n- SQL\n- Power BI\n- Excel")
    bad, md2 = job_row(db, settings, fields, "Data Analyst", "## Requirements\n- Kotlin\n- Swift\n- Rust\n- Go",
                       loc="Windsor, Ontario")
    m = ProfileMatcher(profile, settings)
    assert m.evaluate(good, md1).score - m.evaluate(bad, md2).score > 20


def test_starter_profile_gets_no_senior_or_unrelated_jobs(settings, db, fields):
    p = create_profile(settings, "Ari Ray", "ari", data={
        "job_types": ["full-time", "co-op", "internship"], "seniority": ["student", "entry"], "fields": ["software"],
        "target_titles": ["Software Intern"], "skills": ["Java", "Python"], "anywhere_in_canada": True})
    m = ProfileMatcher(p, settings)
    def got(title, body):
        return m.evaluate(*job_row(db, settings, fields, title, body))
    assert got("Senior Java Developer", "Java and Python.").drop_reason == "too senior (senior)"
    assert "years of experience" in got("Java Developer", "Java. 3+ years of experience.").drop_reason
    assert not got("Account Executive", "Sell software to clients. Python a plus.").kept
    assert got("Java Developer", "Java. 1+ years of experience.").kept
    assert got("Software Developer Intern", "Java. 3 years of experience in a program.").kept


def test_failed_description_keeps_what_was_known(settings, db, fields):
    j, _ = job_row(db, settings, fields, "Developer", "Java. 6-10 years of experience.")
    assert j["yoe_min"] == 6
    again, _ = job_row(db, settings, fields, "Developer", "")
    assert again["id"] == j["id"] and again["yoe_min"] == 6 and again["seniority"] == j["seniority"]

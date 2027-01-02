from applymate.search import SearchParams, search
from test_matching import job_row


def test_default_and_custom_search(settings, db, fields, profile):
    from applymate.pipeline import score_profile
    job_row(db, settings, fields, "Data Analyst", "SQL, Power BI. $30 - $35 per hour", loc="Windsor, ON")
    job_row(db, settings, fields, "BI Developer Co-op (May 2027)", "Power BI. 4 month co-op term.", loc="Toronto, ON")
    job_row(db, settings, fields, "Registered Nurse", "RN required", loc="Windsor, ON", company="Windsor Regional Hospital")
    score_profile(settings, db, profile)
    default = search(db, settings, profile, SearchParams())
    titles = [r["title"] for r in default]
    assert "Data Analyst" in titles and "Registered Nurse" not in titles
    assert default == sorted(default, key=lambda r: -r["score"])
    co = search(db, settings, profile, SearchParams(job_type="co-op"))
    assert [r["title"] for r in co] == ["BI Developer Co-op (May 2027)"]
    # blank fields fall back to profile; keyword overrides title targets
    nurse = search(db, settings, profile, SearchParams(keywords="nurse", field="healthcare-nursing",
                                                       include_dropped=True))
    assert nurse and nurse[0]["title"] == "Registered Nurse"
    # no profile: keyword + location only
    anon = search(db, settings, None, SearchParams(keywords="nurse", location="Windsor"))
    assert [r["company"] for r in anon] == ["Windsor Regional Hospital"]
    assert search(db, settings, profile, SearchParams(min_score=101)) == []


def test_params_from_form():
    p = SearchParams.from_dict({"keywords": "", "skills": "SQL, Excel", "grad_only": "on", "min_pay": "20"})
    assert p.skills == ["SQL", "Excel"] and p.grad_only and p.min_pay == 20.0
    assert SearchParams.from_dict({}).is_blank()


def test_industry_filter_groups_detailed_fields(db):
    from applymate.search import SearchParams, _sql_filter, fields_for
    assert fields_for("tech") == ["software", "data-analytics", "ai-ml", "cybersecurity"]
    assert fields_for("software") == ["software"] and fields_for("") == []
    where, args = _sql_filter(SearchParams(field="healthcare"), db)
    assert "j.field IN (?,?)" in where and args[-2:] == ["healthcare-nursing", "allied-health-pharmacy"]


def test_find_understands_words(settings, db, fields):
    for t, d in [("Software Engineer", "Java"), ("Javascript Tutor", "teach javascript"), ("Marketing Intern", "social media"),
                 ("Registered Nurse", "RN required"), ("Finance Co-op", "Excel")]:
        job_row(db, settings, fields, t, d, loc="Toronto, ON", company=t + " Inc")
    find = lambda k: {r["title"] for r in search(db, settings, None, SearchParams(keywords=k))}
    assert find("software developer") == {"Software Engineer"} == find("software developer jobs in toronto")
    assert find("software developer windsor") == set()
    assert "Javascript Tutor" not in find("java") and find("rn") == {"Registered Nurse"} == find("nurses")
    assert find("internship") == {"Marketing Intern", "Finance Co-op"}


def test_student_and_term_words_go_by_what_the_job_is(settings, db, fields):
    for t, d in [("Software Developer, Early Careers", "Co-op work term, summer 2027, 4 months."), ("Developer Intern (Fall 2027)", "Internship."),
                 ("Developer Intern (2027)", "Internship."), ("Senior Developer", "We had a great summer 2027 plan. 8 years of experience.")]:
        job_row(db, settings, fields, t, d, loc="Toronto, ON", company=t + " Inc")
    db.x("UPDATE jobs SET term_start='2027-05', seniority='student' WHERE title LIKE '%Early Careers'")
    found = {r["title"] for r in search(db, settings, None, SearchParams(keywords="developer coop 2027 summer"))}
    assert found == {"Software Developer, Early Careers", "Developer Intern (2027)"}

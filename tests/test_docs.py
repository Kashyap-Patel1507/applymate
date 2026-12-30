"""Phase 6: resume/cover letter builder, honesty rule, PDF parse test."""
from pathlib import Path

import pytest
from pypdf import PdfReader

from applymate.docs.builder import TailorError, build_resume, kit_info, load_target, tailor_job
from applymate.docs import kit, llm
from applymate.docs.honesty import Facts, check_bullet, clean_sentences, unsupported
from applymate.docs.resume_model import fmt_date, make_headline
from applymate.pipeline import score_profile
from test_matching import job_row

JD = ("## Requirements\n- Strong SQL and Power BI skills required\n- Python an asset\n"
      "- Experience with Snowflake and dbt required\n- CPA designation is an asset\n"
      "## Responsibilities\n- Build dashboards in Power BI\n- Clean data with Excel and Python\n")


def _job(db, settings, fields, title="Data Analyst Co-op (May 2027)", body=JD + "\n4 month work term."):
    j, _ = job_row(db, settings, fields, title, body, loc="Windsor, ON", company="Acme Bank")
    return j["id"]


def test_dates_mm_yyyy():
    assert fmt_date("2025-05") == "05/2025" and fmt_date("September 2024") == "09/2024"
    assert fmt_date("present") == "Present" and fmt_date("9/2023") == "09/2023" and fmt_date(None) == ""


def test_honesty_detects_invented_claims(profile):
    facts = Facts(profile.master_resume())
    kws = ["SQL", "Snowflake", "dbt", "Power BI"]
    assert unsupported("Built dashboards with SQL and Power BI.", facts, kws) == []
    bad = unsupported("Used Snowflake and dbt to cut costs by 45%.", facts, kws)
    assert "Snowflake" in bad and "dbt" in bad and "number:45" in bad
    assert "licence:CPA" in unsupported("I hold a CPA designation.", facts, ["CPA"])
    text, removed = clean_sentences("I know SQL well. I am an expert in Snowflake.", facts, kws)
    assert text == "I know SQL well." and "Snowflake" in removed


def test_bullet_rewrite_may_not_add_numbers_or_skills(profile):
    facts = Facts(profile.master_resume())
    orig = profile.master_resume()["experience"][0]["bullets"][0]
    assert check_bullet(orig, orig, facts, ["SQL"])
    assert not check_bullet(orig + " saving 99 hours", orig, facts, ["SQL"])
    assert not check_bullet(orig + " using Snowflake", orig, facts, ["Snowflake"])


def _checker(settings, db, fields, profile):
    t = load_target(settings, db, profile, _job(db, settings, fields))
    m = profile.master_resume()
    return kit.Checker(m, Facts(m), [k.term for k in t.keywords], t.jd_md, [t.title, t.company])


def test_claude_lines_are_checked_against_their_own_entry(settings, db, fields, profile):
    ck = _checker(settings, db, fields, profile)
    e = ck.entry("e0")
    assert ck.entry("e9") is None and ck.entry("x") is None
    assert ck.bullet("Gave 40 branch managers clear reporting with 12 Power BI dashboards", e) is None
    assert "number" in ck.bullet("Cut costs by 45% with SQL reports", e)
    assert "Snowflake" in ck.bullet("Built Snowflake pipelines", e)
    assert "Tableau" in ck.bullet("Built Tableau dashboards for branch managers", e)     # a real skill, but not from this job
    assert "relocation" in ck.bullet("Ready to relocate for SQL work", e)
    # the employer's needs may be described; claiming them may not
    assert ck.sentence("Acme Bank builds on Snowflake.") is None
    assert "Snowflake" in ck.sentence("I have used Snowflake for years.")


def test_personal_rules():
    m = {"experience": [{"title": "Analyst", "company": "New Co", "bullets": ["a"]}, {"title": "ML Intern", "company": "Beta Labs Inc"},
                        {"title": "Data Entry Clerk", "company": "X"}],
         "projects": [{"name": "TASK_1", "tech": ["Python"], "bullets": ["Predicted prices"]}, {"name": "moss"}, {"name": "Mosses of Ontario"}]}
    out = kit.apply_rules(m, {"never_include": ["data entry", "moss"], "under_experience": {"TASK": "Beta Labs"},
                              "experience_order": ["Beta Labs"]})
    assert [e["company"] for e in out["experience"]] == ["New Co", "Beta Labs Inc"]
    assert out["experience"][1]["evidence"][0]["name"] == "TASK_1" and [e["rank"] for e in out["experience"]] == [1, 0]
    assert [p["name"] for p in out["projects"]] == ["Mosses of Ontario"] and len(m["projects"]) == 3
    assert kit.apply_rules(m, None)["projects"] == m["projects"]
    assert kit.apply_rules(m, {"leave_out_sections": ["projects", "contact"]})["projects"] == []


def test_claude_draft_is_corrected_once_then_used(settings, db, fields, profile, monkeypatch):
    jid = _job(db, settings, fields)
    good = ["Gave 40 branch managers clear reporting by building 12 Power BI dashboards",
            "Saved 6 hours a month by automating SQL reports", "Prepared member data in Excel for a 3-branch pilot",
            "Supported branch managers with Power BI and SQL reporting"]
    letter = ["I am applying to Acme Bank. " + "I enjoy careful analysis work. " * 14] + ["I enjoy clear reporting work. " * 16] * 3
    plan = {"skills": [{"group": "Technical", "items": ["SQL", "Power BI", "Snowflake"]}], "projects": [], "gaps": ["dbt: read the docs"],
            "experience": [{"id": "e0", "bullets": ["Raised revenue by 80% with SQL", *good]}, {"id": "e1", "bullets": good[:1]}],
            "cover_letter": letter}
    asked = []

    def fake(system, user, *a, **k):
        asked.append(user)
        return plan
    monkeypatch.setattr(llm, "backend", lambda s=None: "api")
    monkeypatch.setattr(llm, "call_claude", fake)
    res = tailor_job(settings, db, profile, jid)
    text = "\n".join(p.extract_text() for p in PdfReader(res["resume_path"]).pages)
    assert len(asked) == 2 and "number not in this entry: 80" in asked[1] and res["method"] == "claude"
    assert "jordan@example.com" not in asked[0]
    assert "Gave 40 branch managers" in text and "80%" not in text and "Snowflake" not in text
    assert kit_info(res["folder"])["gaps"] == ["dbt: read the docs"]


def test_kit_files(settings, db, fields, profile):
    from docx import Document
    from applymate.config import dump_yaml
    m = profile.master_resume()
    m["projects"] = [{"name": f"Project {c}", "date": "Jan 2025", "tech": ["Python"],
                      "bullets": [f"Built the {c} {w} service in Python and SQL for students who compare many options every single day"
                                  for w in ("import", "search", "report")]} for c in ("alpha", "beta", "gamma", "delta")]
    m["experience"][0]["bullets"] += [f"Documented {w} data checks in Excel so that branch staff could repeat them" for w in ("member", "loan", "card")]
    dump_yaml(m, profile.path("master_resume.yaml"))
    res = tailor_job(settings, db, profile, _job(db, settings, fields, body=JD + "\nUpload one PDF."), use_llm=False)
    f = kit_info(res["folder"])["files"]
    pages = lambda k: len(PdfReader(f[k]).pages)
    assert (pages("resume"), pages("resume2"), pages("cover"), pages("combined")) == (1, 2, 1, 2) and res["parse_ok"]
    for k in ("resume_docx", "resume2_docx", "cover_docx"):
        d = Document(str(f[k]))
        assert not d.tables and "Jordan Lee" in d.paragraphs[0].text
        assert not any(p.text for s in d.sections for p in (*s.header.paragraphs, *s.footer.paragraphs))
    info = kit_info(res["folder"])
    job = info["jobs"][0]
    assert (job["title"], job["company"], job["from"], job["to"]) == ("Data Analyst Co-op", "WFCU Credit Union", "05/2024", "08/2024")
    assert len(job["bullets"].splitlines()) >= 4 and "Python" in info["skills"]
    assert "CPA designation is an asset" in f["jd"].read_text() and "```\nWFCU Credit Union\n```" in f["form"].read_text()


def test_linkedin_is_required(settings, db, fields, profile):
    from applymate.config import dump_yaml
    assert kit.linkedin_link("https://www.linkedin.com/in/sam-lee/?x=1") == "linkedin.com/in/sam-lee"
    assert not kit.linkedin_link("linkedin.com/company/x") and not kit.linkedin_link("javascript:linkedin.com/in/x")
    m = profile.master_resume()
    m["contact"]["linkedin"] = ""
    dump_yaml(m, profile.path("master_resume.yaml"))
    with pytest.raises(TailorError, match="LinkedIn"):
        tailor_job(settings, db, profile, _job(db, settings, fields), use_llm=False)


def test_tailor_end_to_end_rule_based(settings, db, fields, profile):
    jid = _job(db, settings, fields)
    score_profile(settings, db, profile)
    res = tailor_job(settings, db, profile, jid, use_llm=False)
    resume, cover, notes = Path(res["resume_path"]), Path(res["cover_path"]), Path(res["notes_path"])
    assert resume.name == "Jordan_Lee_Resume_Acme_Bank_1pg.pdf" and cover.name == "Jordan_Lee_CoverLetter_Acme_Bank.pdf"
    assert resume.parent.parent.name == "Acme Bank" and resume.parent.name.endswith(f"_{jid}")
    assert str(resume).startswith(str(profile.applications_dir))
    # selectable text, contact details from master_resume, 1 page for a co-op
    r = PdfReader(str(resume))
    text = "\n".join(p.extract_text() for p in r.pages)
    assert len(r.pages) == 1 and "Jordan Lee" in text and "jordan@example.com" in text
    assert "Snowflake" not in text and "dbt" not in text and "CPA" not in text   # honesty
    assert text.index("SKILLS") < text.index("EDUCATION") < text.index("EXPERIENCE") < text.index("PROJECTS")
    assert "SUMMARY" not in text and "Data Analyst Co-op, WFCU Credit Union, Windsor, ON, 05/2024 - 08/2024" in text
    assert res["parse_ok"] and res["coverage"] >= res["before_coverage"]
    ctext = "\n".join(p.extract_text() for p in PdfReader(str(cover)).pages)
    assert "Data Analyst Co-op (May 2027, 4 months)" in ctext and "Acme Bank" in ctext
    assert len(ctext.split()) < 450
    n = notes.read_text()
    assert "You don't have this" in n and "Snowflake" in n and "dbt" in n
    assert db.one("SELECT status FROM applications WHERE profile_id='jordan' AND job_id=?", (jid,))["status"] == "saved"
    # reuse unless forced
    again = tailor_job(settings, db, profile, jid, use_llm=False)
    assert again["reused"]
    forced = tailor_job(settings, db, profile, jid, use_llm=False, force=True)
    assert not forced["reused"]


def test_experienced_layout_two_pages_max(settings, db, fields, profile):
    jid = _job(db, settings, fields, title="Senior Data Analyst", body=JD + "\n5+ years of experience.")
    res = tailor_job(settings, db, profile, jid, use_llm=False)
    r = PdfReader(res["resume_path"])
    text = "\n".join(p.extract_text() for p in r.pages)
    assert len(r.pages) <= 2 and text.index("SKILLS") < text.index("EXPERIENCE")


def test_resume_upload_parse(settings, tmp_path):
    from applymate.docs.render import html_to_pdf
    from applymate.docs.resume_parse import parse_resume_pdf
    pdf = html_to_pdf("<h1>Priya Shah</h1><p>priya@example.com | 519-555-0101 | Windsor, ON</p>"
                      "<h2>Skills</h2><p>Python, SQL, Excel, Tableau</p><h2>Experience</h2>"
                      "<p>Registered Practical Nurse, Hotel-Dieu Grace</p><p>CPR, BLS certified</p>")
    out = parse_resume_pdf(pdf, settings)
    p, m = out["profile"], out["master_resume"]
    assert p["name"] == "Priya Shah" and p["email"] == "priya@example.com" and p["city"] == "Windsor"
    assert {"Python", "SQL", "Excel", "Tableau"} <= set(p["skills"])
    assert "BLS" in p["certifications_licences"]
    assert m["contact"]["phone"] == "519-555-0101" and "imported_text" in m


@pytest.mark.parametrize("example,title,body,order,must_have", [
    ("master_resume_nursing.yaml", "Registered Practical Nurse - Medicine",
     "## Requirements\n- Current CNO registration as an RPN is required\n- BLS required\n- Epic charting\n"
     "## Responsibilities\n- Medication administration and wound care\n",
     ["LICENCES & REGISTRATION", "CLINICAL EXPERIENCE", "EDUCATION", "CERTIFICATIONS"],
     ["College of Nurses of Ontario", "BLS", "London, ON"]),
    ("master_resume_trades.yaml", "309A Electrical Apprentice",
     "## Requirements\n- Registered 309A apprentice\n- Working at Heights required\n- Valid G licence\n"
     "## Responsibilities\n- Conduit installation and troubleshooting\n",
     ["TICKETS & CERTIFICATIONS", "EXPERIENCE", "TOOLS & EQUIPMENT", "EDUCATION"], ["Working at Heights"]),
    ("master_resume_retail.yaml", "Part-time Sales Associate",
     "## Requirements\n- Customer service and cash handling\n- POS experience\n- Weekend availability\n",
     ["EXPERIENCE", "SKILLS", "AVAILABILITY"], ["Evenings and weekends"]),
])
def test_field_layouts(settings, db, fields, example, title, body, order, must_have):
    from applymate.config import yaml_loads
    from applymate.profiles import create_profile
    master = yaml_loads((Path(__file__).parent.parent / "examples" / example).read_text())
    pid = example.split("_")[2].split(".")[0]
    p = create_profile(settings, master["contact"]["name"], pid, master["contact"]["email"],
                       master["contact"]["city"], master_resume=master)
    j, _ = job_row(db, settings, fields, title, body)
    res = tailor_job(settings, db, p, j["id"], use_llm=False)
    text = "\n".join(pg.extract_text() for pg in PdfReader(res["resume_path"]).pages)
    pos = [text.index(h) for h in order]
    assert pos == sorted(pos), (order, text[:600])
    for m in must_have:
        assert m in text
    assert res["parse_ok"] and "True" not in text
    for line in text.splitlines():               # no licence/cert listed twice
        if line.startswith("• ") and "(" in line:
            assert text.count(line) == 1, line


def test_audit_accepts_numbers_from_a_job_title_wrapped_in_the_pdf(settings, db, fields, profile):
    title = ("2027 Summer Student Opportunities Technology & Operations - "
             "Machine Learning Software Engineer, 4-8 Months")
    res = tailor_job(settings, db, profile, _job(db, settings, fields, title), use_llm=False)
    assert Path(res["cover_path"]).exists()


def test_exempt_phrase_matches_across_line_breaks_only_as_a_whole(profile):
    facts = Facts(profile.master_resume())
    ex = ["Software Engineer, 4-8 Months"]
    assert unsupported("Re: Software\nEngineer, 4-\n8 Months", facts, [], ex) == []
    assert "number:8" in unsupported("I have 8 years of experience.", facts, [], ex)
    assert "Snowflake" in unsupported("I know Snowflake.", facts, ["Snowflake"], ["Snowflake Developer"])


def test_headline_never_claims_a_licence_or_skill_from_the_job_title(settings, db, fields, profile):
    from applymate.docs.resume_model import core_title
    assert core_title("2027 Student Opportunities RBC Borealis - Software Developer, 4-8 Months") == "Software Developer"
    t = load_target(settings, db, profile, _job(db, settings, fields, "Registered Nurse (RN)"))
    assert "Nurse" not in make_headline(profile.master_resume(), t)


RESUME_TEXT = """SAM LEE
github.com/samlee   |  linkedin.com/in/samlee  |   sam@example.com   |   (519) 555-0101
Technical Skills
●  Languages:  Python, SQL,  C++
●  Web, Mobile & Backend:  Flask, HTML/CSS, Kotlin Multiplatform
(KMP), Android Development

Education
Master of Applied Computing  May 2026 - Present
University of Windsor • Windsor, ON, Canada
●  GPA: 3.5 / 4.0

Experience
Machine Learning Intern  Sep 2024
Acme Labs • Online
●  Built and shipped 4 predictive systems with Python, owning the full
pipeline from data to validation
●  Improved quality by up to 15% per model
Data Clerk  Jan 2023 - Apr 2023
Beta Corp • Windsor, ON
●  Cleaned sales data with SQL

Projects
Forecast App (Web)  Feb 2024  - May 2024
●  Built a Flask app for stock forecasts

Certifications
●  Cisco  - Data Science Fundamentals

Extracurricular Activities
●  Event Lead:  Organised  campus programs
"""


def test_resume_text_becomes_structured_sections(settings):
    from applymate.docs.resume_parse import parse_resume_text
    out = parse_resume_text(RESUME_TEXT, settings)
    m = out["master_resume"]
    assert m["skills"]["Languages"] == ["Python", "SQL", "C++"]
    assert m["skills"]["Web, Mobile & Backend"] == ["Flask", "HTML/CSS", "Kotlin Multiplatform (KMP)", "Android Development"]
    ml, clerk = m["experience"]
    assert (ml["title"], ml["company"], ml["date"], ml["type"]) == ("Machine Learning Intern", "Acme Labs", "Sep 2024", "internship")
    assert ml["bullets"][0].endswith("owning the full pipeline from data to validation") and len(ml["bullets"]) == 2
    assert (clerk["title"], clerk["company"], clerk["end"]) == ("Data Clerk", "Beta Corp", "Apr 2023")
    assert m["education"][0]["school"] == "University of Windsor" and m["education"][0]["gpa"] == "3.5 / 4.0"
    assert m["projects"][0]["name"] == "Forecast App (Web)" and m["projects"][0]["end"] == "May 2024"
    assert m["licences_certifications"] == [{"name": "Cisco - Data Science Fundamentals"}]
    assert m["volunteer"][0]["title"] == "Event Lead"
    assert {"HTML", "CSS", "KMP"} <= set(out["profile"]["skills"]) and "SAM" not in out["profile"]["skills"]
    assert out["profile"]["target_titles"] == ["Machine Learning Intern", "Data Clerk"]


def test_imported_resume_builds_a_full_student_resume(settings, db, fields):
    from applymate.docs.resume_parse import parse_resume_text
    from applymate.profiles import create_profile
    out = parse_resume_text(RESUME_TEXT, settings)
    p = create_profile(settings, "Sam Lee", "samlee", data=out["profile"], master_resume=out["master_resume"])
    res = tailor_job(settings, db, p, _job(db, settings, fields), use_llm=False)
    pages = PdfReader(res["resume_path"]).pages
    text = "\n".join(x.extract_text() for x in pages)
    heads = ["SKILLS", "EDUCATION", "EXPERIENCE", "PROJECTS", "CERTIFICATIONS"]
    assert len(pages) == 1 and [text.index(h) for h in heads] == sorted(text.index(h) for h in heads)
    assert "02/2024 - 05/2024" in text and "Extracurricular Activities".upper() in text
    assert "Acme Labs" in PdfReader(res["cover_path"]).pages[0].extract_text()


def test_headline_never_claims_a_rank_not_held(settings, db, fields, profile):
    t = load_target(settings, db, profile, _job(db, settings, fields, "Director of Widgets"))
    assert "Director" not in make_headline(profile.master_resume(), t)


def test_fitting_the_page_keeps_a_bullet_for_every_job(profile, settings, db, fields):
    from applymate.docs.resume_model import drop_lowest
    t = load_target(settings, db, profile, _job(db, settings, fields))
    doc = build_resume(profile.master_resume(), t, "professional")
    while doc.items["projects"] or doc.items["volunteer"]:
        assert all(it.bullets for it in doc.items["experience"])
        assert drop_lowest(doc)


def test_keywords_are_real_skills_and_proven_ones_are_all_listed(settings, db, fields, profile):
    from applymate.config import dump_yaml
    m = profile.master_resume()
    m["skills"] = {"Tools": ["GitHub", "SQL", "LangGraph"], "Data": ["Excel"], "Other": ["Python"]}
    dump_yaml(m, profile.path("master_resume.yaml"))
    jid = _job(db, settings, fields, title="Software Developer", body="## Requirements\n- Version control, SQL, LLM and Kafka\n- Work at our CENTRE, a centre for all, posting ET27\n")
    terms = {k.term.lower() for k in load_target(settings, db, profile, jid).keywords}
    assert {"version control", "llm", "kafka", "sql"} <= terms and not {"centre", "et27"} & terms
    res = tailor_job(settings, db, profile, jid, use_llm=False)
    text = " ".join(PdfReader(res["resume_path"]).pages[0].extract_text().split())
    assert "Version control" in text and "LLM" in text and "Kafka" not in text
    ck = kit.Checker(m, Facts(m), ["LLM", "Kafka"], "", [])
    assert "LLM" in ck.bullet("Built an LLM report", ck.entry("e0"))              # known, but not from that job


def test_only_the_wrong_part_is_written_again():
    first = {"skills": [1], "experience": [{"id": "e0", "bullets": ["a"]}, {"id": "[e1]", "bullets": ["b"]}], "projects": [], "cover_letter": ["x"]}
    out = kit.merge(first, {"experience": [{"id": "e1", "bullets": ["c"]}], "projects": [], "cover_letter": [], "skills": []})
    assert [r["bullets"] for r in out["experience"]] == [["a"], ["c"]] and out["cover_letter"] == ["x"] and out["skills"] == [1]
    good = {"experience": {"e0": list("abcd")}, "cover_letter": ["word " * 85] * 4}
    assert not kit.is_short(good, {"experience": [{}]}) and kit.is_short(good, {"experience": [{}, {}]})


def test_centered_resume_follows_the_persons_rules(settings, db, fields, profile, monkeypatch):
    from docx import Document
    from applymate.config import dump_yaml
    m = profile.master_resume()
    m["confirmed_skills"] = {"Data": ["Snowflake", "Kafka"]}
    m["projects"] = [{"name": n, "date": y, "tech": ["Python", "SQL"], "bullets": [f"Built the {n} {w} service in Python and SQL for students who compare many options"
                      for w in ("import", "search", "report")]} for n, y in (("Alpha", "2024"), ("Beta", "2025"), ("Gamma", "2026"))]
    dump_yaml(m, profile.path("master_resume.yaml"))
    profile.data["resume_rules"] = {"style": "centered", "project_order": ["Gamma", "Beta", "Alpha"], "earliest_start": "2027-05"}
    own = [b for b in m["experience"][0]["bullets"]]
    plan = {"summary": "Analyst with SQL and Power BI work. Holds a CPA designation.", "keywords": ["Snowflake", "dashboards", "made up"], "gaps": [],
            "skills": [{"group": "Data", "items": ["SQL", "Snowflake", "dbt"]}, {"group": "Tools", "items": ["Power BI"]}, {"group": "More", "items": ["Python"]}],
            "experience": [{"id": "e0", "focus": "Power BI Dashboards", "bullets": own}, {"id": "e1", "focus": "Kafka Lead", "bullets": []}],
            "projects": [{"id": f"p{i}", "bullets": m["projects"][i]["bullets"]} for i in (0, 2, 1)], "cover_letter": []}
    monkeypatch.setattr(llm, "backend", lambda s=None: "api")
    monkeypatch.setattr(llm, "call_claude", lambda *a, **k: plan)
    res = tailor_job(settings, db, profile, _job(db, settings, fields))
    text = "\n".join(p.extract_text() for p in PdfReader(res["resume_path"]).pages)
    heads = [text.index(h) for h in ("SUMMARY", "SKILLS", "EDUCATION", "WORK EXPERIENCE", "PROJECTS")]
    assert heads == sorted(heads) and text.index("Gamma") < text.index("Beta") < text.index("Alpha")
    assert "(Power BI Dashboards)" in text and "Kafka" not in text and "Snowflake" in text and "dbt" not in text and "CPA" not in text
    d = Document(str(kit_info(res["folder"])["files"]["resume_docx"]))
    assert not d.tables and d.paragraphs[0].alignment == 1 and any("\t" in p.text for p in d.paragraphs)
    assert kit_info(res["folder"])["jobs"][0]["title"] == "Data Analyst Co-op"         # forms get the real title alone
    # a real extra skill is never credited to a job
    ck = kit.Checker(m, Facts(m), ["Snowflake"], "", [])
    assert "Snowflake" in ck.bullet("Built Snowflake reports for managers", m["experience"][0])
    early = _job(db, settings, fields, title="Data Analyst Co-op (January 2027)", body=JD + "\nStarts January 2027. 4 month work term.")
    with pytest.raises(TailorError, match="starts in January 2027"):
        tailor_job(settings, db, profile, early)

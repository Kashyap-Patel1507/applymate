"""Phase 6: resume/cover letter builder, honesty rule, PDF parse test."""
from pathlib import Path

import pytest
from pypdf import PdfReader

from applymate.docs.builder import apply_llm, build_resume, load_target, tailor_job
from applymate.docs.honesty import Facts, check_bullet, clean_sentences, unsupported
from applymate.docs.resume_model import fmt_date
from applymate.pipeline import score_profile
from test_matching import job_row

JD = ("## Requirements\n- Strong SQL and Power BI skills required\n- Python an asset\n"
      "- Experience with Snowflake and dbt required\n- CPA designation is an asset\n"
      "## Responsibilities\n- Build dashboards in Power BI\n- Clean data with Excel and Python\n")


def _job(db, settings, fields, title="Data Analyst Co-op (May 2027)", body=JD + "\n4 month work term."):
    j, _ = job_row(db, settings, fields, title, body, loc="Windsor, ON", company="Acme Bank")
    return j["id"]


def test_dates_mmm_yyyy():
    assert fmt_date("2025-05") == "May 2025" and fmt_date("September 2024") == "Sep 2024"
    assert fmt_date("present") == "Present" and fmt_date("09/2023") == "Sep 2023"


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


def test_llm_output_is_filtered(settings, db, fields, profile):
    t = load_target(settings, db, profile, _job(db, settings, fields))
    doc = build_resume(profile.master_resume(), t, "professional")
    facts = Facts(profile.master_resume())
    first = next(b for _, _, b in doc.all_bullets())
    plan = {"headline": "Data Analyst | Snowflake expert", "summary": "Analyst skilled in SQL. Certified CPA.",
            "skills_order": [], "projects": [], "gaps": ["Snowflake", "dbt"],
            "bullets": [{"id": first.id, "text": first.original + " using dbt, improving speed by 80%"}],
            "cover_letter": ["I am applying to Acme Bank as a Data Analyst Co-op. I have 10 years of Snowflake experience."]}
    paras, rejected = apply_llm(doc, t, plan, facts)
    assert "Snowflake" not in doc.headline
    assert "CPA" not in doc.summary and "SQL" in doc.summary
    assert first.text == first.original
    assert paras == ["I am applying to Acme Bank as a Data Analyst Co-op."]
    assert rejected


def test_tailor_end_to_end_rule_based(settings, db, fields, profile):
    jid = _job(db, settings, fields)
    score_profile(settings, db, profile)
    res = tailor_job(settings, db, profile, jid, use_llm=False)
    resume, cover, notes = Path(res["resume_path"]), Path(res["cover_path"]), Path(res["notes_path"])
    assert resume.name == "Jordan_Lee_Resume_Acme_Bank.pdf" and cover.name == "Jordan_Lee_CoverLetter_Acme_Bank.pdf"
    assert resume.parent.parent.name == "Acme Bank" and resume.parent.name.endswith(f"_{jid}")
    assert str(resume).startswith(str(profile.applications_dir))
    # selectable text, contact details from master_resume, 1 page for a co-op
    r = PdfReader(str(resume))
    text = "\n".join(p.extract_text() for p in r.pages)
    assert len(r.pages) == 1 and "Jordan Lee" in text and "jordan@example.com" in text
    assert "Snowflake" not in text and "dbt" not in text and "CPA" not in text   # honesty
    assert text.index("SKILLS") < text.index("EDUCATION") < text.index("EXPERIENCE")  # student layout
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
    assert len(r.pages) <= 2 and text.index("EXPERIENCE") < text.index("SKILLS")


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

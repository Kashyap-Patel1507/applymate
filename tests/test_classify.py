import pytest

from applymate.classify import (classify, classify_job_type, classify_seniority, detect_credentials,
                                detect_flags, detect_term, grad_eligibility, parse_location, parse_pay,
                                years_of_experience)
from applymate.models import RawJob


def raw(title, body="", **kw):
    return RawJob(source="t", company="Co", board_key="t:co:x", external_id="1", title=title, url="u",
                  description_text=body, **kw)


@pytest.mark.parametrize("title,hint,body,expected", [
    ("Software Developer Co-op (Summer 2027)", "Full time", "", "co-op"),
    ("Data Analyst Intern", None, "", "internship"),
    ("Summer Student - Parks", None, "", "internship"),
    ("New Grad Software Engineer", None, "", "new-grad"),
    ("Seasonal Retail Associate", None, "", "seasonal"),
    ("Registered Nurse - Temporary Full-Time", None, "", "temporary"),
    ("Project Coordinator (12-month contract)", None, "", "contract"),
    ("Personal Support Worker - Casual", None, "", "casual"),
    ("Cashier", "Part time", "", "part-time"),
    ("Accountant", None, "This is a permanent full-time position.", "full-time"),
    ("Analyst", "Full time", "This co-op work term runs for 4 months.", "co-op"),
    ("Analyst", None, "This is a 12-month contract position.", "contract"),
])
def test_job_type(title, hint, body, expected):
    assert classify_job_type(title, hint, body) == expected


@pytest.mark.parametrize("title,jt,yoe,expected", [
    ("Software Engineering Intern", "internship", None, "student"),
    ("Director, Finance", "full-time", None, "director+"),
    ("Store Manager", "full-time", None, "manager"),
    ("Senior Data Engineer", "full-time", None, "senior"),
    ("Junior Developer", "full-time", None, "junior"),
    ("Analyst", "full-time", 5, "intermediate"),
    ("Analyst", "full-time", 0, "entry"),
    ("New Grad Analyst", "new-grad", None, "entry"),
    ("Account Manager", "full-time", 2, "junior"),
    ("DevOps Architect", "full-time", None, "intermediate"),
    ("Superviseur(e) de production", "full-time", None, "manager"),
    ("Directeur adjoint de magasin", "full-time", None, "manager"),
    ("Directrice, Finances", "full-time", None, "director+"),
    ("Section Chief, Stress", "full-time", None, "manager"),
    ("HR Business Partner", "full-time", None, "junior"),
])
def test_seniority(title, jt, yoe, expected):
    assert classify_seniority(title, jt, yoe, None) == expected


@pytest.mark.parametrize("title,body,expected", [
    ("Registered Practical Nurse", "Provide patient care. CNO registration required.", "healthcare-nursing"),
    ("Electrician Apprentice", "309A apprenticeship, WHMIS", "skilled-trades"),
    ("Data Analyst", "SQL, Power BI dashboards", "data-analytics"),
    ("Line Cook", "Food handler certificate", "hospitality-food"),
    ("Forklift Operator", "warehouse shipping receiving", "logistics-warehouse-transport"),
    ("Early Childhood Educator", "RECE in good standing", "education-childcare"),
    ("Policy Analyst", "Ontario Public Service ministry", "government-public-service"),
    ("Pharmacy Assistant", "dispensing prescriptions", "allied-health-pharmacy"),
    ("Mechanical Engineer", "SolidWorks, GD&T, P.Eng", "mechanical-engineering"),
    ("Ingénieur(e) mécanique", "", "mechanical-engineering"),
    ("Ingénieur système", "", "general-engineering"),
    ("Banking Advisor", "", "banking"),
    ("Personal Banking Associate", "", "banking"),
    ("Automotive Finance Internship", "", "finance-accounting"),
    ("Investment Banking Analyst", "", "investments-capital-markets"),
    ("Commercial Underwriter", "", "insurance"),
    ("Automotive Service Technician", "310S", "automotive"),
    ("Heavy Duty Mechanic", "", "automotive"),
    ("Aircraft Maintenance Engineer", "", "aerospace-aviation"),
    ("Nuclear Medicine Technologist", "", "allied-health-pharmacy"),
    ("Food & Consumables Team Associate", "", "retail"),
    ("Senior Software Engineer", "python", "software"),
    ("Payroll Administrator", "general ledger", "finance-accounting"),
    ("Mystery role", "", "other"),
])
def test_field(fields, title, body, expected):
    assert classify(raw(title, body), fields).field == expected


def test_term_detection():
    assert detect_term("Co-op Student - Fall 2027", "", "co-op") == ("2027-09", [])
    assert detect_term("Engineering Intern", "This is a 4, 8 or 12 month internship starting January 2027.",
                       "internship") == ("2027-01", [4, 8, 12])
    assert detect_term("Analyst Co-op", "Work term: May 2027 (8 months). Posted Nov 2026.", "co-op") == ("2027-05", [8])
    assert detect_term("Analyst", "3 years of experience", "full-time") == (None, [])


def test_licence_detection_and_requiredness():
    found = {c["name"]: c for c in detect_credentials(
        "Must hold a valid Red Seal certificate. Valid G licence required. WHMIS training is an asset. "
        "P.Eng designation required. Secret level security clearance is mandatory. "
        "Food Handler certification preferred. Forklift certification required.")}
    assert found["Red Seal"]["required"] and found["G licence"]["required"] and found["P.Eng"]["required"]
    assert found["Security clearance"]["required"] and found["Forklift"]["required"]
    assert not found["WHMIS"]["required"] and not found["Food Handler"]["required"]
    assert "Red Seal" in found["Red Seal"]["sentence"]


def test_flags_and_grad_eligibility():
    text = ("Candidates must be returning to school following the work term. Bilingualism (English and French) "
            "is required. You must have your own vehicle. Rotating night shifts. This is a unionized position "
            "(CUPE Local 1). Must be a Canadian citizen.")
    flags = {f["flag"] for f in detect_flags(text)}
    assert {"return_to_school", "french_required", "own_vehicle", "shift_night", "union",
            "citizenship_required"} <= flags
    assert grad_eligibility("co-op", text, detect_flags(text)) == "undergrad_only"
    assert grad_eligibility("internship", "Open to recent graduates within 12 months.", []) == "grad_ok"
    assert grad_eligibility("internship", "Great team.", []) == "unclear"
    assert grad_eligibility("full-time", "", []) is None


def test_pay_and_yoe():
    assert parse_pay("Hourly rate: $18.50 – $21.00 per hour")["period"] == "hour"
    p = parse_pay("The base salary range for this role is $72,000 to $90,000 annually.")
    assert (p["min"], p["max"], p["period"]) == (72000, 90000, "year")
    assert parse_pay("We raised $50 million in funding") is None
    assert years_of_experience("3-5 years of experience in retail; 2+ years supervisory experience") == 2


@pytest.mark.parametrize("s,city,prov,country,remote", [
    ("Toronto, ON", "Toronto", "ON", "Canada", False),
    ("Remote - Canada", None, None, "Canada", True),
    ("Windsor, Ontario", "Windsor", "ON", "Canada", False),
    ("Windsor", None, None, None, False),            # ambiguous without province
    ("Seattle, WA", "Seattle", "WA", "United States", False),
    ("Montréal, Québec", "Montreal", "QC", "Canada", False),
    ("Hybrid - Vancouver, BC", "Vancouver", "BC", "Canada", False),
    # "CA" = California
    ("San Jose, CA, US", "San Jose", "CA", "United States", False),
    ("Dana Point, CA, United States", "Dana Point", "CA", "United States", False),
    ("New York City, NY; San Francisco, CA", "San Francisco", "CA", "United States", False),
    ("US, CA, Santa Clara", "Santa Clara", "CA", "United States", False),
    ("Ontario, CA, US", "Ontario", "CA", "United States", False),
    ("Richmond, CA, United States", "Richmond", "CA", "United States", False),
    # "CA" = Canada
    ("Toronto, ON, CA", "Toronto", "ON", "Canada", False),
    ("CA, Ontario, Brockville", "Brockville", "ON", "Canada", False),
    ("CA-Quebec-Mirabel", "Mirabel", "QC", "Canada", False),
    ("Vancouver, CA / New York, US", "Vancouver", "BC", "Canada", False),
    ("San Francisco, CA; Toronto, Canada", "Toronto", "ON", "Canada", False),
    ("Remote (US, CA)", None, None, "Canada", True),
    ("CA", None, None, "Canada", False),
])
def test_location(s, city, prov, country, remote):
    loc = parse_location(s)
    assert (loc.city, loc.province, loc.country, loc.remote) == (city, prov, country, remote)


def test_work_mode(fields):
    assert classify(raw("Analyst", "This is a hybrid role, 3 days a week in office.", locations=["Toronto, ON"]), fields).work_mode == "hybrid"
    assert classify(raw("Analyst", "", locations=["Remote (Canada)"]), fields).work_mode == "remote"
    assert classify(raw("Analyst", "", locations=["Calgary, AB"]), fields).work_mode == "on-site"


def test_parse_timestamp_only_exact_past_times():
    from applymate.util import parse_timestamp
    assert parse_timestamp("2026-12-01T10:30:00.123-05:00") == "2026-12-01T15:30:00+00:00"
    assert parse_timestamp(1764599400000) == "2025-12-01T14:30:00+00:00"
    for v in (None, "", "2026-12-01", "2026-12-01T00:00:00Z", "2026-12-01T10:30:00", "2999-01-01T10:30:00Z", "Posted Today"):
        assert parse_timestamp(v) is None


@pytest.mark.parametrize("title,hint,body,expected", [
    ("Staff AI Engineer", "Full time", "Mentor interns and co-op students through code reviews.", "full-time"),
    ("Electrician", "Full time", "Coordinate activities of co-op students and apprentices.", "full-time"),
    ("Registered Dietitian", "Full time", "Completion of an accredited dietetic internship program.", "full-time"),
    ("Senior Mechanical Designer", "Co-op", "", "full-time"),
    ("Data Analyst Student", "Full time", "", "internship"),
    ("Summer 2027 Student - Data Analyst, Commercial Banking", "Full time", "", "internship"),
    ("Data Science & AI - Quality (Winter 2027)", "Full time", "", "internship"),
    ("Student Life Coordinator", "Full time", "", "full-time"),
    ("Actuarial Analyst", "Full time", "As an actuarial co-op student, you will gain experience.", "co-op"),
])
def test_student_jobs_are_told_apart(title, hint, body, expected):
    assert classify_job_type(title, hint, body) == expected


@pytest.mark.parametrize("text,years", [
    ("- **6-10 years** of professional experience", 6), ("Minimum of four years' experience in IT", 4),
    ("Eight (8) years or more of responsible experience", 8), ("10 or more years of relevant engineering experience", 10),
    ("3 à 5 années d’expérience en développement", 3), ("Founded ten years ago", None),
])
def test_years_wordings(text, years):
    assert years_of_experience(text) == years


@pytest.mark.parametrize("text,years", [
    ("- 5+ years of data or platform engineering", 5), ("- 7-10 years of relevant cybersecurity, technology risk, or program delivery", 7),
    ("Minimum 3 years working in a DevOps-related role, and minimum 2 years of programming", 3),
    ("12+ years in IT with 5+ years in cloud architecture", 12), ("Typically 7 years of legal practice", 7),
    ("With more than 70 years of business and technical expertise", None), ("For over 15 years in Canada we have grown", None),
    ("completed within the past 2 years or expected within 6 months", None), ("Completion of 1 year Food Service Worker program", None),
    ("Duration: 1 year", None), ("a 4 year degree", None),
])
def test_years_asked_for_without_the_word_experience(text, years):
    from applymate.classify import years_of_experience
    assert years_of_experience(text) == years

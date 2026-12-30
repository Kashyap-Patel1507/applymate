import json
import shutil
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
FIX = Path(__file__).resolve().parent / "fixtures"


def load_fixture(name):
    p = FIX / name
    return json.loads(p.read_text()) if name.endswith(".json") else p.read_text()


class FakeResponse:
    def __init__(self, url, payload, status=200):
        self.url, self.status = url, status
        self.text = payload if isinstance(payload, str) else json.dumps(payload)
        self.headers = {}

    def json(self):
        return json.loads(self.text)


class FakeHttp:
    """Routes by URL substring -> payload (dict/list/str or callable(url, body))."""

    def __init__(self, routes):
        self.routes = routes
        self.calls = []
        self.min_interval = 0

    def _find(self, url, body=None):
        self.calls.append((url, body))
        for key, payload in self.routes.items():
            if key in url:
                return payload(url, body) if callable(payload) else payload
        raise AssertionError(f"unexpected URL {url}")

    def get(self, url, **kw):
        return FakeResponse(url, self._find(url))

    def get_json(self, url, **kw):
        return self._find(url)

    def post_json(self, url, body, **kw):
        return self._find(url, body)


@pytest.fixture
def home(tmp_path, monkeypatch):
    for f in ("config.yaml", "fields.yaml"):
        shutil.copy(ROOT / f, tmp_path / f)
    (tmp_path / "companies.yaml").write_text("companies: []\n")
    shutil.copytree(ROOT / "templates", tmp_path / "templates")
    shutil.copytree(ROOT / "prompts", tmp_path / "prompts")
    monkeypatch.setenv("APPLYMATE_HOME", str(tmp_path))
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    return tmp_path


@pytest.fixture(autouse=True)
def no_claude(monkeypatch):
    """Tests never reach a real Claude account."""
    monkeypatch.setenv("APPLYMATE_NO_CLAUDE_CODE", "1")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)


@pytest.fixture
def settings(home):
    from applymate.config import load_settings
    return load_settings(home)


@pytest.fixture
def fields(settings):
    from applymate.config import load_fields
    return load_fields(settings)


@pytest.fixture
def db(settings):
    from applymate.db import DB
    return DB(settings.db_path)


SAMPLE_MASTER = {
    "contact": {"name": "Jordan Lee", "email": "jordan@example.com", "phone": "519-555-0100",
                "city": "Windsor", "province": "ON", "linkedin": "linkedin.com/in/jordanlee",
                "github": "github.com/jlee"},
    "headline": "Data Analyst",
    "summary": "Data analyst with co-op experience building SQL reports and Power BI dashboards.",
    "skills": {"Technical": ["Python", "SQL", "Power BI", "Excel", "Tableau"],
               "Soft skills": ["Communication", "Teamwork"]},
    "licences_certifications": [{"name": "G licence", "issuer": "Ontario"},
                                {"name": "First Aid/CPR", "issuer": "St. John Ambulance", "date": "Mar 2025"}],
    "education": [{"school": "University of Windsor", "credential": "Bachelor of Computer Science",
                   "program": "Computer Science", "start": "Sep 2022", "end": "Apr 2026",
                   "details": ["Dean's List 2024"]}],
    "experience": [
        {"title": "Data Analyst Co-op", "company": "WFCU Credit Union", "city": "Windsor, ON",
         "start": "May 2024", "end": "Aug 2024", "type": "co-op", "tech": ["SQL", "Power BI"],
         "bullets": ["Built 12 Power BI dashboards used by 40 branch managers",
                     "Automated monthly SQL reports, cutting preparation time by 6 hours",
                     "Cleaned member data in Excel for a 3-branch pilot"]},
        {"title": "Sales Associate", "company": "Best Buy", "city": "Windsor, ON",
         "start": "Sep 2022", "end": "Apr 2024", "type": "part-time",
         "bullets": ["Served 60+ customers per shift and handled cash", "Trained 4 new associates"]},
    ],
    "projects": [{"name": "Transit Delay Analysis", "date": "Jan 2025", "tech": ["Python", "pandas"],
                  "bullets": ["Analyzed 2 million transit records with Python and pandas"]}],
    "volunteer": [], "awards": ["Dean's List 2024"], "languages": ["English"],
}


@pytest.fixture
def profile(settings):
    from applymate.profiles import create_profile
    return create_profile(settings, "Jordan Lee", "jordan", "jordan@example.com", "Windsor", data={
        "job_types": ["full-time", "new-grad", "co-op", "internship"],
        "seniority": ["student", "entry", "junior"],
        "fields": ["data-analytics", "software"],
        "target_titles": ["Data Analyst", "Business Intelligence Analyst"],
        "skills": ["Python", "SQL", "Power BI", "Excel"],
        "certifications_licences": ["G licence", "First Aid/CPR"],
        "countries": ["Canada"],
        "preferred_locations": ["Windsor", "Toronto", "Remote-Canada"],
        "max_commute_km": 60,
        "work_mode": ["remote", "hybrid", "on-site"],
        "work_eligibility_flags": ["security clearance"],
        "exclude_keywords": ["commission only"],
        "student_info": {"school": "University of Windsor", "eligible_terms": ["May 2027"],
                         "accepted_lengths": [4, 8]},
    }, master_resume=SAMPLE_MASTER)

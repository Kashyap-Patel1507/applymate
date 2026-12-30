"""Profiles: one folder per person under profiles/<id>/.

profile.yaml           preferences that drive filtering, ranking and search defaults
master_resume.yaml     the ONLY source of facts about the person
cover_letter_base.md   optional tone / story / motivations
applications/          generated documents (per job)

Isolation: every path is resolved inside that profile's folder and profile ids are validated,
so one profile can never read or write another's files.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .config import Settings, current_fields, dump_yaml, load_yaml
from .util import PROFILE_ID_RE, slugify


class ProfileError(Exception):
    pass


JOB_TYPES = ["full-time", "part-time", "contract", "co-op", "internship", "new-grad",
             "temporary", "seasonal", "casual"]
SENIORITIES = ["student", "entry", "junior", "intermediate", "senior", "manager", "director+"]
EDUCATION_LEVELS = ["high-school", "diploma", "bachelors", "masters", "phd"]
WORK_MODES = ["remote", "hybrid", "on-site"]


@dataclass
class Profile:
    id: str
    dir: Path
    data: dict = field(default_factory=dict)

    # convenient accessors ---------------------------------------------------------------
    def get(self, key: str, default: Any = None) -> Any:
        v = self.data.get(key, default)
        return default if v is None else v

    def list(self, key: str) -> list:
        v = self.data.get(key) or []
        return list(v) if isinstance(v, (list, tuple)) else [v]

    @property
    def name(self) -> str:
        return self.data.get("name") or self.id

    @property
    def student(self) -> dict:
        return self.data.get("student_info") or {}

    def path(self, *parts: str) -> Path:
        """Resolve a path inside this profile's folder; refuse anything that escapes it."""
        p = (self.dir.joinpath(*parts)).resolve()
        if p != self.dir.resolve() and self.dir.resolve() not in p.parents:
            raise ProfileError(f"path escapes profile folder: {p}")
        return p

    @property
    def original_resume(self) -> Path:
        """The resume PDF the person uploaded, used as-is for "apply with my resume"."""
        return self.dir / "resume.pdf"

    @property
    def applications_dir(self) -> Path:
        return self.path("applications")

    def master_resume(self) -> dict:
        data = load_yaml(self.path("master_resume.yaml")) or {}
        return data if isinstance(data, dict) else {}

    def cover_letter_base(self) -> str:
        p = self.path("cover_letter_base.md")
        return p.read_text(encoding="utf-8") if p.exists() else ""

    def resume_prompt(self) -> str:
        """The person's own instructions for their documents."""
        p = self.path("resume_prompt.md")
        return p.read_text(encoding="utf-8") if p.exists() else ""

    def save(self) -> None:
        dump_yaml(self.data, self.path("profile.yaml"))


def validate_profile_id(pid: str) -> str:
    if not pid or not PROFILE_ID_RE.match(pid):
        raise ProfileError(f"invalid profile id {pid!r}: use lowercase letters, digits, '-' or '_'")
    return pid


def profile_dir(settings: Settings, pid: str) -> Path:
    validate_profile_id(pid)
    base = settings.profiles_dir.resolve()
    d = (base / pid).resolve()
    if d.parent != base:
        raise ProfileError("profile path escapes profiles directory")
    return d


def list_profiles(settings: Settings) -> list[Profile]:
    base = settings.profiles_dir
    if not base.exists():
        return []
    out = []
    for d in sorted(base.iterdir()):
        if d.is_dir() and PROFILE_ID_RE.match(d.name) and (d / "profile.yaml").exists():
            out.append(load_profile(settings, d.name))
    return out


def load_profile(settings: Settings, pid: str) -> Profile:
    d = profile_dir(settings, pid)
    data = load_yaml(d / "profile.yaml")
    if data is None:
        raise ProfileError(f"profile {pid!r} not found (expected {d / 'profile.yaml'})")
    if data.get("fields"):
        data["fields"] = current_fields(data["fields"])
    if data and "countries" not in data:                       # made when ApplyMate only covered Canada
        data["countries"] = [] if data.pop("allow_outside_canada", False) else ["Canada"]
    return Profile(id=pid, dir=d, data=data or {})


def default_profile_data(name: str, email: str = "", city: str = "") -> dict:
    return {
        "name": name,
        "email": email,
        "city": city,
        "job_types": [],          # empty: every type
        "seniority": [],          # empty: every level
        "fields": [],
        "target_titles": [],
        "skills": [],
        "certifications_licences": [],
        "education_level": [],
        "student_info": None,
        "preferred_locations": [city] if city else [],
        "countries": [],          # where the person can work; empty: every country
        "anywhere_in_canada": False,      # anywhere in those countries, not only near preferred_locations
        "max_commute_km": None,
        "work_mode": ["remote", "hybrid", "on-site"],
        "min_pay": None,          # e.g. {amount: 22, period: hour} or {amount: 60000, period: year}
        "languages": ["English"],
        "work_eligibility_flags": [],
        "watchlist_companies": [],
        "exclude_keywords": [],
        "availability": None,     # retail/hospitality résumés: e.g. "Evenings and weekends"
        "notifications": {"channels": ["email"], "email": email, "telegram_chat_id": None,
                          "discord_webhook_env": None, "instant_alerts": True,
                          "weekly_digest": True},
    }


MASTER_RESUME_TEMPLATE = {
    "contact": {"name": "", "email": "", "phone": "", "city": "", "province": "",
                "linkedin": "", "github": "", "portfolio": ""},
    "headline": "",
    "summary": "",
    "skills": {"Technical": [], "Tools": [], "Soft skills": []},
    "licences_certifications": [
        # {name: "Registered Practical Nurse (RPN)", issuer: "CNO", number: "", date: "Jun 2024", expires: ""}
    ],
    "education": [
        # {school: "", credential: "Bachelor of Science", program: "", start: "Sep 2022", end: "Apr 2026",
        #  gpa: "", details: []}
    ],
    "experience": [
        # {title: "", company: "", city: "", start: "May 2024", end: "Aug 2024", type: "co-op",
        #  bullets: ["Did X using Y, achieving Z"]}
    ],
    "projects": [
        # {name: "", link: "", date: "", tech: [], bullets: []}
    ],
    "volunteer": [],
    "awards": [],
    "languages": [],
    "tools_equipment": [],
    "availability": "",
}


def create_profile(settings: Settings, name: str, pid: str | None = None, email: str = "",
                   city: str = "", data: dict | None = None,
                   master_resume: dict | None = None) -> Profile:
    pid = validate_profile_id(pid or slugify(name, 40).replace("-", "_") or "profile")
    d = profile_dir(settings, pid)
    if (d / "profile.yaml").exists():
        raise ProfileError(f"profile {pid!r} already exists")
    d.mkdir(parents=True, exist_ok=True)
    (d / "applications").mkdir(exist_ok=True)
    pdata = default_profile_data(name, email, city)
    if data:
        pdata.update({k: v for k, v in data.items() if v not in (None, "", [])})
    prof = Profile(id=pid, dir=d, data=pdata)
    prof.save()
    mr = master_resume or {**MASTER_RESUME_TEMPLATE,
                           "contact": {**MASTER_RESUME_TEMPLATE["contact"], "name": name,
                                       "email": email, "city": city}}
    dump_yaml(mr, d / "master_resume.yaml")
    if not (d / "cover_letter_base.md").exists():
        (d / "cover_letter_base.md").write_text(
            "# Cover letter base (optional)\n\n"
            "Write a few sentences about your tone, personal story and motivations.\n"
            "ApplyMate uses this for voice only; facts always come from your profile.\n",
            encoding="utf-8")
    return prof

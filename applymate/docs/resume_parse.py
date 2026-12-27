"""'Upload resume to auto-fill': parse a resume PDF into editable profile defaults.

Extracts (rule-based, no guessing): name, email, phone, city, LinkedIn/GitHub, skills (from the
skill vocabulary), job titles (from fields.yaml title phrases), licences/certifications, likely
field(s), and the sections themselves (see resume_sections.py): grouped skills, jobs, education,
projects, certifications and activities. The raw text is kept under `imported_text`; nothing is invented.
"""
from __future__ import annotations

import io
import re
from pathlib import Path

from pypdf import PdfReader

from ..classify import CITIES, PROV_LOOKUP, canonical_credentials, classify_field
from ..config import Settings, load_fields
from ..keywords import BUILTIN_TERMS, MULTI, tool_tokens
from ..profiles import MASTER_RESUME_TEMPLATE
from ..util import contains_phrase, norm
from .resume_sections import parse_sections, skill_names

EMAIL_RX = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
PHONE_RX = re.compile(r"(?:\+?1[\s.-]?)?\(?\d{3}\)?[\s.-]?\d{3}[\s.-]?\d{4}")
SECTION_RX = re.compile(r"^\s*(summary|profile|objective|skills|technical skills|experience|work experience|"
                        r"professional experience|education|projects|certifications|licences|licenses|"
                        r"volunteer|awards|languages)\s*:?\s*$", re.I | re.M)


def pdf_to_text(data: bytes) -> str:
    return "\n".join((p.extract_text() or "") for p in PdfReader(io.BytesIO(data)).pages)


def parse_resume_text(text: str, settings: Settings) -> dict:
    fields = load_fields(settings)
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    nt = norm(text)
    email = (EMAIL_RX.search(text) or [None])[0] if EMAIL_RX.search(text) else ""
    phone = PHONE_RX.search(text).group(0) if PHONE_RX.search(text) else ""
    name = ""
    for ln in lines[:5]:
        if EMAIL_RX.search(ln) or PHONE_RX.search(ln) or len(ln.split()) > 5:
            continue
        if re.fullmatch(r"[A-Za-zÀ-ÿ'.-]+(?: [A-Za-zÀ-ÿ'.-]+){1,3}", ln):
            name = ln.title() if ln.isupper() else ln
            break
    city = ""
    for c in CITIES:
        if contains_phrase(norm(" ".join(lines[:6])), c):
            city = c.title()
            break
    linkedin = (re.search(r"(?:https?://)?(?:www\.)?linkedin\.com/in/[\w-]+", text) or [""])[0] \
        if re.search(r"linkedin\.com/in/", text) else ""
    github = (re.search(r"(?:https?://)?github\.com/[\w-]+", text) or [""])[0] if "github.com/" in text else ""

    skills = []
    for term in sorted(set(BUILTIN_TERMS) | set(MULTI)):
        if len(norm(term)) > 1 and contains_phrase(nt, term):
            skills.append(term)
    for tok in tool_tokens(text):
        if len(tok) <= 6 and tok.lower() not in (s.lower() for s in skills) and tok.lower() not in PROV_LOOKUP:
            skills.append(tok)
    # prefer the resume's own spelling
    spelled = []
    for s in skills:
        m = re.search(r"(?<![A-Za-z0-9])" + re.escape(s) + r"(?![A-Za-z0-9])", text, re.I)
        spelled.append(m.group(0) if m else s)
    titles = []
    for fid, spec in fields.items():
        for phrase in spec.get("title") or []:
            for ln in lines:
                if len(ln) < 70 and contains_phrase(norm(ln), phrase) and ln not in titles:
                    titles.append(ln)
    titles = titles[:8]
    found = parse_sections(text)
    if found.get("experience"):  # real job titles beat lines that merely contain a role word
        titles = list(dict.fromkeys(e["title"] for e in found["experience"]))[:8]
    if found.get("skills"):
        spelled = skill_names(found["skills"])
    licences = sorted(canonical_credentials([text]))
    field, scores = classify_field(" ".join(titles), text, fields)
    fields_out = [f for f in scores][:3] or ([field] if field != "other" else [])
    sections: dict[str, str] = {}
    parts = SECTION_RX.split(text)
    for i in range(1, len(parts) - 1, 2):
        sections[parts[i].strip().lower()] = parts[i + 1].strip()[:4000]
    profile = {"name": name, "email": email, "city": city, "skills": list(dict.fromkeys(spelled))[:60],
               "target_titles": titles, "certifications_licences": licences, "fields": fields_out}
    master = {**MASTER_RESUME_TEMPLATE,
              "contact": {**MASTER_RESUME_TEMPLATE["contact"], "name": name, "email": email,
                          "phone": phone, "city": city, "linkedin": linkedin, "github": github},
              "summary": sections.get("summary") or sections.get("profile") or "",
              "skills": {"Skills": list(dict.fromkeys(spelled))[:60]},
              "licences_certifications": [{"name": l} for l in licences],
              **found,
              "imported_text": text[:20000]}
    return {"profile": profile, "master_resume": master, "sections": sections}


def parse_resume_pdf(path_or_bytes, settings: Settings) -> dict:
    data = Path(path_or_bytes).read_bytes() if isinstance(path_or_bytes, (str, Path)) else path_or_bytes
    return parse_resume_text(pdf_to_text(data), settings)

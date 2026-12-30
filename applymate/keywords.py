"""Job keyword extraction and weighting.

Keywords come from a vocabulary (fields.yaml phrases + built-in lexicon + the profile's own
skills) plus acronym/tool-like tokens found in the posting. Each keyword is weighted by WHERE it
appears (title > requirements > responsibilities > nice-to-have > other) and how often.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass

from .util import contains_phrase, count_phrase, norm

LEXICON = """
python java javascript typescript c c++ c# go golang rust ruby php swift kotlin scala r matlab sql nosql
html css react angular vue node.js express django flask spring spring boot .net asp.net graphql rest api
microservices docker kubernetes terraform ansible jenkins github actions gitlab ci/cd git linux unix bash
powershell aws azure gcp google cloud amazon web services lambda s3 ec2 snowflake databricks spark hadoop
kafka airflow dbt etl elt data warehouse data modeling data pipelines tableau power bi looker excel
vba pandas numpy scikit-learn pytorch tensorflow keras machine learning deep learning nlp computer vision
llm generative ai statistics a/b testing data visualization dashboards jira confluence agile scrum kanban
salesforce sap oracle workday servicenow sharepoint microsoft office microsoft 365 outlook word powerpoint
quickbooks sage xero netsuite gaap ifrs reconciliation accounts payable accounts receivable general ledger
month-end close financial reporting budgeting forecasting variance analysis audit tax payroll
financial modeling valuation underwriting kyc aml anti-money laundering compliance risk management
customer service client service sales cold calling crm hubspot negotiation account management
communication teamwork leadership problem solving time management attention to detail multitasking
project management stakeholder management presentation skills public speaking mentoring coaching
autocad solidworks catia revit inventor ansys gd&t plc scada hmi lean six sigma 5s kaizen root cause analysis
quality control quality assurance iso 9001 iatf 16949 ppap apqp fmea spc cnc machining welding
blueprint reading schematics troubleshooting preventive maintenance hydraulics pneumatics electrical
hvac plumbing carpentry forklift warehouse inventory shipping receiving picking packing rf scanner wms
logistics supply chain procurement purchasing dispatch routing fleet
patient care medication administration charting documentation triage wound care infection control
vital signs epic meditech cerner ehr emr long-term care acute care palliative care mental health
dementia care personal care mobility assistance phlebotomy specimen collection laboratory
pharmacy dispensing compounding
cash handling point of sale pos merchandising visual merchandising stocking opening closing
food safety food preparation cooking baking barista bartending serving guest services housekeeping
curriculum lesson planning classroom management special education early childhood education
child development behaviour management
recruitment onboarding employee relations hris compensation benefits labour relations
policy analysis research program evaluation report writing briefing notes legislation
case management crisis intervention counselling harm reduction community outreach fundraising
figma adobe creative suite photoshop illustrator indesign after effects premiere pro ux design ui design
user research wireframing prototyping branding copywriting content creation social media seo sem
google analytics email marketing marketing campaigns
bilingual french english spanish mandarin punjabi
""".split("\n")
LEXICON_TERMS: list[str] = []
for line in LEXICON:
    # multi-word phrases are separated by two spaces in spirit; build from known multi-word list
    pass

MULTI = [
    "spring boot", "rest api", "github actions", "ci/cd", "google cloud", "amazon web services",
    "data warehouse", "data modeling", "data pipelines", "power bi", "machine learning",
    "deep learning", "computer vision", "generative ai", "a/b testing", "data visualization",
    "microsoft office", "microsoft 365", "accounts payable", "accounts receivable",
    "general ledger", "month-end close", "financial reporting", "variance analysis",
    "financial modeling", "anti-money laundering", "risk management", "customer service",
    "client service", "cold calling", "account management", "problem solving",
    "time management", "attention to detail", "project management", "stakeholder management",
    "presentation skills", "public speaking", "six sigma", "root cause analysis",
    "quality control", "quality assurance", "iso 9001", "iatf 16949", "cnc machining",
    "blueprint reading", "preventive maintenance", "rf scanner", "supply chain",
    "patient care", "medication administration", "wound care", "infection control",
    "vital signs", "long-term care", "acute care", "palliative care", "mental health",
    "dementia care", "personal care", "mobility assistance", "specimen collection",
    "cash handling", "point of sale", "visual merchandising", "food safety", "food preparation",
    "guest services", "lesson planning", "classroom management", "special education",
    "early childhood education", "child development", "behaviour management",
    "employee relations", "labour relations", "policy analysis", "program evaluation",
    "report writing", "briefing notes", "case management", "crisis intervention",
    "harm reduction", "community outreach", "adobe creative suite", "after effects",
    "premiere pro", "ux design", "ui design", "user research", "content creation",
    "social media", "google analytics", "email marketing", "marketing campaigns",
    "lean manufacturing", "data analysis", "data entry", "technical support", "help desk",
    "test automation", "unit testing", "object-oriented programming", "version control",
    "scikit-learn", "node.js", "asp.net", ".net", "c++", "c#", "gd&t",
]
GENERIC = {
    "data", "time", "management", "production", "testing", "closing", "opening", "detail", "office",
    "analysis", "design", "research", "service", "services", "care", "control", "quality", "power",
    "cloud", "web", "api", "rest", "spring", "boot", "actions", "modeling", "pipelines", "learning",
    "deep", "vision", "computer", "generative", "visualization", "dashboards", "microsoft", "word",
    "outlook", "accounts", "payable", "receivable", "general", "ledger", "month-end", "close",
    "financial", "reporting", "variance", "risk", "customer", "client", "sales", "account",
    "communication", "teamwork", "leadership", "problem", "solving", "attention", "multitasking",
    "project", "stakeholder", "presentation", "public", "speaking", "mentoring", "coaching", "root",
    "cause", "assurance", "machining", "blueprint", "reading", "schematics", "preventive",
    "maintenance", "electrical", "inventory", "shipping", "receiving", "picking", "packing",
    "logistics", "supply", "chain", "dispatch", "routing", "fleet", "patient", "medication",
    "administration", "documentation", "wound", "infection", "vital", "signs", "long-term", "acute",
    "palliative", "mental", "health", "dementia", "personal", "mobility", "assistance", "specimen",
    "collection", "laboratory", "pharmacy", "dispensing", "cash", "handling", "point", "sale",
    "merchandising", "visual", "stocking", "food", "safety", "preparation", "cooking", "baking",
    "serving", "guest", "curriculum", "lesson", "planning", "classroom", "special", "education",
    "early", "childhood", "child", "development", "behaviour", "recruitment", "onboarding",
    "employee", "relations", "compensation", "benefits", "labour", "policy", "program",
    "evaluation", "report", "writing", "briefing", "notes", "legislation", "case", "crisis",
    "intervention", "counselling", "harm", "reduction", "community", "outreach", "fundraising",
    "creative", "suite", "after", "effects", "premiere", "pro", "ux", "ui", "user", "wireframing",
    "prototyping", "branding", "copywriting", "content", "creation", "social", "media", "email",
    "marketing", "campaigns", "english", "statistics", "budgeting", "forecasting", "audit", "tax",
    "payroll", "compliance", "negotiation", "troubleshooting", "kanban", "warehouse", "agile",
    "a/b", "ci/cd", "s3", "ec2", "lambda", "express", "go", "c", "r", "a", "skills", "spoken", "machine", "neural", "language", "processing",
}
# words that are never a skill/requirement keyword on their own, whatever vocabulary they came from
NOT_KEYWORDS = {"students", "student", "community", "candidates", "candidate", "team", "teams", "people",
                "members", "skills", "time", "can", "work", "role", "company", "position", "opportunity",
                "experience", "ability", "knowledge", "development", "environment", "support", "customers"}
SINGLE = sorted({w for line in LEXICON for w in line.split()
                 if len(w) > 1 and w not in GENERIC and w not in {"and", "of", "the", "to"}})
STANDALONE_OK = {"excel", "sql", "python", "java", "tableau", "salesforce", "sap", "jira",
                 "figma", "photoshop", "illustrator", "indesign", "autocad", "solidworks",
                 "kubernetes", "docker", "aws", "azure", "gcp", "react", "angular", "forklift",
                 "bilingual", "french", "agile", "scrum", "budgeting", "forecasting", "audit",
                 "payroll", "compliance", "negotiation", "troubleshooting", "statistics", "welding",
                 "hvac", "plumbing", "carpentry", "phlebotomy", "triage", "charting", "epic",
                 "merchandising", "barista", "bartending", "housekeeping", "dispatch", "procurement",
                 "purchasing", "logistics", "inventory", "recruitment", "onboarding", "fundraising",
                 "copywriting", "branding", "wireframing", "prototyping", "seo", "sem", "crm"}
SINGLE = sorted(set(SINGLE) | STANDALONE_OK)
BUILTIN_TERMS = sorted(set(MULTI) | set(SINGLE))

ACRONYMS = {
    "aws": "Amazon Web Services", "gcp": "Google Cloud Platform", "rpn": "Registered Practical Nurse",
    "rn": "Registered Nurse", "bls": "Basic Life Support", "acls": "Advanced Cardiac Life Support",
    "cpr": "Cardiopulmonary Resuscitation", "whmis": "Workplace Hazardous Materials Information System",
    "ci/cd": "Continuous Integration/Continuous Delivery", "ml": "Machine Learning",
    "nlp": "Natural Language Processing", "etl": "Extract, Transform, Load",
    "crm": "Customer Relationship Management", "erp": "Enterprise Resource Planning",
    "kpi": "Key Performance Indicator", "bi": "Business Intelligence", "ux": "User Experience",
    "ui": "User Interface", "pos": "Point of Sale", "ehr": "Electronic Health Record",
    "emr": "Electronic Medical Record", "gaap": "Generally Accepted Accounting Principles",
    "ifrs": "International Financial Reporting Standards", "plc": "Programmable Logic Controller",
    "hvac": "Heating, Ventilation and Air Conditioning", "cad": "Computer-Aided Design",
    "qa": "Quality Assurance", "seo": "Search Engine Optimization", "pmp": "Project Management Professional",
    "cpa": "Chartered Professional Accountant", "aml": "Anti-Money Laundering", "kyc": "Know Your Customer",
    "psw": "Personal Support Worker", "ece": "Early Childhood Educator", "hris": "Human Resources Information System",
    "sem": "Search Engine Marketing", "llm": "Large Language Model", "api": "Application Programming Interface",
    "eit": "Engineer-in-Training", "wms": "Warehouse Management System", "spc": "Statistical Process Control",
    "fmea": "Failure Mode and Effects Analysis", "ppap": "Production Part Approval Process",
    "apqp": "Advanced Product Quality Planning", "scada": "Supervisory Control and Data Acquisition",
    "hmi": "Human-Machine Interface", "sql": "SQL",
}
REVERSE_ACRONYMS = {norm(v): k for k, v in ACRONYMS.items()}

ACRONYM_STOP = {"cad", "usd", "eur", "gbp", "irl", "can", "cs", "ote", "hq", "nyc", "sf", "eoe", "aoda", "lgbtq", "lgbtq2s", "ceo", "cfo", "usa", "us", "ca", "inc", "ltd",
                "faq", "hr", "it", "pm", "am", "est", "pst", "gmt", "id", "ok", "eg", "ie", "etc",
                "na", "tbd", "llc", "corp", "dei", "edi", "bipoc", "ont", "qc", "bc", "ab", "on",
                "ns", "nb", "mb", "sk", "nl", "pei", "gta", "fte", "pto", "rrsp", "dpsp", "esop",
                "eap", "wfh", "ii", "iii", "iv", "vp", "svp", "evp", "cv", "faqs", "we", "you", "our",
                "or", "and", "the", "to", "of", "in", "a", "an", "nyse", "tsx", "nasdaq", "ai", "stem",
                "eeo", "eeoc", "dst", "ofccp", "ada", "pst", "edt", "est", "utc", "asap", "fyi", "q1", "q2",
                "q3", "q4", "yoe", "gpa", "re", "w2", "ccpa", "gdpr", "pii", "sms", "url", "faq", "nda", "rsu", "rsus"}

SECTION_RULES = [
    ("nice", r"nice[- ]to[- ]have|asset|preferred|bonus|plus|desirable|good to have"),
    ("req", r"requirement|qualification|must[- ]have|what you('| wi)ll? (bring|need)|who you are|you have|skills|experience|what we('re| are) looking for|about you|you bring|competenc|education"),
    ("resp", r"responsibilit|what you('| wi)ll do|duties|the role|day[- ]to[- ]day|your impact|key accountabilit|you will|the opportunity|job description|summary"),
    ("ignore", r"about us|about the company|who we are|benefits|perks|what we offer|equal opportunit|accommodation|diversity|inclusion|our commitment|compensation|why join|application process|how to apply"),
]
SECTION_WEIGHT = {"title": 3.0, "req": 2.5, "resp": 1.5, "nice": 1.0, "other": 1.0, "ignore": 0.2}


@dataclass
class Keyword:
    term: str            # canonical (job's spelling where found)
    weight: float
    sections: list[str]
    count: int
    must: bool           # appears in title or requirements

    def as_dict(self) -> dict:
        return {"term": self.term, "weight": round(self.weight, 2), "sections": self.sections,
                "count": self.count, "must": self.must}


def split_sections(md: str) -> list[tuple[str, str]]:
    """Split markdown into (section_kind, text) chunks based on headings/bold lines."""
    chunks: list[tuple[str, str]] = []
    kind = "other"
    buf: list[str] = []
    for line in (md or "").splitlines():
        s = line.strip()
        heading = None
        if s.startswith("#"):
            heading = s.strip("# ")
        elif re.fullmatch(r"\*\*[^*]{3,80}\*\*:?", s) or (len(s) < 70 and s.endswith(":") and not s.startswith("-")):
            heading = s.strip("*: ")
        if heading is not None:
            if buf:
                chunks.append((kind, "\n".join(buf)))
                buf = []
            low = heading.lower()
            kind = "other"
            for k, rx in SECTION_RULES:
                if re.search(rx, low):
                    kind = k
                    break
            continue
        buf.append(line)
    if buf:
        chunks.append((kind, "\n".join(buf)))
    return chunks


def tool_tokens(text: str) -> set[str]:
    """Acronyms / tool-like tokens (AWS, SAP, PowerBI, Node.js, C#)."""
    out = set()
    for m in re.finditer(r"\b([A-Z][A-Z0-9&/+#.]{1,7})\b", text or ""):
        tok = m.group(1).strip(".")
        if tok.lower() not in ACRONYM_STOP and not tok.isdigit() and len(tok) >= 2 \
                and not re.fullmatch(r"[A-Z]/[A-Z]", tok):
            out.add(tok)
    for m in re.finditer(r"\b([A-Z][a-z]+[A-Z][A-Za-z]+|[A-Za-z]+\.js)\b", text or ""):
        out.add(m.group(1))
    return out


def term_variants(term: str) -> list[str]:
    t = norm(term)
    v = [term]
    if t in ACRONYMS:
        v.append(ACRONYMS[t])
    if t in REVERSE_ACRONYMS:
        v.append(REVERSE_ACRONYMS[t].upper())
    return v


def has_term(text_norm: str, term: str) -> bool:
    return any(contains_phrase(text_norm, v) for v in term_variants(term))


def extract_keywords(title: str, md: str, vocab_extra: list[str] | None = None,
                     fields: dict | None = None, limit: int = 40) -> list[Keyword]:
    # Where a term comes from decides how much evidence it needs:
    #   known skills (built-in lexicon, the candidate's own skills) count anywhere;
    #   field-signal phrases and unknown capitalised tokens (e.g. "PinFlex", "WeWork") only count
    #   when they appear in the title / requirements / responsibilities / nice-to-have sections.
    vocab = set(BUILTIN_TERMS)
    for t in vocab_extra or []:
        if t and len(t) < 60:
            vocab.add(t)
    known = {norm(t) for t in vocab}
    for spec in (fields or {}).values():
        vocab.update(spec.get("body") or [])
    vocab.update(tool_tokens(md))
    sections = [("title", title or "")] + split_sections(md)
    structured = any(k in ("req", "resp", "nice") for k, _ in sections)
    strong = {"title", "req", "resp", "nice"} if structured else {"title", "req", "resp", "nice", "other"}
    normed = [(k, norm(txt), txt) for k, txt in sections]
    found: dict[str, Keyword] = {}
    whole = " ".join(n for _, n, _ in normed)
    for term in vocab:
        nt = norm(term)
        if not nt or nt in ACRONYM_STOP or nt in NOT_KEYWORDS or len(nt) < 2 and nt not in ("c", "r"):
            continue
        variants = term_variants(term)
        nvars = [norm(v) for v in variants]
        if not any(v and v in whole for v in nvars):  # cheap substring pre-check
            continue
        total_w, total_c, secs = 0.0, 0, []
        for kind, ntext, _raw in normed:
            c = sum(count_phrase(ntext, v) for v, nv in zip(variants, nvars) if nv in ntext)
            if c:
                total_w += SECTION_WEIGHT[kind] * (1 + math.log(c))
                total_c += c
                secs.append(kind)
        if total_c:
            if not set(secs) & strong and (nt not in known or set(secs) <= {"ignore"}):
                continue
            key = REVERSE_ACRONYMS.get(nt, nt)
            spelled = _job_spelling(md + "\n" + (title or ""), term)
            kw = Keyword(term=spelled, weight=total_w, sections=sorted(set(secs)), count=total_c,
                         must=bool({"title", "req"} & set(secs)))
            if key not in found or found[key].weight < kw.weight:
                found[key] = kw
    # drop terms fully contained in a longer found term with equal/greater weight
    # drop a term that never appears outside a longer found term ("BI" only inside "Power BI")
    allk = list(found.values())
    pruned: list[Keyword] = []
    for k in allk:
        nk = norm(k.term)
        longer = [p for p in allk if norm(p.term) != nk and contains_phrase(norm(p.term), nk)]
        if longer and k.count <= sum(p.count for p in longer):
            continue
        pruned.append(k)
    pruned.sort(key=lambda k: (-k.weight, -len(k.term)))
    return pruned[:limit]


def _job_spelling(text: str, term: str) -> str:
    """Return the term as spelled in the posting (e.g. 'PowerBI' vs 'Power BI')."""
    for v in term_variants(term):
        m = re.search(r"(?<![A-Za-z0-9])" + re.escape(v) + r"(?![A-Za-z0-9])", text, re.I)
        if m:
            return m.group(0)
    return term


def resume_terms(master: dict) -> list[str]:
    """Every skill/tool/licence string present in a master resume (facts only)."""
    out: list[str] = []
    skills = master.get("skills") or {}
    if isinstance(skills, dict):
        for v in skills.values():
            out.extend(v or [])
    elif isinstance(skills, list):
        out.extend(skills)
    for v in (master.get("confirmed_skills") or {}).values():      # real, but listed only when a posting asks
        out.extend(v or [])
    for lc in master.get("licences_certifications") or []:
        out.append(lc.get("name") if isinstance(lc, dict) else str(lc))
    for e in master.get("experience") or []:
        out.extend(e.get("tech") or e.get("skills") or [])
    for p in master.get("projects") or []:
        out.extend(p.get("tech") or [])
    out.extend(master.get("tools_equipment") or [])
    langs = master.get("languages") or []
    out.extend(l if isinstance(l, str) else l.get("language", "") for l in langs)
    return [str(x).strip() for x in out if x and str(x).strip()]


def resume_text(master: dict) -> str:
    """Flatten a master resume to text for keyword presence checks."""
    parts: list[str] = [master.get("summary") or "", master.get("headline") or ""]
    parts.extend(resume_terms(master))
    for sec in ("experience", "projects", "volunteer"):
        for e in master.get(sec) or []:
            parts.extend([e.get("title") or "", e.get("name") or "", e.get("company") or ""])
            parts.extend(e.get("bullets") or [])
    for ed in master.get("education") or []:
        parts.extend([ed.get("credential") or "", ed.get("program") or "", ed.get("school") or ""])
        parts.extend(ed.get("details") or [])
    for a in master.get("awards") or []:
        parts.append(a if isinstance(a, str) else a.get("name", ""))
    return "\n".join(str(p) for p in parts if p)


def coverage(keywords: list[Keyword], text: str) -> tuple[float, list[str], list[str]]:
    """Weighted % of job keywords present in text. Returns (pct, matched, missing)."""
    nt = norm(text)
    total = sum(k.weight for k in keywords) or 1.0
    got, matched, missing = 0.0, [], []
    for k in keywords:
        if has_term(nt, k.term):
            got += k.weight
            matched.append(k.term)
        else:
            missing.append(k.term)
    return round(100.0 * got / total, 1), matched, missing

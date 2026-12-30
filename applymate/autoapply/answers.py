"""The questions employers ask, the person's saved answers, and matching one to the other.

Saved in profiles/<id>/answers.yaml: {answers: {key: value}, extra: [{q, a}], pending: [{q, options, company}],
auto_submit: bool}.
"""
from __future__ import annotations

import os
import re

from ..config import dump_yaml, load_yaml
from ..profiles import Profile
from ..util import norm

YN = ("Yes", "No")
DECLINE = "Prefer not to say"
ONE_SCHOOL = "Only the school above"


def Q(key, label, options=None, pat=None, need=False, hint="", kind="text", when=None):
    """`when` = (another question, the answers to it that make this one apply). It is not asked, needed or used otherwise."""
    return {"key": key, "label": label, "options": options, "pat": pat, "need": need, "hint": hint, "kind": kind, "when": when}


PERMITS = ("Study permit (can work on or off campus)", "Study permit with co-op work permit", "Post-graduation work permit",
           "Open work permit", "Employer-specific work permit", "Other")
NO_SCHOOL = "None yet"
LEVELS = (NO_SCHOOL, "High school", "Trade certificate or apprenticeship", "College certificate or diploma", "Bachelor's degree",
          "Master's degree", "Doctorate", "Professional degree (law, medicine and others)")
STUDIED = ("", *LEVELS[2:])                      # "" = not answered yet: still ask
STUDENT = ("enrolled", ("Yes",))


# `pat` answers a form question directly. It must only match wording that means exactly this question;
# anything less certain is left to Claude, which must point to the saved answer it used.
GROUPS: list[tuple[str, str, list[dict]]] = [
    ("About you", "", [
        Q("first_name", "Legal first name", pat=r"(legal )?(first|given) name", need=True),
        Q("last_name", "Legal last name", pat=r"(legal )?(last|family) name|surname", need=True),
        Q("middle_name", "Middle name", pat=r"(legal )?middle (name|initial)s?"),
        Q("preferred_name", "Preferred first name", pat=r"preferred (first )?name"),
        Q("email", "Email", pat=r"e-?mail( address)?", need=True, kind="email"),
        Q("phone", "Phone", pat=r"(mobile |cell )?(phone|telephone)( number)?", need=True, kind="tel"),
        Q("phone_type", "Phone type", ("Mobile", "Landline"), pat=r"phone (device )?type|type of phone"),
        Q("address", "Street address", pat=r"(street )?address( line 1)?", need=True),
        Q("address2", "Apartment, suite or unit", pat=r"(street )?address( line)? ?2|(apartment|apt|suite|unit)( number)?( (apartment|apt|suite|unit)( number)?)*"),
        Q("city", "City", pat=r"(current )?city|city of residence", need=True),
        Q("province", "Province", pat=r"province|state|(province|state)( or | )(state|province)", need=True),
        Q("postal", "Postal code", pat=r"(zip|postal)( or | )?(zip|postal)? ?code|post ?code", need=True),
        Q("country", "Country", pat=r"(current )?country( of residence)?", need=True),
        Q("linkedin", "LinkedIn link", pat=r"linkedin( profile| link| url| profile (url|link))*", need=True, kind="url"),
        Q("github", "GitHub link", pat=r"github( profile| link| url)*|where can we find samples of your code( url)?", kind="url"),
        Q("portfolio", "Portfolio or website", pat=r"(personal |other )?(website|portfolio)( link| url)*", kind="url"),
    ]),
    ("Work eligibility", "Answer these exactly as they are. Employers rely on them, and a wrong one can cost you an offer.", [
        Q("authorized", "Are you legally allowed to work in Canada now?", YN, need=True),          # matched by WORK_IN
        Q("status", "What is your status in Canada?", ("Canadian citizen", "Permanent resident", "Study permit (can work on or off campus)",
          "Study permit with co-op work permit", "Post-graduation work permit", "Open work permit", "Employer-specific work permit",
          "Other"), need=True),
        Q("permit_expiry", "Permit expiry date", kind="date", when=("status", PERMITS)),
        Q("permit_limits", "Any limits on your work", hint="For example: up to 24 hours a week during term.", when=("status", PERMITS)),
        Q("sponsorship", "Will you now or later need an employer to sponsor a visa or work permit?", YN, need=True,
          pat=r"(will|do) you (now or (in the future|at any point in the future|later) )?(need|require)( visa| immigration| employer)* sponsorship"
              r"( to work in canada| for (an )?employment( visa status)?)?( now or in the future)?"),
        Q("work_countries", "Other countries where you can work without a sponsor",
          hint="For example: Ireland, India. Leave empty if none. For jobs in any other country, ApplyMate asks you."),
        Q("adult", "Are you 18 or older?", YN, need=True, pat=r"are you (at least 18( years (old|of age))?|(18|eighteen)( years (old|of age))? or older|over (the age of )?18)"),
    ]),
    ("Availability and pay", "", [
        Q("start_date", "Earliest start date", need=True, kind="date", pat=r"(what is your )?(earliest|ideal|available|preferred|desired) start date|date available( for hire| to start)?|when (can|could) you start"),
        Q("term_lengths", "Co-op or internship lengths you accept", hint="For example: 4, 8 or 12 months", need=True, when=STUDENT),
        Q("notice", "Notice period", need=True, hint="For example: none, or 2 weeks"),
        Q("pay_hour", "Pay you expect per hour (CAD)", need=True, kind="number"),
        Q("pay_year", "Pay you expect per year (CAD)", need=True, kind="number"),
        Q("full_time", "Can you work full time (35-40 hours a week)?", YN, need=True),
        Q("shifts", "Can you work evenings, weekends or rotating shifts?", ("Yes", "No", "Sometimes"), need=True),
        Q("days", "Days and times you can work", hint="For example: any day, or weekdays after 4 pm"),
        Q("hours_week", "Hours a week you want", kind="number", pat=r"(desired |preferred )?hours (per|a) week"),
        Q("lift", "Can you lift up to 23 kg (50 lb)?", YN, hint="Asked for trades, warehouse, retail and care jobs."),
        Q("overtime", "Can you work overtime when needed?", YN),
        Q("relocate", "Would you relocate for a job in Canada?", ("Yes", "No", "Only some cities"), need=True),
        Q("relocate_where", "Cities you would move to", hint="Leave empty for anywhere", when=("relocate", ("Yes", "Only some cities"))),
        Q("onsite", "Can you work on site or hybrid?", YN, need=True),
        Q("travel", "How much travel is fine?", ("None", "Up to 25%", "Up to 50%", "Any amount"), need=True),
        Q("licence", "Driver's licence", ("None", "G1 / learner", "G2 / intermediate", "Full (G / Class 5)"), need=True),
        Q("car", "Do you have reliable access to a car?", YN),
    ]),
    ("Education", "", [
        Q("education_level", "Highest education you finished", LEVELS, pat=r"(what is (your|the) )?highest (level of )?(education|degree)( level)?( (you have )?(completed|obtained|attained|achieved|received))?|(education|degree) level|level of education"),
        Q("enrolled", "Are you a student now?", YN, need=True, pat=r"are you (currently )?(a student|enrolled|attending)(( in| at)? (a |an )?(university|college|post-?secondary( institution)?)( in canada)?)?"),
        Q("school", "School", pat=r"(school|university|college|institution)( (or|and) (school|university|college|institution))?( name)?", need=True, when=("education_level", STUDIED)),
        Q("form_schools", "Schools to list on application forms", (ONE_SCHOOL, "All my schools"), hint="Your resume still shows all of them.", when=("education_level", STUDIED)),
        Q("degree", "Degree or program", pat=r"degree|program( of study)?|field of study|discipline|major", need=True, when=("education_level", STUDIED)),
        Q("program_start", "Program start month and year", hint="For example: September 2025"),
        Q("graduation", "Graduation month and year", hint="For example: December 2027. If you already finished, when you did.", need=True, when=("education_level", STUDIED),
          pat=r"(what is your )?(expected|anticipated)? ?graduation (date|month and year)|when (do|will) you (expect to )?graduate"),
        Q("gpa", "GPA", pat=r"(cumulative |current )?gpa|grade point average"),
        Q("coop", "Is a co-op or internship part of your program?", YN, need=True, when=STUDENT),
        Q("returning", "Will you go back to school after the work term?", YN, need=True, when=STUDENT),
    ]),
    ("Licences and references", "Fill in what your field asks for: nursing, trades, driving, teaching, security and others. Leave the rest empty.", [
        Q("prof_licence", "Professional licence, ticket or registration", hint="For example: RN, Red Seal 309A, Security guard licence",
          pat=r"(professional )?(licen[cs]e|registration|certification)( (name|type))?"),
        Q("prof_number", "Its number", pat=r"(professional )?(licen[cs]e|registration|certificate) (number|no)"),
        Q("prof_body", "Who issued it", hint="For example: College of Nurses of Ontario", pat=r"issuing (body|authority|organi[sz]ation)|(licen[cs]e )?issued by"),
        Q("prof_expiry", "Its expiry date", kind="date", pat=r"(licen[cs]e|registration|certificate|certification) (expiry|expiration)( date)?"),
        Q("reference1", "First reference", hint="Name, job title, company, phone and email. Ask them first."),
        Q("reference2", "Second reference", hint="Name, job title, company, phone and email"),
        Q("leaving", "Why you left, or want to leave, your last job", pat=r"reason for leaving( (your )?(last|current|previous|present) (job|position|employer))?"),
    ]),
    ("Background", "", [
        Q("clearance", "Government of Canada security clearance", ("None", "Reliability status", "Secret", "Top Secret"), need=True),
        Q("clearance_ok", "Would you go through security screening?", YN, need=True),
        Q("background_ok", "Do you agree to a background check?", YN, need=True, pat=r"(do you (agree|consent)|are you willing) to (undergo |complete )?a (criminal )?background (check|verification)"),
        Q("convicted", "Do you have a criminal conviction without a pardon?", YN, need=True, pat=r"have you (ever )?been convicted of (a|any) (crime|criminal offen[cs]e)( for which (you have not been granted )?a pardon.*)?"),
        Q("worked_for", "Companies you have worked for before", hint="All of them, separated by commas, or None if this is your first job. Used for “have you worked here before?”", need=True),
        Q("relatives", "Companies where a relative works", hint="Leave empty if none"),
        Q("contact_employer", "May employers contact your current or last employer?", YN, need=True, pat=r"may we contact your (current|present|last|previous) employer"),
        Q("noncompete", "Are you bound by a non-compete or similar agreement?", YN, need=True, pat=r"are you (currently )?(bound by|subject to|party to) (a|any) (non-?compete|non-?competition|restrictive covenant)[a-z ,/-]*"),
        Q("accommodation", "Interview accommodation you need", hint="Leave empty if none. It's only sent when a form asks."),
    ]),
    ("Languages and other", "", [
        Q("english", "English", ("Basic", "Intermediate", "Fluent", "Native"), need=True),
        Q("french", "French", ("None", "Basic", "Intermediate", "Fluent", "Native"), need=True),
        Q("other_languages", "Other languages you speak", pat=r"(other|additional) languages( spoken)?|(what )?languages( do you)? (spoken|speak)"),
        Q("source", "How did you hear about us?", pat=r"how did you (first )?(hear|learn|find out) about (us|this (job|role|position|opportunity|opening)|[a-z ]{2,30})", need=True),
        Q("texts", "Can employers text you?", YN, need=True),
        Q("future_jobs", "Can employers keep your details for future jobs?", YN, need=True),
        Q("privacy", "Do you accept employers' privacy notices when a form requires it?", YN, need=True,
          hint="Forms can't be sent without this. You can read each notice on the employer's page."),
    ]),
    ("Diversity questions", "Optional. Left as “Prefer not to say” unless you choose to answer, and never sent to Claude.", [
        Q("gender", "Gender", (DECLINE, "Man", "Woman", "Non-binary"), pat=r"(what is your )?gender( identity)?"),
        Q("pronouns", "Pronouns", (DECLINE, "He/him", "She/her", "They/them"), pat=r"(please share your )?(gender )?pronouns"),
        Q("race", "Race or ethnicity", (DECLINE, "Arab", "Black", "Chinese", "Filipino", "Indigenous", "Japanese", "Korean", "Latin American",
          "South Asian", "Southeast Asian", "West Asian", "White", "Mixed"), pat=r"(what is your )?(race|ethnicity)( (and|or) (race|ethnicity))?|race ethnicity"),
        Q("indigenous", "Do you identify as Indigenous?", (DECLINE, *YN), pat=r"do you (self-?)?identify as (an )?(indigenous|aboriginal)( person)?( .*)?"),
        Q("disability", "Do you identify as a person with a disability?", (DECLINE, *YN), pat=r"do you (self-?)?identify as a person with a disabilit(y|ies)( .*)?|disability( status)?"),
        Q("veteran", "Veteran", (DECLINE, *YN), pat=r"veteran( status)?"),
    ]),
]
ALL = {q["key"]: q for _t, _h, qs in GROUPS for q in qs}
DIVERSITY = {q["key"] for q in GROUPS[-1][2]}


# "Are you authorized to work in the United States?" is only answered for the country it names.
WORK_IN = re.compile(r"are you (?:currently )?(?:legally )?(?:authori[sz]ed|entitled|eligible|allowed|permitted) to (?:legally |lawfully )?work(?: legally| lawfully)? in (?:the )?(.+)")
_THIS_COUNTRY = re.compile(r"country (of the position you applied for|(in which|where) (this|the) (job|role|position) is (located|based))|country (in which|where) you are applying")
# Answers that are only true in one country.
_LOCAL = ("authorized", "status", "permit_expiry", "permit_limits", "sponsorship", "clearance", "pay_hour", "pay_year", "relocate", "relocate_where")
_LOCAL_RX = re.compile(r"sponsor|visa|permit|authori[sz]|entitled|eligib|allowed to work|legally|citizen|resident|clearance|salary|compensation|\bpay\b|wage|relocat", re.I)


def home_country(a: dict) -> str:
    from ..world import country_name
    return country_name(a.get("country")) or "Canada"


def for_country(data: dict, country: str | None) -> dict:
    """The saved answers that are true for a job in `country`. Permission to work, sponsorship and pay belong to one country,
    so for a job anywhere else (or somewhere unknown) they are left out and the person is asked."""
    from ..world import country_name
    a, home = data["answers"], home_country(data["answers"])
    keep = lambda e: not _LOCAL_RX.search(str(e.get("q") or "")) or (e.get("country") or home) == country
    out = {**data, "country": country, "extra": [e for e in data.get("extra") or [] if keep(e)]}
    if country != home:
        out["answers"] = {k: v for k, v in a.items() if k not in _LOCAL}
        if country and country in {country_name(x.strip()) for x in str(a.get("work_countries") or "").split(",")}:
            out["answers"].update(authorized="Yes", sponsorship="No")
    return out


def groups_for(country: str) -> list[tuple[str, str, list[dict]]]:
    """The questions, worded for the country the person lives in."""
    if country == "Canada":
        return GROUPS
    from ..world import CURRENCY
    the = "the " + country if country in ("United States", "United Kingdom", "Netherlands", "Philippines", "United Arab Emirates") else country
    word = lambda t: t.replace("Government of Canada", "Government").replace("in Canada", f"in {the}").replace("(CAD)", f"({CURRENCY.get(country, 'USD')})") if t else t
    return [(title, help_, [{**q, "label": word(q["label"])} for q in qs]) for title, help_, qs in GROUPS]


def remember(data: dict, question: str, answer: str, country: str | None) -> None:
    """Keep an answer. One about permission to work or pay is kept for the job's country only."""
    local = country if country and _LOCAL_RX.search(question) else None
    data["extra"] = [e for e in data["extra"] if e["q"] != question or e.get("country") != local] + [
        {"q": question, "a": answer, **({"country": local} if local else {})}]


def applies(q: dict, a: dict) -> bool:
    """Does this question concern this person? A permit date doesn't for a citizen, nor a work term for someone not studying."""
    return not q["when"] or str(a.get(q["when"][0]) or "") in q["when"][1]


PERSONAL = re.compile(r"\b(gender|sex|pronouns?|race|racial|ethnic\w*|indigenous|aboriginal|first nations|disabilit\w+|veteran|"
                      r"sexual|lgbt\w*|2slgbt\w*|visible minority|transgender|religio\w+|marital)\b", re.I)
# only a saved answer may decide these, never a guess from the resume
STRICT = re.compile(r"\b(sponsor\w*|visa|permit|authori[sz]\w*|entitled|eligib\w*|citizen\w*|resident|criminal|convict\w*|clearance|"
                    r"background check|years of age|18|19|licen[cs]e|relocat\w*|salary|compensation|pay|wage|relative|related to|"
                    r"family member|non-?compete|consent|agree|acknowledge|certify|confirm|previously (employed|worked)|ever worked)\b", re.I)


def blank() -> dict:
    return {"answers": {}, "extra": [], "pending": [], "auto_submit": False}


def load(p: Profile) -> dict:
    f = p.path("answers.yaml")
    return {**blank(), **((load_yaml(f) if f.exists() else None) or {})}


def save(p: Profile, data: dict) -> None:
    f = p.path("answers.yaml")
    if not f.exists():
        os.close(os.open(f, os.O_CREAT | os.O_WRONLY, 0o600))
    dump_yaml(data, f)
    f.chmod(0o600)


def _lives_in(contact: dict) -> str | None:
    from ..classify import parse_location
    place = ", ".join(str(contact[k]) for k in ("city", "province", "country") if contact.get(k))
    return parse_location(place).country if place else None


def suggestions(master: dict) -> dict:
    """What the resume already says. Shown in the form for the person to confirm, never the legal questions."""
    c = master.get("contact") or {}
    name = str(c.get("name") or "").split()
    edu = (master.get("education") or [{}])[0] or {}
    out = {"first_name": name[0] if name else "", "last_name": " ".join(name[1:]), "country": _lives_in(c),
           "source": "Company website", "phone_type": "Mobile", "degree": edu.get("title") or edu.get("credential"),
           "school": edu.get("school") or edu.get("company"), "gpa": edu.get("gpa"), "graduation": edu.get("end"),
           "worked_for": ", ".join(str(e["company"]) for e in master.get("experience") or [] if e.get("company"))}
    out.update({k: c.get(k) for k in ("email", "phone", "city", "province", "linkedin", "github", "portfolio")})
    if norm(out["graduation"]) in ("present", "current", "now"):
        out["graduation"] = None
    for k in ("linkedin", "github", "portfolio"):
        if out[k] and "//" not in str(out[k]):
            out[k] = f"https://{out[k]}"
    return {k: str(v) for k, v in out.items() if v}


def missing(data: dict) -> list[str]:
    a = data["answers"]
    out = [q["label"] for q in ALL.values() if q["need"] and applies(q, a) and not str(a.get(q["key"]) or "").strip()]
    return out + ([] if data.get("auto_submit") else ["Your permission to submit applications"])


def tidy(label: str) -> str:
    t = re.sub(r"[*✱]|\((required|optional)\)", " ", str(label or ""), flags=re.I)
    return re.sub(r"\s+", " ", t).strip()


def _plain(label: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s-]|_", " ", tidy(label).lower().replace("’", "'").replace("'", ""))).strip()


def pick(options: list[str], value: str) -> str | None:
    """The option that means `value`, or None."""
    v = _plain(value)
    rows = [(o, _plain(o)) for o in options]
    if value == DECLINE:
        return next((o for o, n in rows if re.search(r"prefer not|decline|(don ?t|do not) (wish|want)|not to (say|answer|disclose|self)", n)), None)
    for test in (lambda n: n == v, lambda n: v in ("yes", "no") and re.match(rf"{v}\b", n),
                 lambda n: len(v) > 3 and (n.startswith(v + " ") or v.startswith(n + " ") and len(n) > 3)):
        hit = [o for o, n in rows if test(n)]
        if len(hit) == 1:
            return hit[0]
    words = lambda t: {w for w in t.split() if w not in ("of", "the", "at")}
    hit = [o for o, n in rows if len(words(v)) > 1 and words(n) == words(v)]          # "Windsor, University of"
    if len(hit) == 1:
        return hit[0]
    return None


def degree_level(options: list[str], degree: str) -> str | None:
    """Menus list levels ("Master Degree"), not programs ("Master of Applied Computing")."""
    d = _plain(degree)
    level = next((lv for lv, rx in (("doctor", r"ph ?d|doctor"), ("master", r"master|m ?sc|m ?eng|mba|m ?tech"), ("bachelor", r"bachelor|b ?sc|b ?tech|b ?eng|ba|honours"),
                                    ("associate", r"associate"), ("diploma", r"diploma"), ("certificate", r"certificate")) if re.match(rf"({rx})", d)), None)
    if not level:
        return None
    rows = [(o, _plain(o)) for o in options if level in _plain(o)]
    plain = [o for o, n in rows if re.fullmatch(rf"{level}('?s)?( ?s)?( degree)?", n)]
    return plain[0] if plain else rows[0][0] if len(rows) == 1 else None


def direct(q: dict, data: dict) -> str | None:
    """Answer from the saved answers alone. q = {label, options, kind}."""
    a, label = data["answers"], _plain(q["label"])
    for e in data.get("extra") or []:                          # answered before, word for word
        if _plain(e.get("q")) in (label, _plain(tidy(q["label"])[:600])) and str(e.get("a") or "").strip():
            v = str(e["a"])
            return (pick(q["options"], v) if q["options"] else v)
    asked = WORK_IN.fullmatch(label)
    if asked:
        from ..world import country_name
        here = data.get("country") or home_country(a)
        if not (country_name(asked.group(1)) == here or _THIS_COUNTRY.fullmatch(asked.group(1))) or not a.get("authorized"):
            return None
        return pick(q["options"], a["authorized"]) if q["options"] else a["authorized"]
    if label in ("name", "full name", "your name", "full legal name", "legal name"):
        return f"{a.get('first_name', '')} {a.get('last_name', '')}".strip() or None
    if re.fullmatch(r"(current |your )?location( city)?", label) and not q["options"]:
        place = [a.get("city"), a.get("province"), a.get("country")]
        return ", ".join(str(x) for x in place) if all(place) else None
    if "canada" in label and data.get("country", "Canada") != "Canada" and _LOCAL_RX.search(label):
        return None
    for key, d in ALL.items():
        if d["pat"] and re.fullmatch(d["pat"], label):
            v = str(a.get(key) or "").strip() if applies(d, a) else ""
            if not v and key in DIVERSITY:
                v = DECLINE
            if not v:
                return None
            if q["options"]:
                return pick(q["options"], v) or (degree_level(q["options"], v) if key == "education_level" else None)
            return None if v == DECLINE else v
    return None


def ask_later(data: dict, q: dict, company: str, country: str | None = None) -> None:
    """Put a question nobody has answered on the profile page, once."""
    label = tidy(q["label"])
    if label and not any(_plain(x["q"]) == _plain(label) for x in data["pending"]):
        data["pending"].append({"q": label[:600], "options": q["options"] if len(q.get("options") or []) <= 40 else [], "company": company,
                                **({"country": country} if country and _LOCAL_RX.search(label) else {})})
        data["pending"] = data["pending"][-60:]


def for_claude(data: dict) -> dict:
    """Saved answers Claude may use: no diversity answers and no contact details."""
    skip = DIVERSITY | {"email", "phone", "address", "address2", "postal", "prof_number", "reference1", "reference2"}
    skip |= {k for k, d in ALL.items() if not applies(d, data["answers"])}
    out = {k: v for k, v in data["answers"].items() if k not in skip and str(v or "").strip()}
    out.update({f"extra{i}": f"{e['q']} -> {e['a']}" for i, e in enumerate(data.get("extra") or [])
                if e.get("a") and not PERSONAL.search(e["q"])})
    return out


def same_company(names: str, company: str) -> bool:
    c = norm(company)
    return any(n and (n in c or c in n) for n in (norm(x) for x in str(names or "").split(",")))

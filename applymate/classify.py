"""Classification of a raw posting: location, work mode, job type, seniority, field, term,
pay, required credentials, years of experience, requirement flags and grad eligibility.

ATS-provided fields are used first; title and body text are the fallback.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field as dc_field
from datetime import timedelta

from .models import RawJob
from .world import CURRENCY, country_name, find_city, read_place
from .util import contains_phrase, html_to_markdown, norm, original_date, parse_date, parse_timestamp, today

# ----------------------------------------------------------------------------- location
PROVINCES = {
    "ON": ["ontario", "on"], "QC": ["quebec", "qc", "que"], "BC": ["british columbia", "bc"],
    "AB": ["alberta", "ab"], "MB": ["manitoba", "mb"], "SK": ["saskatchewan", "sk"],
    "NS": ["nova scotia", "ns"], "NB": ["new brunswick", "nb"],
    "NL": ["newfoundland and labrador", "newfoundland", "nl"], "PE": ["prince edward island", "pei", "pe"],
    "YT": ["yukon", "yt"], "NT": ["northwest territories", "nt"], "NU": ["nunavut", "nu"],
}
PROV_LOOKUP = {alias: code for code, aliases in PROVINCES.items() for alias in aliases}
PROV_NAMES = {"ON": "Ontario", "QC": "Quebec", "BC": "British Columbia", "AB": "Alberta",
              "MB": "Manitoba", "SK": "Saskatchewan", "NS": "Nova Scotia", "NB": "New Brunswick",
              "NL": "Newfoundland and Labrador", "PE": "Prince Edward Island", "YT": "Yukon",
              "NT": "Northwest Territories", "NU": "Nunavut"}

CITIES = {
    "toronto": "ON", "ottawa": "ON", "mississauga": "ON", "brampton": "ON", "markham": "ON",
    "vaughan": "ON", "oakville": "ON", "richmond hill": "ON", "kitchener": "ON",
    "waterloo": "ON", "cambridge": "ON", "guelph": "ON", "hamilton": "ON", "burlington": "ON",
    "london": "ON", "windsor": "ON", "sarnia": "ON", "chatham": "ON", "leamington": "ON",
    "lasalle": "ON", "tecumseh": "ON", "amherstburg": "ON", "kingsville": "ON", "essex": "ON",
    "lakeshore": "ON", "oshawa": "ON", "whitby": "ON", "ajax": "ON", "pickering": "ON",
    "kingston": "ON", "peterborough": "ON", "barrie": "ON", "sudbury": "ON",
    "greater sudbury": "ON", "thunder bay": "ON", "sault ste marie": "ON", "north bay": "ON",
    "st catharines": "ON", "niagara falls": "ON", "welland": "ON", "belleville": "ON",
    "cornwall": "ON", "brantford": "ON", "woodstock": "ON", "stratford": "ON",
    "orangeville": "ON", "milton": "ON", "newmarket": "ON", "aurora": "ON", "concord": "ON",
    "etobicoke": "ON", "scarborough": "ON", "north york": "ON", "kanata": "ON", "nepean": "ON",
    "alliston": "ON", "ingersoll": "ON", "oakville assembly": "ON", "bowmanville": "ON",
    "kincardine": "ON", "tiverton": "ON", "pickering nuclear": "ON",
    "montreal": "QC", "laval": "QC", "quebec city": "QC", "gatineau": "QC", "longueuil": "QC",
    "sherbrooke": "QC", "saguenay": "QC", "levis": "QC", "trois rivieres": "QC",
    "boucherville": "QC", "saint laurent": "QC", "dorval": "QC", "mirabel": "QC",
    "vancouver": "BC", "burnaby": "BC", "surrey": "BC", "richmond": "BC", "victoria": "BC",
    "kelowna": "BC", "coquitlam": "BC", "langley": "BC", "abbotsford": "BC", "nanaimo": "BC",
    "kamloops": "BC", "prince george": "BC", "north vancouver": "BC", "delta": "BC",
    "calgary": "AB", "edmonton": "AB", "red deer": "AB", "lethbridge": "AB",
    "fort mcmurray": "AB", "medicine hat": "AB", "grande prairie": "AB", "airdrie": "AB",
    "winnipeg": "MB", "brandon": "MB", "regina": "SK", "saskatoon": "SK",
    "halifax": "NS", "dartmouth": "NS", "sydney": "NS", "moncton": "NB", "fredericton": "NB",
    "saint john": "NB", "st john s": "NL", "charlottetown": "PE", "whitehorse": "YT",
    "yellowknife": "NT", "iqaluit": "NU",
    "owen sound": "ON", "fort frances": "ON", "timmins": "ON", "orillia": "ON", "collingwood": "ON", "brockville": "ON",
    "cobourg": "ON", "bolton": "ON", "stouffville": "ON", "georgetown": "ON", "st thomas": "ON", "ancaster": "ON",
    "stoney creek": "ON", "grimsby": "ON", "caledon": "ON", "bradford": "ON", "innisfil": "ON", "midland": "ON",
    "huntsville": "ON", "pembroke": "ON", "petawawa": "ON", "kenora": "ON", "dryden": "ON", "tillsonburg": "ON",
    "brossard": "QC", "kirkland": "QC", "pointe claire": "QC", "terrebonne": "QC", "repentigny": "QC", "drummondville": "QC",
    "granby": "QC", "blainville": "QC", "chicoutimi": "QC", "rimouski": "QC", "saint jerome": "QC", "vaudreuil dorion": "QC",
    "saint hyacinthe": "QC", "shawinigan": "QC", "sept iles": "QC", "val d or": "QC", "rouyn noranda": "QC", "sorel tracy": "QC",
    "squamish": "BC", "langford": "BC", "courtenay": "BC", "cranbrook": "BC", "penticton": "BC", "vernon": "BC",
    "chilliwack": "BC", "maple ridge": "BC", "port coquitlam": "BC", "new westminster": "BC", "campbell river": "BC",
    "fort st john": "BC", "dawson creek": "BC", "whistler": "BC", "white rock": "BC", "west vancouver": "BC", "terrace": "BC",
    "sherwood park": "AB", "fort saskatchewan": "AB", "spruce grove": "AB", "st albert": "AB", "leduc": "AB", "okotoks": "AB",
    "cochrane": "AB", "canmore": "AB", "banff": "AB", "camrose": "AB", "lloydminster": "AB", "pincher creek": "AB", "brooks": "AB",
    "estevan": "SK", "kindersley": "SK", "moose jaw": "SK", "prince albert": "SK", "swift current": "SK", "yorkton": "SK",
    "north battleford": "SK", "steinbach": "MB", "winkler": "MB", "portage la prairie": "MB", "thompson": "MB", "selkirk": "MB",
    "antigonish": "NS", "truro": "NS", "new glasgow": "NS", "bridgewater": "NS", "yarmouth": "NS", "bedford": "NS",
    "atholville": "NB", "bathurst": "NB", "miramichi": "NB", "edmundston": "NB", "dieppe": "NB", "riverview": "NB",
    "labrador city": "NL", "corner brook": "NL", "gander": "NL", "mount pearl": "NL", "summerside": "PE",
}
# Other ways the same city is written.
CITY_NAMES = {"ville de quebec": "quebec city", "ville de montreal": "montreal", "saint catharines": "st catharines",
              "saint john s": "st john s", "saint albert": "st albert"}
# Cities that also exist elsewhere: need a province/country hint to count as Canadian.
AMBIGUOUS_CITIES = {"midland", "georgetown", "bradford", "huntsville", "vernon", "thompson", "terrace", "bedford", "truro", "yarmouth",
                    "bridgewater", "riverview", "brooks", "selkirk", "kirkland", "bathurst", "bolton", "granby", "terrebonne", "london", "windsor", "hamilton", "kingston", "victoria", "richmond",
                    "cambridge", "waterloo", "burlington", "delta", "essex", "sydney",
                    "concord", "aurora", "milton", "stratford", "woodstock", "brampton",
                    "markham", "newmarket", "guelph", "regina", "lakeshore", "chatham",
                    "belleville", "cornwall", "langley", "surrey", "dorval"}
US_STATES = {"al", "ak", "az", "ar", "ca", "co", "ct", "de", "fl", "ga", "hi", "id", "il", "in",
             "ia", "ks", "ky", "la", "me", "md", "ma", "mi", "mn", "ms", "mo", "mt", "ne", "nv",
             "nh", "nj", "ny", "nc", "nd", "oh", "ok", "or", "pa", "ri", "sc", "sd", "tn", "tx",
             "ut", "vt", "va", "wa", "wv", "wi", "wy", "dc"}
US_STATE_NAMES = {"california", "new york", "texas", "washington", "massachusetts", "illinois",
                  "michigan", "ohio", "florida", "georgia", "colorado", "pennsylvania",
                  "virginia", "north carolina", "new jersey", "arizona", "oregon", "minnesota",
                  "utah", "tennessee", "indiana", "missouri", "wisconsin", "maryland"}
NON_CA_COUNTRIES = {"united states", "usa", "us", "united kingdom", "uk", "england", "india",
                    "germany", "france", "ireland", "mexico", "brazil", "australia", "singapore",
                    "japan", "china", "netherlands", "spain", "poland", "israel", "philippines",
                    "costa rica", "argentina", "colombia", "portugal", "romania", "italy",
                    "sweden", "switzerland", "south africa", "korea", "taiwan", "hong kong",
                    "vietnam", "malaysia", "new zealand", "united arab emirates", "dubai",
                    "egypt", "turkey", "czech republic", "hungary", "belgium", "denmark",
                    "finland", "norway", "austria", "chile", "peru", "pakistan", "indonesia",
                    "thailand", "ukraine", "serbia", "bulgaria", "greece", "luxembourg",
                    "saudi arabia", "qatar", "nigeria", "kenya", "lithuania", "estonia"}
US_MARKERS = {"united states", "united states of america", "usa", "us", "u s", "u s a"}
# California cities seen as a bare "City, CA" (no country) on employer boards.
CALIFORNIA_CITIES = {"san francisco", "south san francisco", "san jose", "santa clara", "san diego",
                     "los angeles", "sunnyvale", "palo alto", "mountain view", "menlo park", "irvine",
                     "oakland", "sacramento", "san mateo", "redwood city", "cupertino", "fremont",
                     "burlingame", "pleasanton", "santa monica", "culver city", "santa barbara",
                     "carlsbad", "long beach", "pasadena", "berkeley", "foster city", "torrance"}
_NOT_A_PLACE = {"", "remote", "hybrid", "on site", "onsite", "virtual", "anywhere", "work from home"}


@dataclass
class Location:
    city: str | None = None
    province: str | None = None
    country: str | None = None        # "Canada" / other name / None (unknown)
    remote: bool = False
    raw: str = ""

    def label(self) -> str:
        if self.remote and not self.city:
            return f"Remote - {self.province or self.country or 'Unknown'}"
        parts = [self.city, self.province or (self.country if self.country != "Canada" else None)]
        s = ", ".join(p for p in parts if p)
        if self.remote:
            s = f"{s} (remote)" if s else "Remote"
        return s or (self.country or self.raw or "Unknown")


def _country_from_hint(hint: str | None) -> str | None:
    if not hint:
        return None
    h = norm(hint)
    if h in ("ca", "can", "canada"):
        return "Canada"
    return country_name(hint) or (hint.strip() if h in NON_CA_COUNTRIES or len(h) == 2 else None)


def _ca_is_california(ntoks: list[str], hint_country: str | None) -> bool:
    """'CA' is both Canada's country code and California's postal code. It means California next
    to a US country/state name or a known California city, unless something else in the string
    is clearly Canadian."""
    if "ca" not in ntoks:
        return False
    # Ontario, California: "Ontario, CA, US"
    ontario_ca = ntoks[:2] == ["ontario", "ca"]
    for i, t in enumerate(ntoks):
        if t in ("canada", "can") or t.endswith(" canada"):
            return False
        if t in PROV_LOOKUP and not (ontario_ca and i == 0):
            return False
        if t in CITIES and t not in AMBIGUOUS_CITIES:
            return False
    if any(t in CALIFORNIA_CITIES for t in ntoks):
        return True
    us = {t for t in ntoks if t in US_MARKERS or t in US_STATE_NAMES}
    # "Remote (US, CA)" names two countries, so a place name is needed as well
    if us and any(t not in us and t != "ca" and t not in _NOT_A_PLACE for t in ntoks):
        return True
    return norm(hint_country or "") in US_MARKERS


_STORE_CODE = re.compile(r"^\s*\(CAN\)\s+([A-Z]{2})\s+(.+?)\s+\d{4,5}\b")        # "(CAN) BC VICTORIA 03109 WM SUPERCENTER"
_LONGEST_FIRST = sorted([*CITIES, *CITY_NAMES], key=len, reverse=True)
_PROVINCE_WORDS = {a: c for a, c in PROV_LOOKUP.items() if len(a) > 3}


def nice_city(name: str) -> str:
    name = CITY_NAMES.get(name, name)
    return re.sub(r"\b(St|Ste) ", r"\1. ", name.title()).replace("John S", "John's")


def parse_location(raw: str, country_hint: str | None = None) -> Location:
    m = _STORE_CODE.match(raw or "")
    if m and m.group(1).lower() in PROV_LOOKUP:
        town = norm(m.group(2))
        return Location(city=nice_city(town), province=PROV_LOOKUP[m.group(1).lower()], country="Canada", raw=raw)
    bare = {"sainte marie": "QC", "georgetown": "ON"}.get(re.sub(r"[\s-]+", " ", norm(raw)))      # alone, only Canadian boards write them so
    if bare and _country_from_hint(country_hint) in (None, "Canada"):
        return Location(city=raw.strip(), province=bare, country="Canada", raw=raw)
    if centre := re.fullmatch(r"(.+?)\s+(?:BULK )?DC\s*-\s*\d+", raw or ""):                   # "VAUGHAN DC - 7275" is a distribution centre
        found = parse_location(centre.group(1).title(), country_hint)
        found.raw = raw
        return found
    loc = _parse_location(raw, country_hint)
    city, state, country = read_place(raw, country_hint)
    if loc.country == "Canada" and _country_from_hint(country_hint) != "Canada":
        town = re.search(r"([^,/|;()]+),\s*CA\b(?!\s*,\s*CA)", raw or "")                  # "Hawthorne, CA" is in California, "Kitimat, CA" isn't
        name = norm(town.group(1)) if town else ""
        if name and name != "unavailable" and not country_name(town.group(1).strip()) and name not in CITIES and name not in PROV_LOOKUP and name not in _NOT_A_PLACE and loc.province is None \
                and "canada" not in norm(raw) and not find_city([name], "Canada"):
            return Location(city=city or town.group(1).strip(), province="CA", country="United States", remote=loc.remote, raw=raw)
        if country not in (None, "Canada") and re.match(r"[A-Z]{2}\s*[-–]\s*[A-Z][a-z]", raw or "") and city and country_name(raw[:2]) == country and not _says_canada(re.sub(r"^\w\w", "", raw)):
            return Location(city=city, province=state, country=country, remote=loc.remote, raw=raw)       # "NL-Amsterdam"
    if loc.country == "Canada" and country not in (None, "Canada") and not _says_canada(raw) and (
            state not in (None, "CA") or _country_from_hint(country_hint) == country and city or _names_country(raw, country)):
        loc.country = country                              # "Vancouver, WA", "Halifax, England"
    if loc.country != "Canada" and country != "Canada":
        return Location(city=city, province=state, country=country or loc.country, remote=loc.remote, raw=raw or "")
    if loc.country == "Canada" and not (loc.city and loc.province):
        # written without commas: "Mississauga Ontario Canada", "COURTENAY STORE - 7177"
        s = f" {norm(raw)} "
        said = loc.province or next((c for a, c in _PROVINCE_WORDS.items() if f" {a} " in s), None)
        if not loc.city:
            for name in _LONGEST_FIRST:
                prov = CITIES[CITY_NAMES.get(name, name)]
                if f" {name} " in s and (said == prov or not said and name not in AMBIGUOUS_CITIES):
                    loc.city, said = nice_city(name), prov
                    break
        loc.province = said
    return loc


def _says_canada(raw: str) -> bool:
    parts = [t.strip() for t in re.split(r"[,/|;()\-–]+", raw or "")]
    return any(norm(t) in ("canada", "can") or t == "CA" or norm(t).endswith(" canada") or norm(t) in PROV_LOOKUP and (len(norm(t)) > 2 or t.isupper())
               for t in parts)


def _names_country(raw: str, country: str) -> bool:
    return any(country_name(t, codes=False) == country for t in re.split(r"[,/|;()\-–]+", raw or "") if t.strip())


def split_places(raw: str) -> list[str]:
    """"San Francisco, CA; Toronto, Canada" names two places."""
    return [x.strip() for x in re.split(r"\s*;\s*|\s+/\s+|\s+\|\s+|\s+(?:or|OR|Or)\s+", raw or "") if x.strip()]


def _parse_location(raw: str, country_hint: str | None = None) -> Location:
    loc = Location(raw=raw or "")
    s = norm(raw)
    hint_country = _country_from_hint(country_hint)
    if re.search(r"\b(remote|work from home|telecommut|virtual|anywhere)\b", s):
        loc.remote = True
    tokens = [t.strip() for t in re.split(r"[,/|;()\-–]+", raw or "") if t.strip()]
    ntoks = [norm(t) for t in tokens]
    if _ca_is_california(ntoks, hint_country):
        loc.country = "United States"
        return loc
    for t in ntoks:
        if t in ("canada", "ca", "can") or t.endswith(" canada"):
            loc.country = "Canada"
        elif t in NON_CA_COUNTRIES or t in US_STATE_NAMES:
            loc.country = loc.country or ("United States" if t in US_STATE_NAMES or t in
                                          ("us", "usa", "united states") else t.title())
    for t in ntoks:
        if t in PROV_LOOKUP and (len(t) > 2 or loc.country == "Canada" or len(ntoks) > 1):
            # 2-letter codes only count next to a city or explicit country
            code = PROV_LOOKUP[t]
            if len(t) == 2 and t in US_STATES and loc.country not in (None, "Canada"):
                continue
            loc.province = code
            loc.country = "Canada"
    for t in ntoks:
        t2 = re.sub(r"^(greater|downtown|city of)\s+", "", t)
        t2 = re.sub(r"\s+(area|region|metro|gta)$", "", t2)
        if t2 in CITIES:
            prov = CITIES[t2]
            ambiguous = t2 in AMBIGUOUS_CITIES
            if ambiguous and loc.province is None and loc.country != "Canada" and hint_country != "Canada":
                continue
            if loc.province and loc.province != prov and not ambiguous:
                pass
            loc.city = nice_city(t2)
            loc.province = loc.province or prov
            loc.country = loc.country or "Canada"
            break
    if loc.country is None:
        # US "City, ST" pattern
        if len(ntoks) >= 2 and ntoks[-1] in US_STATES:
            loc.country = "United States"
        elif hint_country:
            loc.country = hint_country
        elif re.search(r"\bgta\b|greater toronto", s):
            loc.city, loc.province, loc.country = "Toronto", "ON", "Canada"
    if loc.city is None and loc.province is None and loc.country is None and hint_country:
        loc.country = hint_country
    return loc


def is_canada(loc: Location) -> bool:
    return loc.country == "Canada"


# ----------------------------------------------------------------------------- job type
JOB_TYPE_ORDER = ["co-op", "internship", "new-grad", "seasonal", "temporary", "contract",
                  "casual", "part-time", "full-time"]

ATS_TYPE_MAP = [
    (r"co-?op|work term", "co-op"), (r"intern", "internship"),
    (r"new grad|graduate program|campus", "new-grad"), (r"seasonal", "seasonal"),
    (r"temp", "temporary"), (r"contract|fixed[- ]term|contractor|freelance", "contract"),
    (r"casual|on[- ]call|relief|per diem", "casual"), (r"part", "part-time"),
    (r"full|permanent|regular", "full-time"),
]
TITLE_TYPE = [
    (r"\bco-?op\b|\bco op\b|\bwork term\b|\bstagiaire\b", "co-op"),
    (r"\bintern(ship)?\b|\bsummer student\b|\bstudent (analyst|assistant|developer|engineer)\b", "internship"),
    (r"\bnew grad(uate)?s?\b|\bgraduate (program|programme|rotational|trainee)\b|\brecent graduate\b|\bearly career program\b|\bcampus hire\b|\bgraduate analyst\b", "new-grad"),
    (r"\bseasonal\b|\bsummer (job|staff|worker)\b|\bholiday (help|associate)\b", "seasonal"),
    (r"\btemporary\b|\btemp\b|\bmat(ernity)? leave\b|\bparental leave\b|\bleave coverage\b", "temporary"),
    (r"\bcontract(or)?\b|\bfixed[- ]term\b|\bterm position\b", "contract"),
    (r"\bcasual\b|\bon[- ]call\b|\brelief\b", "casual"),
    (r"\bpart[- ]time\b|\bp/?t\b", "part-time"),
    (r"\bfull[- ]time\b|\bf/?t\b|\bpermanent\b", "full-time"),
]
BODY_TYPE = [
    (r"\b(this|the) (is a |position is a )?co-?op\b|\bco-?op (work )?term\b|\bco-?op students?\b|\bwork[- ]integrated learning\b", "co-op"),
    (r"\b(this|the) (is an? )?internship\b|\binternship (program|position|opportunity)\b|\bsummer internship\b", "internship"),
    (r"\bnew grad(uate)? (program|role|position|opportunit)|\brecent graduates?\b.*\b(program|role)\b", "new-grad"),
    (r"\bseasonal (position|role|employment|opportunit)", "seasonal"),
    (r"\btemporary (full[- ]time |part[- ]time )?(position|role|assignment|opportunit)|\bmaternity leave\b|\bparental leave (coverage|replacement)\b", "temporary"),
    (r"\b(\d+|twelve|six|eighteen)[- ]month (contract|term)\b|\bcontract (position|role|opportunit|assignment)\b|\bfixed[- ]term (contract|position)\b", "contract"),
    (r"\bcasual (position|role|basis)\b|\bon[- ]call basis\b", "casual"),
    (r"\bpart[- ]time (position|role|hours|basis|opportunit)\b", "part-time"),
    (r"\bfull[- ]time (position|role|permanent|opportunit)|\bpermanent full[- ]time\b", "full-time"),
]


SENIOR_TITLE = re.compile(r"\b(senior|sr|staff|principal|lead|manager|director|head of|vice president|vp|supervisor|intermediate|architect)\b", re.I)
# "Data Analyst Student", "Summer 2027 Student - ...", "Stage en ..."; not "Student Life Coordinator"
STUDENT_TITLE = re.compile(
    r"\bstudents?\b(?!\s+(?:life|services?|success|affairs|accounts?|accountability|recruit\w*|experience|engagement|support|"
    r"coordinator|advis\w+|housing|wellness|learning|records|loans?|transportation|programs?|awards?|centre|center)\b)"
    r"|\bstage (?:en|d['’]|de|été|hiver|automne)|\bétudiante?s?\b", re.I)
TERM_TITLE = re.compile(r"\b(summer|fall|winter|spring|été|hiver|automne)\s+20\d\d\b|\b20\d\d\b.{0,40}\bsummer\b", re.I)
# co-op students the person would lead, or an internship they must already have finished
NOT_THIS_JOB = re.compile(r"mentor|supervis|overs(?:ee|ight)|coordinat|manag|leadership|\blead\b|train(?:ing)?\b.{0,20}$|guid(?:e|ance)|"
                          r"accredited|complet|graduate of|dietetic|\bprior\b|previous", re.I)


def student_body(low: str) -> str | None:
    """The body says that this job itself is a co-op or internship."""
    for rx, label in BODY_TYPE[:2]:
        for m in re.finditer(rx, low):
            if not NOT_THIS_JOB.search(low[max(0, m.start() - 75):m.start()]):
                return label
    return None


def classify_job_type(title: str, ats_hint: str | None, body: str) -> str:
    t = (title or "").lower()
    for rx, label in TITLE_TYPE[:6]:  # strong title signals first (co-op ... contract)
        if re.search(rx, t):
            return label
    senior = bool(SENIOR_TITLE.search(t))
    if not senior and (STUDENT_TITLE.search(t) or TERM_TITLE.search(t)) and not re.search(r"part", ats_hint or "", re.I):
        return "internship"
    if senior and re.search(r"co-?op|intern|work term", ats_hint or "", re.I):
        ats_hint = None                            # no employer hires a senior or staff co-op
    if ats_hint:
        h = ats_hint.lower()
        for rx, label in ATS_TYPE_MAP:
            if re.search(rx, h):
                if label in ("full-time", "part-time"):
                    # check body for stronger student signals
                    student = None if senior else student_body((body or "")[:4000].lower())
                    if student:
                        return student
                return label
    for rx, label in TITLE_TYPE[6:]:
        if re.search(rx, t):
            return label
    low = (body or "")[:6000].lower()
    student = None if senior else student_body(low)
    if student:
        return student
    for rx, label in BODY_TYPE[2:]:
        if re.search(rx, low):
            return label
    return "full-time"


# ----------------------------------------------------------------------------- seniority
SENIORITY_ORDER = ["student", "entry", "junior", "intermediate", "senior", "manager", "director+"]

YOE_RX = re.compile(
    r"(?:minimum\s+(?:of\s+)?|at\s+least\s+|over\s+)?(\d{1,2})(?:\.\d)?\s*\+?\s*(?:(?:-|–|to)\s*(\d{1,2})\s*)?\+?\s*"
    r"(?:years?|yrs?)(?:’|')?\s*(?:of\s+)?(?:[\w/&,-]+\s+){0,6}?(?:experience|exp\b)", re.I)


_YEAR_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10}
_YEAR_WORD_RX = re.compile(r"\b(" + "|".join(_YEAR_WORDS) + r")\b(?:\s*\(\d{1,2}\+?\))?(?=(?:\s+(?:or more|plus|to \w+))?\s+(?:years?|yrs?)\b)", re.I)
YOE_FR_RX = re.compile(r"(\d{1,2})\s*\+?\s*(?:(?:-|–|à)\s*\d{1,2}\s*)?(?:ans|années)\s+(?:ou plus\s+)?(?:d['’]|de\s+)(?:[\w'’]+\s+){0,3}?expérience", re.I)


# Asked for without the word "experience" close by: "5+ years of data or platform engineering", "Minimum 3 years working in...".
YOE_LOOSE_RX = re.compile(
    r"(?:(?P<ask>minimum(?:\s+of)?|min\.?|at\s+least|typically)\s+)?(?<![\d$.])(?P<n>\d{1,2})(?P<more>\s*\+|\s*(?:-|–|to)\s*\d{1,2}\s*\+?)?"
    r"\s*(?:years?|yrs?)(?:\(s\))?['’]?\s*(?:\([^)]{0,20}\)\s*)?(?=(?:of|in|as|working|within|recent|relevant|related|leading|managing|building)\b)", re.I)
_NOT_ASKED_RX = re.compile(r"\b(more than|over|past|last|next|within|for|celebrat\w+|warranty|contract|term|duration|age|old)\s*(?:the\s+)?(?:past\s+|last\s+|next\s+)?$", re.I)


def years_of_experience(body: str) -> float | None:
    vals = []
    body = _YEAR_WORD_RX.sub(lambda m: str(_YEAR_WORDS[m.group(1).lower()]), (body or "").replace("*", ""))
    body = re.sub(r"(\d)\s+(?:or more|plus)\s+(?=years?|yrs?)", r"\1+ ", body, flags=re.I)
    vals += [int(m.group(1)) for m in YOE_FR_RX.finditer(body) if int(m.group(1)) <= 25]
    for m in YOE_RX.finditer(body):
        v = int(m.group(1))
        if 0 <= v <= 25:
            vals.append(v)
    if not vals:
        for line in body.splitlines():
            for m in YOE_LOOSE_RX.finditer(line):
                n = int(m.group("n"))
                if (m.group("ask") or m.group("more")) and 1 <= n <= 20 and not _NOT_ASKED_RX.search(line[:m.start()]):
                    vals.append(n)
                    break                        # "10+ years in IT, including 3+ leading teams" asks for 10
    return float(min(vals)) if vals else None


def classify_seniority(title: str, job_type: str, yoe: float | None, ats_hint: str | None) -> str:
    t = f" {norm(title)} "
    if job_type in ("co-op", "internship"):
        return "student"
    if re.search(r" direct(eur|rice) ", t) and re.search(r" (adjointe?|succursale|magasin|comptes) ", t):       # runs a shop or accounts
        return "manager"
    if re.search(r" (director|vice president|vp|avp|svp|evp|(?<!section )chief|head of|cfo|cto|ceo|cio|(?<!business )partner|executive director"
                 r"|directeur|directrice|vice presidente?) ", t):
        return "director+"
    if re.search(r" (manager|supervisor|superintendent|section chief|gestionnaire|superviseure?|chef d equipe) ", t) \
            and not re.search(r" (account manager|product manager|project manager|case manager|property manager|gestionnaire de (projet|cas|compte|patrimoine)s?)", t):
        return "manager"
    if re.search(r" (senior|sr|staff|principale?|lead|experte?|iii|iv|level 3|specialist ii) ", t):
        return "senior"
    if job_type == "new-grad" or re.search(r" (new grad|graduate|entry level|entry|trainee|apprentice|level 1|i) ", t):
        return "entry"
    if re.search(r" (junior|jr|associate|assistant|coordinator) ", t):
        base = "junior"
    elif re.search(r" (intermediate|intmd|ii|level 2|architect) ", t):
        base = "intermediate"
    else:
        base = None
    if ats_hint:
        h = ats_hint.lower()
        if "entry" in h or "student" in h or "intern" in h:
            return "entry"
        if "mid" in h or "associate" in h:
            return "intermediate"
        if "senior" in h:
            return "senior"
        if "director" in h or "executive" in h:
            return "director+"
    if yoe is not None:
        if yoe <= 1:
            return base or "entry"
        if yoe <= 3:
            return "junior" if base != "intermediate" else base
        if yoe <= 6:
            return "intermediate"
        return "senior"
    return base or "junior"


# ----------------------------------------------------------------------------- field
def classify_field(title: str, body: str, fields: dict, department: str | None = None) -> tuple[str, dict]:
    nt = norm(title)
    nb = norm(body)[:20000]
    nd = norm(department or "")
    scores: dict[str, float] = {}
    for fid, spec in fields.items():
        if fid == "other":
            continue
        s = 0.0
        for p in spec.get("title") or []:
            if contains_phrase(nt, p):
                s += 3 + 0.5 * len(norm(p).split())
            if nd and contains_phrase(nd, p):
                s += 1
        if not s:                                   # a general or French title word: weaker than a precise title
            s = max((2 + 0.25 * len(norm(p).split()) for p in spec.get("also") or [] if contains_phrase(nt, p)), default=0.0)
        body_hits = sum(1 for p in spec.get("body") or [] if contains_phrase(nb, p))
        s += min(body_hits, 6) * 0.6
        if s > 0:
            scores[fid] = round(s, 2)
    if not scores:
        return "other", {}
    best = max(scores, key=scores.get)
    top = dict(sorted(scores.items(), key=lambda kv: -kv[1])[:3])
    if scores[best] < 1.5:  # body-only weak evidence
        return ("other" if scores[best] < 1.2 else best), top
    return best, top


# ----------------------------------------------------------------------------- term (co-op/intern/contract)
MONTH_NAMES = {"january": 1, "jan": 1, "february": 2, "feb": 2, "march": 3, "mar": 3,
               "april": 4, "apr": 4, "may": 5, "june": 6, "jun": 6, "july": 7, "jul": 7,
               "august": 8, "aug": 8, "september": 9, "sept": 9, "sep": 9, "october": 10,
               "oct": 10, "november": 11, "nov": 11, "december": 12, "dec": 12}
SEASONS = {"winter": 1, "spring": 5, "summer": 5, "fall": 9, "autumn": 9}
TERM_RX = re.compile(r"\b(" + "|".join(sorted(list(MONTH_NAMES) + list(SEASONS), key=len, reverse=True))
                     + r")\.?\s*(?:term\s*)?,?\s*(20\d\d)\b", re.I)
LEN_RX = re.compile(r"\b(\d{1,2}|four|eight|twelve|sixteen|six)(?:\s*(?:,|or|to|-|–|/)\s*(\d{1,2}|eight|twelve|sixteen))?(?:\s*(?:,|or|to|-|–|/)\s*(\d{1,2}|twelve|sixteen))?[- ]?(?:month|mo)s?\b", re.I)
WORDNUM = {"four": 4, "six": 6, "eight": 8, "twelve": 12, "sixteen": 16}


def detect_term(title: str, body: str, job_type: str) -> tuple[str | None, list[int]]:
    """Return (start 'YYYY-MM' or None, [lengths in months])."""
    start = None
    text = f"{title}\n{body[:8000]}"
    best = None
    for m in TERM_RX.finditer(text):
        word, year = m.group(1).lower(), int(m.group(2))
        month = MONTH_NAMES.get(word) or SEASONS.get(word)
        ctx = text[max(0, m.start() - 80): m.end() + 40].lower()
        weight = 2 if re.search(r"start|term|co-?op|intern|commenc|beginning|placement|summer|fall|winter", ctx) else 1
        if m.start() < len(title):
            weight += 2
        before = text[max(0, m.start() - 35): m.start()].lower()
        if re.search(r"posted|deadline|closing|apply by|graduat|until|expir", before):
            weight -= 3
        if best is None or weight > best[0]:
            best = (weight, f"{year:04d}-{month:02d}")
    if best and best[0] > 0:
        start = best[1]
    lengths: list[int] = []
    if job_type in ("co-op", "internship", "contract", "temporary", "seasonal"):
        for m in LEN_RX.finditer(text):
            ctx = text[max(0, m.start() - 60): m.end() + 30].lower()
            if re.search(r"experience|years|within the (last|past)|probation", ctx):
                continue
            for g in m.groups():
                if g:
                    v = WORDNUM.get(g.lower()) if not g.isdigit() else int(g)
                    if v and 2 <= v <= 24 and v not in lengths:
                        lengths.append(v)
            if lengths:
                break
    return start, sorted(lengths)


# ----------------------------------------------------------------------------- pay
_CODES = "USD|CAD|CDN|EUR|GBP|AUD|NZD|SGD|HKD|INR|CHF|SEK|NOK|DKK|PLN|CZK|HUF|RON|BRL|MXN|ZAR|AED|SAR|QAR|JPY|CNY|RMB|KRW|TWD|PHP|MYR|THB|IDR|VND|ILS|TRY|NGN|KES|EGP|PKR"
_SIGN = rf"(?:US\$|CA\$|C\$|AU\$|A\$|NZ\$|S\$|HK\$|R\$|MX\$|\$|£|€|₹|¥|₩|₱|₪|zł|\b(?:{_CODES})\b\s*\$?|\bRs\.?)"
_AMOUNT = r"(\d{1,3}(?:[,\s]\d{2,3})+(?:\.\d{1,2})?|\d{1,3}(?:\.\d{3})+(?!\d)|\d+(?:\.\d{1,2})?)\s*([kK]\b)?"
_PER = r"(?:/|\bper\b|\ban?\b|\bp\.)?\s*(hour|hr|hourly|h\b|year|yr|annum|annually|annual|a\.?\b|month|mo\b|monthly|week|wk\b|day|lpa)?"
_MONEY_RX = re.compile(rf"({_SIGN})\s*{_AMOUNT}(?:\s*({_SIGN}))?(?:\s*(?:-|–|—|to|and)\s*({_SIGN})?\s*{_AMOUNT})?(?:\s*({_SIGN}))?\s*{_PER}", re.I)
_MONEY_AFTER_RX = re.compile(rf"(?<![\d.,]){_AMOUNT}(?:\s*(?:€|£|zł))?(?:\s*(?:-|–|—|to|and)\s*{_AMOUNT})?\s*(€|£|zł|\b(?:{_CODES})\b)\s*{_PER}", re.I)
_SYMBOL = {"£": "GBP", "€": "EUR", "₹": "INR", "RS": "INR", "¥": "JPY", "₩": "KRW", "₱": "PHP", "₪": "ILS", "ZŁ": "PLN", "US$": "USD", "CA$": "CAD", "C$": "CAD",
           "AU$": "AUD", "A$": "AUD", "NZ$": "NZD", "S$": "SGD", "HK$": "HKD", "R$": "BRL", "MX$": "MXN", "CDN": "CAD", "RMB": "CNY"}
_DOLLARS = {"USD", "CAD", "AUD", "NZD", "SGD", "HKD", "MXN", "TWD"}
# How many units make about one dollar: tells an hourly amount from a yearly one, never used to compare pay.
_SMALL = {"INR": 80, "JPY": 140, "KRW": 1300, "PHP": 55, "CZK": 22, "HUF": 350, "THB": 35, "TWD": 30, "ZAR": 18, "MXN": 18, "TRY": 30, "NGN": 1500, "KES": 130,
          "EGP": 50, "PKR": 280, "IDR": 15000, "VND": 25000, "CNY": 7, "SEK": 10, "NOK": 10, "DKK": 7, "HKD": 8, "BRL": 5, "PLN": 4, "ILS": 4, "AED": 4, "SAR": 4, "QAR": 4, "MYR": 4}


def _num(s: str, k: str | None) -> float:
    s = re.sub(r"[,\s]", "", s)
    if re.fullmatch(r"\d{1,3}(\.\d{3})+", s):                    # 55.000 € is fifty-five thousand
        s = s.replace(".", "")
    return float(s) * (1000 if k else 1)


def pay_currency(signs: list, country: str | None) -> str:
    """The currency written beside an amount. A plain "$" is the dollar of the job's country."""
    for x in signs:
        x = re.sub(r"\s|\.", "", x or "").upper()
        x = x[:3] if len(x) == 4 and x.endswith("$") else x           # "CAD $"
        if x and x != "$":
            return _SYMBOL.get(x, x)
    home = CURRENCY.get(country or "")
    return home if home in _DOLLARS else "USD" if country else "CAD"


def parse_pay(text: str, structured: dict | None = None, country: str | None = None) -> dict | None:
    if structured and (structured.get("min") or structured.get("max")):
        p = dict(structured)
        p["currency"] = str(p.get("currency") or CURRENCY.get(country or "") or "CAD").upper()
        if not p.get("period"):
            v = p.get("max") or p.get("min")
            p["period"] = "hour" if v and v < 300 * _SMALL.get(p["currency"], 1) else "year"
        p.setdefault("text", None)
        return p
    text = text or ""
    found = [(m, [m[1], m[4], m[5], m[8]], m[2], m[3], m[6], m[7], m[9]) for m in _MONEY_RX.finditer(text)]
    found += [(m, [m[5]], m[1], m[2], m[3], m[4], m[6]) for m in _MONEY_AFTER_RX.finditer(text)]
    for m, signs, n1, k1, n2, k2, unit in sorted(found, key=lambda f: f[0].start()):
        ctx = (text[max(0, m.start() - 120): m.end() + 60]).lower()
        if not re.search(r"salary|pay|wage|compensation|rate|hour|annual|range|base|earn|remuneration|gehalt|ctc|\$\d+(\.\d+)?/h", ctx):
            continue
        if re.search(r"bonus|referral|signing|revenue|funding|million|billion|tuition|budget", ctx[100:170]):
            continue
        lo = _num(n1, k1 or (k2 if n2 and k2 and _num(n1, None) < 1000 else None))
        hi = _num(n2, k2) if n2 else lo
        if hi < lo:
            lo, hi = hi, lo
        currency = pay_currency(signs, country)
        dollar = _SMALL.get(currency, 1)
        unit = (unit or "").lower()
        if unit == "lpa":
            lo, hi, unit = lo * 100_000, hi * 100_000, "year"
        period = ("hour" if unit.startswith("h") else "year" if unit.startswith(("y", "a")) else "month" if unit.startswith("mo")
                  else "week" if unit.startswith("w") else "day" if unit == "day"
                  else "hour" if hi < 300 * dollar and dollar == 1 else "year" if hi >= 10000 * dollar else None)
        floor = {"hour": 10 if dollar == 1 and currency in _DOLLARS | {"GBP", "EUR", "CHF"} else 1, "year": 15000 if dollar == 1 else 2000 * dollar}
        if period is None or lo < floor.get(period, 10) or period == "hour" and lo > 1000 * dollar:
            continue
        return {"min": lo, "max": hi, "period": period, "currency": currency, "text": text[m.start(): m.end()].strip()}
    return None


def annualize(amount: float | None, period: str | None) -> float | None:
    if amount is None:
        return None
    return {"hour": amount * 2080, "week": amount * 52, "month": amount * 12,
            "day": amount * 260, "year": amount}.get(period or "year", amount)


# ----------------------------------------------------------------------------- credentials
CREDENTIALS: dict[str, str] = {
    "RN": r"\bregistered nurse\b|(?-i:\bRN\b)",
    "RPN": r"\bregistered practical nurse\b|\bRPN\b",
    "NP": r"\bnurse practitioner\b|\bRN\(EC\)",
    "PSW": r"\bpersonal support worker (certificate|certification|diploma)\b|\bPSW (certificate|certification|diploma)\b",
    "Red Seal": r"\bred seal\b",
    "Trade certificate": r"\b(309A|310S|306A|313A|433A|442A|421A|427A|310T|308A|269E)\b|certificate of qualification|journeyperson licen[cs]e",
    "Apprenticeship": r"\bregistered apprentice\b|\bapprenticeship (registration|program)\b",
    "CPA": r"(?-i:\bCPA\b)|chartered professional accountant",
    "CFA": r"(?-i:\bCFA\b)|chartered financial analyst",
    "P.Eng": r"\bP\.?\s?Eng\b|professional engineer",
    "EIT": r"(?-i:\bEIT\b)|engineer[- ]in[- ]training",
    "PMP": r"(?-i:\bPMP\b)|project management professional",
    "G licence": r"\bclass G\b|\bG licen[cs]e\b|\bG driver'?s\b|valid (ontario |canadian )?driver'?s licen[cs]e",
    "AZ licence": r"\bAZ licen[cs]e\b|\bclass AZ\b|\bclass 1 licen[cs]e\b",
    "DZ licence": r"\bDZ licen[cs]e\b|\bclass DZ\b|\bclass 3 licen[cs]e\b",
    "WHMIS": r"\bWHMIS\b",
    "Forklift": r"\bforklift (licen[cs]e|certification|certificate|operator)|\blift truck certif",
    "Food Handler": r"\bfood handler'?s?\b|\bfood safety certif",
    "Smart Serve": r"\bsmart serve\b",
    "First Aid/CPR": r"\bfirst aid\b|\bCPR\b",
    "BLS": r"(?-i:\bBLS\b)|basic life support",
    "ACLS": r"(?-i:\bACLS\b)|advanced cardiac life support",
    "Security clearance": r"\bsecurity clearance\b|\b(secret|top secret) (level )?clearance\b|\breliability status\b|\benhanced reliability\b",
    "Working at Heights": r"\bworking at heights\b",
    "OCT": r"ontario college of teachers|(?-i:\bOCT\b)",
    "RECE": r"\bRECE\b|registered early childhood educator",
    "CHRP/CHRL": r"\bCHRP\b|\bCHRL\b",
    "LLQP": r"\bLLQP\b|life licen[cs]e qualification",
    "CSC": r"canadian securities course|(?-i:\bCSC\b)",
    "Pharmacist licence": r"\blicensed pharmacist\b|\bOCP\b|\bpart A pharmacist",
    "MLT": r"(?-i:\bMLT\b)|medical laboratory technologist",
    "Paralegal licence": r"\blicensed paralegal\b|\bP1 licen[cs]e\b",
    "Law Society licence": r"\blaw society of (ontario|british columbia|alberta)\b|called to the bar",
    "Gas Technician": r"\bG[23] gas\b|\bgas technician\b|\bgas fitter\b",
    "Security Guard licence": r"\bsecurity guard licen[cs]e\b",
    "Criminal record check": r"\bvulnerable sector (check|screening)\b",
}
REQUIRED_HINT = re.compile(r"\b(required|require|must|mandatory|essential|valid|current|need|condition of employment|minimum)\b", re.I)
OPTIONAL_HINT = re.compile(r"\b(asset|preferred|nice to have|an advantage|plus|desirable|considered)\b", re.I)


def split_sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.!?])\s+|\n+|•|•", text or "")
    return [p.strip(" -*\t") for p in parts if p and len(p.strip()) > 3]


def detect_credentials(text: str) -> list[dict]:
    out: dict[str, dict] = {}
    for sent in split_sentences(text):
        for name, rx in CREDENTIALS.items():
            if name in out and out[name]["required"]:
                continue
            if re.search(rx, sent, re.I):
                required = bool(REQUIRED_HINT.search(sent)) and not OPTIONAL_HINT.search(sent)
                out[name] = {"name": name, "required": required, "sentence": sent[:300]}
    return list(out.values())


def canonical_credentials(items: list[str]) -> set[str]:
    """Map a profile's free-text licences to canonical credential names."""
    found = set()
    for item in items or []:
        for name, rx in CREDENTIALS.items():
            if re.search(rx, item, re.I) or \
                    norm(item) == norm(name):
                found.add(name)
    return found


# ----------------------------------------------------------------------------- flags
FLAG_RULES: list[tuple[str, str]] = [
    ("return_to_school", r"return(ing)? to (full[- ]time )?(school|studies|academic studies)|must be returning|enrolled in (the )?(following|next) (term|semester)"),
    ("bachelors_only", r"(currently )?(enrolled|pursuing|registered) in an? (undergraduate|bachelor'?s?)|undergraduate students only|bachelor'?s students only"),
    ("graduating_by", r"graduat(e|ing|ion)( date)? (by|between|in|before|no later than) (\w+ )?20\d\d"),
    ("french_required", r"\bbilingual(ism)?\b|french (is )?(required|essential|mandatory)|fluen(t|cy) in (both )?(english and )?french|(english|french) and (english|french) (are|is) required|\bfrançais\b"),
    ("own_vehicle", r"own (reliable )?(vehicle|transportation|car)|access to a (reliable )?vehicle|reliable transportation"),
    ("shift_night", r"night shifts?|overnight|rotating shifts?|12[- ]hour shifts|shift work|evenings?,? (and |& )?weekends|weekend availability"),
    ("union", r"\bunion(ized)? (position|role|environment)|collective agreement|bargaining unit|(?-i:\b(?:CUPE|OPSEU|Unifor|ONA|UFCW|IBEW|PSAC|USW|SEIU|Teamsters|OSSTF|ETFO)\b)"),
    ("citizenship_required", r"canadian citizen(s|ship)? (only|is required|required)|must be (a )?canadian citizen|open to canadian citizens|u\.?s\.? citizen(s|ship)? (only|is required|required)|must be an? (u\.?s\.?|united states|american|british|uk|australian|indian) citizen"),
    ("pr_required", r"(canadian citizens? or|must be a) permanent residents?|permanent resident(s)? (of canada )?(only|required)"),
    ("security_clearance", r"security clearance|\b(secret|top secret) (level )?clearance|reliability status|enhanced reliability"),
    ("no_sponsorship", r"(unable|not able) to (provide )?sponsor|will not sponsor|does not (offer|provide) (visa )?sponsorship|without (the need for )?(visa )?sponsorship|legally (entitled|eligible|authori[sz]ed) to work in (canada|the (us|u\.s\.|united states|uk|united kingdom))"),
    ("commission_only", r"commission[- ]only|100% commission|straight commission"),
    ("door_to_door", r"door[- ]to[- ]door"),
    ("physical_demands", r"lift(ing)? (up to )?\d{2,3}\s*(lbs?|pounds|kg)"),
]


def detect_flags(text: str) -> list[dict]:
    out, seen = [], set()
    for sent in split_sentences(text):
        for flag, rx in FLAG_RULES:
            if flag in seen:
                continue
            if re.search(rx, sent, re.I):
                seen.add(flag)
                out.append({"flag": flag, "sentence": sent[:300]})
    return out


def grad_eligibility(job_type: str, text: str, flags: list[dict]) -> str | None:
    if job_type not in ("co-op", "internship", "new-grad"):
        return None
    names = {f["flag"] for f in flags}
    low = (text or "").lower()
    if job_type == "new-grad":
        return "grad_ok"
    if re.search(r"recent(ly)? graduat|graduated within|new grads?( are)? welcome|completed (your|a|their) (degree|diploma)|open to (recent )?graduates|graduate students|master'?s students|post[- ]graduate", low):
        return "grad_ok"
    if names & {"return_to_school", "bachelors_only"} or \
            re.search(r"currently enrolled|must be (currently )?enrolled|actively enrolled|full[- ]time student", low):
        return "undergrad_only"
    return "unclear"


# ----------------------------------------------------------------------------- education / languages / misc
EDU_RX = [("phd", r"\bph\.?d\b|doctoral degree|doctorate"),
          ("masters", r"\bmaster'?s\b|\bMBA\b|\bM\.?Sc\b|\bMEng\b"),
          ("bachelors", r"\bbachelor'?s\b|\bundergraduate degree\b|\bB\.?Sc\b|\bBEng\b|university degree|\bdegree in\b"),
          ("diploma", r"\bdiploma\b|college program|post[- ]secondary"),
          ("high-school", r"high school|secondary school|\bOSSD\b|\bGED\b")]


def detect_education(text: str) -> list[str]:
    return [lvl for lvl, rx in EDU_RX if re.search(rx, text or "", re.I)]


def detect_languages(text: str, flags: list[dict]) -> list[str]:
    langs = []
    low = (text or "").lower()
    if any(f["flag"] == "french_required" for f in flags):
        langs.append("French")
    for lang in ("Mandarin", "Cantonese", "Punjabi", "Spanish", "Arabic", "Hindi", "Tagalog",
                 "Portuguese", "Italian", "German", "Urdu", "Tamil", "Vietnamese", "Korean"):
        if re.search(rf"\b{lang.lower()}\b.*\b(required|asset|preferred|an asset|fluent|proficien)", low):
            langs.append(lang)
    return langs


def detect_hiring_manager(text: str) -> str | None:
    m = re.search(r"(?:hiring manager|reporting to|report(?:s)? to|contact)\s*:?\s*([A-Z][a-z]+ [A-Z][a-z]+)(?=[,.\s])", text or "")
    if m and m.group(1).split()[0] not in ("The", "Our", "This", "Senior", "Manager", "Director"):
        return m.group(1)
    return None


# ----------------------------------------------------------------------------- main entry
@dataclass
class Classified:
    title: str
    locations: list[Location] = dc_field(default_factory=list)
    primary: Location = dc_field(default_factory=Location)
    canada: bool = False
    work_mode: str = "on-site"
    job_type: str = "full-time"
    seniority: str = "junior"
    field: str = "other"
    field_scores: dict = dc_field(default_factory=dict)
    term_start: str | None = None
    term_lengths: list[int] = dc_field(default_factory=list)
    pay: dict | None = None
    credentials: list[dict] = dc_field(default_factory=list)
    yoe: float | None = None
    flags: list[dict] = dc_field(default_factory=list)
    grad: str | None = None
    languages: list[str] = dc_field(default_factory=list)
    education: list[str] = dc_field(default_factory=list)
    hiring_manager: str | None = None
    description_md: str = ""
    posted_at: str | None = None
    posted_ts: str | None = None      # exact UTC time, when the source gives one
    first_posted: str | None = None   # original date written in the posting itself
    deadline: str | None = None


def detect_work_mode(raw: RawJob, locs: list[Location], body: str) -> str:
    hint = (raw.workplace or "").lower()
    if "hybrid" in hint:
        return "hybrid"
    if "remote" in hint or hint in ("telecommute", "work from home"):
        return "remote"
    if hint in ("onsite", "on-site", "on site", "in office", "in-person"):
        return "on-site"
    if any(l.remote for l in locs) or re.search(r"\bremote\b", (raw.title or "").lower()):
        if re.search(r"\bhybrid\b", body[:5000].lower()):
            return "hybrid"
        return "remote"
    low = body[:8000].lower()
    if re.search(r"\bhybrid\b|\b\d (days?|times) (a|per) week in (the )?office|in[- ]office \d", low):
        return "hybrid"
    if re.search(r"fully remote|100% remote|remote[- ]first|work from home|remote position|this (is a|role is) remote", low):
        return "remote"
    return "on-site"


def classify(raw: RawJob, fields: dict) -> Classified:
    md = html_to_markdown(raw.description_html) if raw.description_html else (raw.description_text or "")
    body = md
    c = Classified(title=raw.title, description_md=md)
    locs = [parse_location(x, raw.country) for l in (raw.locations or []) if l for x in split_places(l)]
    placed = {l.country for l in locs if l.city or l.province}
    locs = [l for l in locs if l.city or l.province or l.remote or l.country not in placed] or locs     # "Toronto; Canada" is one place
    if not locs and raw.country:
        locs = [parse_location(raw.country, raw.country)]
    # Workday "2 Locations" style text => rely on country hint
    for l in locs:
        if l.country is None and raw.country and _country_from_hint(raw.country) == "Canada" \
                and re.search(r"\d+ locations?", l.raw.lower()):
            l.country = "Canada"
    c.locations = locs
    ca = [l for l in locs if is_canada(l)]
    c.canada = bool(ca)
    c.primary = (ca or locs or [Location()])[0]
    c.work_mode = detect_work_mode(raw, locs, body)
    if c.work_mode == "remote" and not c.primary.country and _country_from_hint(raw.country) == "Canada":
        c.canada = True
        c.primary.country = "Canada"
    c.job_type = classify_job_type(raw.title, raw.employment_type, body)
    c.yoe = years_of_experience(body)
    c.seniority = classify_seniority(raw.title, c.job_type, c.yoe, raw.experience_level)
    c.field, c.field_scores = classify_field(raw.title, body, fields, raw.department)
    c.term_start, c.term_lengths = detect_term(raw.title, body, c.job_type)
    c.pay = parse_pay(body + "\n" + (raw.extra.get("pay_text") or ""), raw.pay, c.primary.country)
    c.credentials = detect_credentials(body)
    c.flags = detect_flags(f"{raw.title}.\n{body}")
    c.grad = grad_eligibility(c.job_type, body, c.flags)
    c.languages = detect_languages(body, c.flags)
    c.education = detect_education(body)
    c.hiring_manager = detect_hiring_manager(body)
    c.posted_at = parse_date(raw.posted_at)
    if c.posted_at and c.posted_at > (today() + timedelta(days=1)).isoformat():
        c.posted_at = None                                 # a future date is not a posting date
    c.posted_ts = parse_timestamp(raw.posted_at)
    c.first_posted = original_date(body, c.posted_at)
    c.deadline = parse_date(raw.deadline)
    if not c.deadline:
        m = re.search(r"(?:closing date|deadline|apply by|applications? (?:will be )?accepted until|posting (?:end|expiry) date)\s*:?\s*([A-Za-z]+\.? \d{1,2},? \d{4}|\d{4}-\d{2}-\d{2}|\d{1,2} [A-Za-z]+ \d{4})", body, re.I)
        if m:
            c.deadline = parse_date(m.group(1))
    return c

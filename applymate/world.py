"""Countries, cities and currencies of the whole world (GeoNames.org data, CC BY 4.0)."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from .util import norm

_DATA = json.loads((Path(__file__).parent / "data" / "world.json").read_text(encoding="utf-8"))
_ISO: dict[str, list] = _DATA["countries"]
_CITIES: list[list] = _DATA["cities"]
COUNTRIES: list[str] = sorted(v[0] for v in _ISO.values())
CURRENCY: dict[str, str] = {v[0]: v[2] for v in _ISO.values()}
ISO2: dict[str, str] = {v[0]: k for k, v in _ISO.items()}

_ZONES: dict[str, str] = json.loads((Path(__file__).parent / "data" / "timezones.json").read_text(encoding="utf-8"))     # public tz database


def country_of_zone(zone: str | None) -> str | None:
    """The country a computer is in, by its time zone: 'America/Toronto' -> 'Canada'. Works without asking anyone else."""
    return _ISO[_ZONES[zone]][0] if zone in _ZONES else None


US_STATES: dict[str, str] = dict(p.split(":") for p in (
    "AL:Alabama AK:Alaska AZ:Arizona AR:Arkansas CA:California CO:Colorado CT:Connecticut DE:Delaware FL:Florida GA:Georgia "
    "HI:Hawaii ID:Idaho IL:Illinois IN:Indiana IA:Iowa KS:Kansas KY:Kentucky LA:Louisiana ME:Maine MD:Maryland MA:Massachusetts "
    "MI:Michigan MN:Minnesota MS:Mississippi MO:Missouri MT:Montana NE:Nebraska NV:Nevada NH:New_Hampshire NJ:New_Jersey "
    "NM:New_Mexico NY:New_York NC:North_Carolina ND:North_Dakota OH:Ohio OK:Oklahoma OR:Oregon PA:Pennsylvania RI:Rhode_Island "
    "SC:South_Carolina SD:South_Dakota TN:Tennessee TX:Texas UT:Utah VT:Vermont VA:Virginia WA:Washington WV:West_Virginia "
    "WI:Wisconsin WY:Wyoming DC:District_of_Columbia").split())
US_STATES = {k: v.replace("_", " ") for k, v in US_STATES.items()}
STATE_LOOKUP = {**{norm(v): k for k, v in US_STATES.items()}, "washington dc": "DC", "washington d c": "DC"}

# Names people and employers use, besides the official one and the three-letter code.
_ALIASES = {
    "United States": "us|usa|u s|u s a|united states of america|america", "Canada": "can|ca",
    "United Kingdom": "uk|u k|great britain|britain|england|scotland|wales|northern ireland|gb",
    "United Arab Emirates": "uae|u a e|emirates", "South Korea": "korea|republic of korea|korea republic of|south korea",
    "Czechia": "czech republic", "Netherlands": "the netherlands|holland", "Germany": "deutschland", "Spain": "espana",
    "Brazil": "brasil", "Mexico": "mejico", "Italy": "italia", "Switzerland": "schweiz|suisse", "Austria": "osterreich",
    "Belgium": "belgie|belgique", "Poland": "polska", "Turkey": "turkiye", "Vietnam": "viet nam", "Russia": "russian federation",
    "Hong Kong": "hong kong sar|hong kong s a r", "Macau": "macao", "Taiwan": "taiwan roc", "Ireland": "republic of ireland|eire",
    "China": "mainland china|prc", "Philippines": "the philippines", "Ivory Coast": "cote d ivoire", "Myanmar": "burma",
}
COUNTRY_LOOKUP: dict[str, str] = {}
for _k, _v in _ISO.items():
    COUNTRY_LOOKUP[norm(_v[0])] = _v[0]
for _name, _more in _ALIASES.items():
    COUNTRY_LOOKUP.update(dict.fromkeys(_more.split("|"), _name))
_WORDY = sorted((n for n in COUNTRY_LOOKUP if len(n) > 3), key=len, reverse=True)
# Country names that are also places inside another country, so the city beside them decides.
_ALSO_A_STATE = {"georgia"}


@dataclass(frozen=True)
class City:
    name: str
    country: str
    state: str | None
    lat: float
    lon: float
    people: int


@lru_cache(maxsize=1)
def _index() -> dict[str, list[int]]:
    out: dict[str, list[int]] = {}
    for i, c in enumerate(_CITIES):
        out.setdefault(norm(c[0]), []).append(i)
    for name, i in _DATA["also"].items():
        out.setdefault(name, []).append(i)
    return out


_NICK = {"nyc": "new york", "sf": "san francisco", "sf bay area": "san francisco", "bay area": "san francisco", "san francisco bay area": "san francisco"}
_NO_PLACE = {"apac", "emea", "amer", "amers", "latam", "perm", "global", "na", "mso", "hq", "metro", "remote", "hybrid", "distributed", "worldwide", "location",
             "headquarter", "headquarters", "office", "in office", "home", "home based", "field", "flexible", "various", "americas", "europe", "asia", "nationwide",
             "blank", "multiple locations", "test", "sales", "onsite", "on site", "anywhere", "virtual"}


@lru_cache(maxsize=20000)
def cities(name: str) -> tuple[City, ...]:
    """Every place with this name, the biggest first."""
    n = norm(name)
    n = _NICK.get(n, n)
    n = re.sub(r"\s+(office|hq|headquarters?|campus|hub)$", "", n)
    if n in _NO_PLACE:
        return ()
    hits = _index().get(n) or _index().get(re.sub(r"^(greater|downtown|central|city of|metro)\s+|\s+(area|metro|metropolitan area|city)$", "", n)) or []
    found = [City("New York" if c[0] == "New York City" else c[0], _ISO[c[1]][0], c[2] or None, c[3], c[4], c[5]) for c in (_CITIES[i] for i in hits)]
    return tuple(sorted(found, key=lambda c: -c.people))


def country_name(text: str | None, codes: bool = True) -> str | None:
    """"DE", "deu", "Deutschland" and "Germany" are all "Germany". `codes`: whether two letters alone may be a country."""
    n = norm(text)
    if not n:
        return None
    if n in COUNTRY_LOOKUP and (codes or len(n) > 2 or n in ("us", "uk")):
        return COUNTRY_LOOKUP[n]
    if codes and len(n) == 3:
        return next((v[0] for v in _ISO.values() if v[1] == n.upper()), None)
    return _ISO[n.upper()][0] if codes and len(n) == 2 and n.upper() in _ISO else None


def country_list(text: str) -> tuple[list[str], list[str]]:
    """(countries, words that aren't one) from "Canada, USA, Narnia"."""
    known, unknown = [], []
    for t in re.split(r"[,;\n]+", text or ""):
        if t.strip():
            c = country_name(t)
            (known if c else unknown).append(c or t.strip())
    return list(dict.fromkeys(known)), unknown


def country_in(text: str) -> str | None:
    """A country named somewhere in a longer text: "Remote within Germany"."""
    s = f" {norm(text)} "
    return next((COUNTRY_LOOKUP[n] for n in _WORDY if n not in _ALSO_A_STATE and f" {n} " in s), None)


def find_city(tokens: list[str], country: str | None = None, state: str | None = None, least: int = 0) -> City | None:
    """The place the words name. Without a country, only a place of at least `least` people is believed."""
    for t in tokens:
        for c in cities(t):
            if (not country or c.country == country) and (not state or c.state == state) and (country or c.people >= least):
                return c
    return None


def read_place(raw: str, hint: str | None = None) -> tuple[str | None, str | None, str | None]:
    """(city, state, country) of a place written the usual ways: "Austin, TX", "US-NY-New York", "Bangalore, IN", "Paris"."""
    raw = re.sub(r"\b(BULK |R)?DC(?=\s*[-–]\s*\d)", "", raw or "")          # "VAUGHAN DC - 7275" is a distribution centre
    big = [t.strip() for t in re.split(r"[,/|;()\u2022]+|\s[-–—:]\s", raw or "") if t.strip()]
    small = [x.strip() for t in big for x in re.split(r"[-–_]+", t) if x.strip() and not re.match(r"(?i)(saint|sainte|st|ste)-", t)] if re.search(r"[-–_]", raw or "") else []
    names = list(dict.fromkeys([*big, *small]))
    for t in big:                                               # "Remote US", "US Remote", "Remote in the UK", "CA 95054"
        rest = re.sub(r"(?i)^(?:remote|anywhere|home based|office based)\b(?:\s+(?:in|within|from))?(?:\s+the)?\s+|\s+(?:remote|only|based)$", "", t).strip(" .")
        rest = re.sub(r"^([A-Z]{2})\s+\d{5}(-\d{4})?$", r"\1", rest)
        if rest and rest != t:
            names.append(rest)
    names += [m.group(1) for t in big if (m := re.fullmatch(r"(.{3,}?)\s+(?:NSW|VIC|QLD|ACT|TAS|WA|SA)(?:\s+\d{4})?", t))]        # "Sydney NSW 2000"
    hinted = country_name(hint)
    country = state = None
    codes = [t for t in names if re.fullmatch(r"[A-Z]{2}", t) and t in US_STATES]
    if codes and (c := find_city([t for t in names if t != codes[-1]], "United States", codes[-1])) and hinted in (None, "United States") and not (
            (o := country_name(codes[-1])) and find_city([t for t in names if t != codes[-1]], o) and norm(big[-1]) in COUNTRY_LOOKUP):
        near = [x for x in cities(c.name) if x.country == country_name(codes[-1])]
        if not near or near[0].people < 5 * max(c.people, 1):
            return c.name, codes[-1], "United States"           # "Jamaica, NY", "Hawthorne, CA"
    if len(names) > 1 and re.match(r"[A-Z]{2}\s*[-–]", raw or "") and (o := country_name(raw[:2])) and (c := find_city(names[1:], o)):
        return c.name, c.state, o                               # "NL-Amsterdam", "SE-Stockholm-MSO"
    for t in reversed(names):                                   # the country comes last, or as a code at the start
        n = norm(t)
        c = country_name(t, codes=False)
        if c and n not in _ALSO_A_STATE and not (n in STATE_LOOKUP):
            country = c
            break
    if country in (None, "United States"):
        for t in reversed(names):
            code = t if re.fullmatch(r"[A-Z]{2}", t) and t in US_STATES else STATE_LOOKUP.get(norm(t))
            if not code:
                m = re.fullmatch(r"(.+?)\s+([A-Z]{2})(?:\s+\d{5}.*)?", t)                       # "Austin TX 78701"
                if m and m.group(2) in US_STATES:
                    code, names = m.group(2), [m.group(1), *names]
            if not code:
                continue
            others = [x for x in names if norm(x) != norm(t)]
            if country is None and (hinted not in (None, "United States") or not find_city(others or names, "United States", code)):
                other = country_name(t)                         # IN, DE, CO...: a state's code and a country's
                if other and other != "United States" and (hinted == other or find_city(others, other)):
                    country = other
                    break
                if hinted not in (None, "United States"):
                    break
            state, country = code, "United States"
            break
    if country is None and names and re.fullmatch(r"[A-Z]{2,3}", names[0]) and len(names) > 1:   # "DE-Berlin"
        c = country_name(names[0])
        country = c if c and find_city(names[1:], c) else None
    if country is None and len(names) > 1 and re.fullmatch(r"[A-Z]{2,3}", names[-1]):               # "Berlin, DE"
        c = country_name(names[-1])
        country = c if c and find_city(names[:-1], c) else None
    country = country or (country_name(names[-1], codes=False) if names and norm(names[-1]) in _ALSO_A_STATE else None)
    country = country or hinted or country_in(raw)
    first = [t for t in names if norm(t) not in COUNTRY_LOOKUP or norm(t) in ("singapore", "hong kong", "luxembourg", "monaco", "macau")]
    first = [t for t in first if t != state or len(first) == 1]
    if state and len(first) > 1:                                # "New York, NY" is the city, "Buffalo, New York" the state
        no_state = [t for t in first if STATE_LOOKUP.get(norm(t)) != state]
        first = no_state if find_city(no_state, country, state) else [*no_state, *first]
    city = find_city(first, country, state) or (find_city(first, country) if country and not state else None)
    if not city and not country:
        city = find_city(first, least=100_000)
    if city:
        return city.name, city.state or state, city.country
    plain = next((t for t in first if re.fullmatch(r"[^\W\d_][^\d_]{2,30}", t) and not re.search(
        r"\b(remote|hybrid|anywhere|office|on.?site|home|multiple|various|location|region|area|campus|state|north|south|east|west|global|emea|apac|latam)\b", t, re.I)
        and norm(t) not in STATE_LOOKUP), None) if country and len(big) > 1 else None               # a town that isn't on the list
    return plain, state, country


@lru_cache(maxsize=50000)
def read_label(label: str) -> tuple[str, str | None, str | None]:
    """(city in plain letters, state or province code, country) of a stored place: "Austin, TX", "Berlin, Germany", "ON"."""
    from .classify import PROV_NAMES
    text = label.replace(" (remote)", "").removeprefix("Remote - ").strip()
    city, _, end = text.rpartition(", ")
    for code, land in ((PROV_NAMES, "Canada"), (US_STATES, "United States")):
        if end in code:
            return norm(city), end, land
    land = country_name(end, codes=False)
    return (norm(city), None, land) if land else (norm(text), None, None)


def places_of(job: dict) -> list[tuple[str, str | None, str | None]]:
    """Every place a job names. The first is the one shown on its card."""
    out = [(norm(job.get("city")), job.get("province"), job.get("country"))]
    for label in job.get("locations") or []:
        p = read_label(str(label))
        if p != out[0] and any(p):
            out.append((p[0], p[1], p[2] or (job.get("country") if p[0] == out[0][0] else None)))
    return out


def place_coords(text: str, home: str | None = None) -> tuple[float, float] | None:
    """Where "Austin, TX" or "Windsor" is. A name on its own means the one in the `home` country, if it has one."""
    parts = [x.strip() for x in str(text or "").split(",") if x.strip()]
    if not parts:
        return None
    if len(parts) > 1:
        _, state, country = read_place(text)
        c = find_city(parts[:1], country, state)
    else:
        c = find_city(parts, home) if home else None
        c = c or find_city(parts)
    return (c.lat, c.lon) if c else None

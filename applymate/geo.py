"""Approximate city coordinates for commute-distance filtering (km, great-circle)."""
from __future__ import annotations

import math
from functools import lru_cache

from .util import norm
from .world import place_coords

COORDS = {
    "toronto": (43.65, -79.38), "ottawa": (45.42, -75.69), "mississauga": (43.59, -79.64),
    "brampton": (43.73, -79.76), "markham": (43.86, -79.34), "vaughan": (43.84, -79.51),
    "oakville": (43.47, -79.69), "richmond hill": (43.88, -79.44), "kitchener": (43.45, -80.49),
    "waterloo": (43.46, -80.52), "cambridge": (43.36, -80.31), "guelph": (43.54, -80.25),
    "hamilton": (43.26, -79.87), "burlington": (43.33, -79.80), "london": (42.98, -81.25),
    "windsor": (42.31, -83.04), "lasalle": (42.23, -83.07), "tecumseh": (42.30, -82.89),
    "amherstburg": (42.10, -83.11), "kingsville": (42.04, -82.74), "leamington": (42.05, -82.60),
    "essex": (42.17, -82.82), "lakeshore": (42.30, -82.70), "chatham": (42.40, -82.19),
    "sarnia": (42.97, -82.40), "oshawa": (43.90, -78.86), "whitby": (43.88, -78.94),
    "ajax": (43.85, -79.03), "pickering": (43.84, -79.09), "kingston": (44.23, -76.49),
    "peterborough": (44.30, -78.32), "barrie": (44.39, -79.69), "sudbury": (46.49, -80.99),
    "greater sudbury": (46.49, -80.99), "thunder bay": (48.38, -89.25),
    "sault ste. marie": (46.52, -84.33), "north bay": (46.31, -79.46),
    "st. catharines": (43.16, -79.24), "niagara falls": (43.09, -79.08), "welland": (42.99, -79.25),
    "belleville": (44.16, -77.38), "cornwall": (45.02, -74.73), "brantford": (43.14, -80.26),
    "woodstock": (43.13, -80.75), "stratford": (43.37, -80.98), "milton": (43.52, -79.88),
    "newmarket": (44.06, -79.46), "aurora": (44.01, -79.45), "concord": (43.80, -79.48),
    "etobicoke": (43.65, -79.51), "scarborough": (43.77, -79.26), "north york": (43.76, -79.41),
    "kanata": (45.31, -75.91), "nepean": (45.35, -75.73), "alliston": (44.15, -79.87),
    "ingersoll": (43.04, -80.88), "bowmanville": (43.91, -78.69), "kincardine": (44.18, -81.64),
    "tiverton": (44.26, -81.54), "montreal": (45.50, -73.57), "laval": (45.57, -73.69),
    "quebec city": (46.81, -71.21), "gatineau": (45.48, -75.70), "longueuil": (45.53, -73.52),
    "sherbrooke": (45.40, -71.89), "boucherville": (45.59, -73.44), "dorval": (45.45, -73.75),
    "mirabel": (45.65, -74.08), "saint laurent": (45.50, -73.71),
    "vancouver": (49.28, -123.12), "burnaby": (49.25, -122.98), "surrey": (49.19, -122.85),
    "richmond": (49.17, -123.14), "victoria": (48.43, -123.37), "kelowna": (49.89, -119.50),
    "coquitlam": (49.28, -122.79), "langley": (49.10, -122.66), "abbotsford": (49.05, -122.31),
    "nanaimo": (49.17, -123.94), "kamloops": (50.67, -120.33), "north vancouver": (49.32, -123.07),
    "delta": (49.08, -123.06), "prince george": (53.92, -122.75),
    "calgary": (51.05, -114.07), "edmonton": (53.55, -113.49), "red deer": (52.27, -113.81),
    "lethbridge": (49.69, -112.84), "airdrie": (51.29, -114.01), "fort mcmurray": (56.73, -111.38),
    "winnipeg": (49.90, -97.14), "brandon": (49.85, -99.95), "regina": (50.45, -104.61),
    "saskatoon": (52.13, -106.67), "halifax": (44.65, -63.58), "dartmouth": (44.67, -63.57),
    "moncton": (46.09, -64.78), "fredericton": (45.96, -66.64), "saint john": (45.27, -66.06),
    "st. john's": (47.56, -52.71), "charlottetown": (46.24, -63.13),
    "whitehorse": (60.72, -135.06), "yellowknife": (62.45, -114.37), "iqaluit": (63.75, -68.52),
}
_N = {norm(k): v for k, v in COORDS.items()}


def coords(city: str | None):
    return _N.get(norm(city or "")) if city else None


@lru_cache(maxsize=20000)
def _where(place: str, home: str | None):
    c = coords(place.split(",")[0]) if home in (None, "Canada") and ("," not in place or parse_canadian(place)) else None
    return c or place_coords(place, home)


def parse_canadian(place: str) -> bool:
    from .classify import PROV_LOOKUP
    return norm(place.rpartition(",")[2]) in PROV_LOOKUP or norm(place).endswith(" canada")


def distance_km(a: str | None, b: str | None, home: str | None = None, there: str | None = None) -> float | None:
    """Between two places. `home` and `there`: the country each is in, when the name alone doesn't say."""
    ca, cb = _where(a, home) if a else None, _where(b, there) if b else None
    if not ca or not cb:
        return None
    lat1, lon1, lat2, lon2 = map(math.radians, (*ca, *cb))
    d = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 6371 * 2 * math.asin(math.sqrt(d))

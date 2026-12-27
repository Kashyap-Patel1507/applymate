"""Small shared helpers: text normalization, HTML->Markdown, safe filenames, dates."""
from __future__ import annotations

import hashlib
import html
import re
import unicodedata
from datetime import date, datetime, timedelta, timezone
from html.parser import HTMLParser

PROFILE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def today() -> date:
    return datetime.now(timezone.utc).date()


# Combining marks that can sit on a Latin letter. Called on every full description, so no per-character loop.
_ACCENTS = re.compile("[\u0300-\u034e\u0350-\u036f\u1ab0-\u1abd\u1abf-\u1ace\u1dc0-\u1dff\u20d0-\u20dc\u20e1\u20e5-\u20f0\ufe20-\ufe2f]")
_NOT_WORD = re.compile(r"[^a-z0-9+#]+")


def norm(text: str | None) -> str:
    """Lowercase, strip accents, collapse non-alphanumerics to single spaces."""
    if not text:
        return ""
    if not text.isascii():
        text = _ACCENTS.sub("", unicodedata.normalize("NFKD", text))
    return _NOT_WORD.sub(" ", text.lower()).strip()


def slugify(text: str, max_len: int = 60) -> str:
    s = norm(text).replace(" ", "-")
    s = re.sub(r"[^a-z0-9-]", "", s).strip("-")
    return s[:max_len] or "item"


def safe_name(text: str, max_len: int = 80) -> str:
    """File/folder names: letters, digits, spaces, '_' and '-' only."""
    t = unicodedata.normalize("NFKD", text or "")
    t = "".join(c for c in t if not unicodedata.combining(c))
    t = re.sub(r"[^A-Za-z0-9 _-]+", " ", t)
    t = re.sub(r"\s+", " ", t).strip()
    return (t[:max_len].strip() or "Untitled")


def sha1(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8", "ignore")).hexdigest()


def _phrase_positions(hay: str, p: str):
    """Yield start indexes of p in hay where p is bounded by spaces/edges (hay is normalized)."""
    n, m = len(hay), len(p)
    i = hay.find(p)
    while i != -1:
        if (i == 0 or hay[i - 1] == " ") and (i + m == n or hay[i + m] == " "):
            yield i
        i = hay.find(p, i + 1)


def contains_phrase(haystack_norm: str, phrase: str) -> bool:
    """Word-boundary phrase match on normalized text (no regex: fast for big vocabularies)."""
    p = norm(phrase)
    if not p or p not in haystack_norm:
        return False
    return next(_phrase_positions(haystack_norm, p), None) is not None


def count_phrase(haystack_norm: str, phrase: str) -> int:
    p = norm(phrase)
    if not p or p not in haystack_norm:
        return 0
    return sum(1 for _ in _phrase_positions(haystack_norm, p))


class _MD(HTMLParser):
    BLOCK = {"p", "div", "section", "article", "br", "tr", "table", "ul", "ol", "header", "footer"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.list_depth = 0
        self.skip = 0
        self.href: str | None = None

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "noscript"):
            self.skip += 1
        elif tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            self.out.append("\n\n" + "#" * min(int(tag[1]) + 1, 6) + " ")
        elif tag == "li":
            self.out.append("\n" + "  " * max(self.list_depth - 1, 0) + "- ")
        elif tag in ("ul", "ol"):
            self.list_depth += 1
            self.out.append("\n")
        elif tag in ("strong", "b"):
            self.out.append("**")
        elif tag in ("em", "i"):
            self.out.append("*")
        elif tag == "a":
            self.href = dict(attrs).get("href")
        elif tag in self.BLOCK:
            self.out.append("\n\n" if tag != "br" else "\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript"):
            self.skip = max(0, self.skip - 1)
        elif tag in ("ul", "ol"):
            self.list_depth = max(0, self.list_depth - 1)
            self.out.append("\n")
        elif tag in ("strong", "b"):
            self.out.append("**")
        elif tag in ("em", "i"):
            self.out.append("*")
        elif tag == "a":
            self.href = None
        elif tag in self.BLOCK or tag.startswith("h"):
            self.out.append("\n")

    def handle_data(self, data):
        if self.skip:
            return
        self.out.append(re.sub(r"\s+", " ", data))


def html_to_markdown(raw: str | None) -> str:
    if not raw:
        return ""
    if "<" not in raw and "&lt;" in raw:
        raw = html.unescape(raw)
    if "<" not in raw:
        return raw.strip()
    p = _MD()
    try:
        p.feed(raw)
        p.close()
    except Exception:  # malformed html: fall back to tag stripping
        return re.sub(r"<[^>]+>", " ", raw)
    md = "".join(p.out)
    md = re.sub(r"\*\*\s*\*\*", "", md)
    md = re.sub(r"[ \t]+\n", "\n", md)
    md = re.sub(r"\n[ \t]+(?=[^- ])", "\n", md)
    md = re.sub(r"\n{3,}", "\n\n", md)
    return md.strip()


def html_to_text(raw: str | None) -> str:
    md = html_to_markdown(raw)
    return re.sub(r"[#*]+", "", md)


MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], start=1)}


def parse_timestamp(value) -> str | None:
    """Exact time as a UTC ISO string, or None when the value is only a date, has no time zone
    or lies in the future."""
    if value is None or value == "" or isinstance(value, bool):
        return None
    try:
        if isinstance(value, (int, float)):
            t = datetime.fromtimestamp(value / 1000.0 if value > 1e11 else value, tz=timezone.utc)
        else:
            s = re.sub(r"(\.\d{1,6})\d*", r"\1", str(value).strip()).replace("Z", "+00:00")
            t = datetime.fromisoformat(s)
    except (OverflowError, OSError, ValueError):
        return None
    if t.tzinfo is None or (t.hour, t.minute, t.second) == (0, 0, 0):   # midnight = a plain date
        return None
    t = t.astimezone(timezone.utc).replace(microsecond=0)
    return t.isoformat() if t <= datetime.now(timezone.utc) + timedelta(minutes=5) else None


def parse_date(value) -> str | None:
    """Parse many date shapes into ISO date (YYYY-MM-DD). Returns None if unknown."""
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        v = float(value)
        if v > 1e11:  # milliseconds
            v /= 1000.0
        try:
            return datetime.fromtimestamp(v, tz=timezone.utc).date().isoformat()
        except (OverflowError, OSError, ValueError):
            return None
    s = str(value).strip()
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", s)
    if m:
        return f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
    low = s.lower()
    if "today" in low or "just posted" in low:
        return today().isoformat()
    if "yesterday" in low:
        return (today() - timedelta(days=1)).isoformat()
    m = re.search(r"(\d+)\+?\s*(day|hour|week|month)s?\s*ago", low)
    if m:
        n, unit = int(m.group(1)), m.group(2)
        delta = {"hour": timedelta(hours=n), "day": timedelta(days=n),
                 "week": timedelta(weeks=n), "month": timedelta(days=30 * n)}[unit]
        return (datetime.now(timezone.utc) - delta).date().isoformat()
    m = re.search(r"([a-z]{3})[a-z]*\.?\s+(\d{1,2}),?\s+(\d{4})", low)
    if m and m.group(1) in MONTHS:
        try:
            return date(int(m.group(3)), MONTHS[m.group(1)], int(m.group(2))).isoformat()
        except ValueError:
            return None
    m = re.search(r"(\d{1,2})\s+([a-z]{3})[a-z]*\.?,?\s+(\d{4})", low)
    if m and m.group(2) in MONTHS:
        try:
            return date(int(m.group(3)), MONTHS[m.group(2)], int(m.group(1))).isoformat()
        except ValueError:
            return None
    m = re.match(r"(\d{1,2})/(\d{1,2})/(\d{4})", s)
    if m:  # assume MM/DD/YYYY (US-style ATS default)
        try:
            return date(int(m.group(3)), int(m.group(1)), int(m.group(2))).isoformat()
        except ValueError:
            return None
    return None


_ORIGINAL = re.compile(
    r"\b(?:date posted|posted date|posting date(?: range)?|post date|posting start date|posting period|open(?:ing)? date|"
    r"posted on|posted from|posted(?=\W*:)|date de publication|"
    r"date de début de (?:la publication|l['’]affichage)|date d['’]affichage|(?P<day_first>fecha de inicio de publicación))\b[\s:*_]{1,12}"
    r"(\d{4}-\d\d-\d\d|\d{1,2}/\d{1,2}/(?:\d{4}|\d\d)\b|[A-Za-z]{3,9}\.? \d{1,2}(?:st|nd|rd|th)?,? \d{4}|"
    r"\d{1,2}[ -][A-Za-z]{3,9}\.?,?[ -]\d{4})", re.I)


def original_date(text: str, feed_date: str | None = None) -> str | None:
    """The posting date written in the posting itself ("Posted Date: 2026-12-16"). Career sites often send
    job boards a newer date for the same opening. 05/12/2026 can mean May 12 or 5 December: the reading
    closest to the feed's date (and not after it) is used."""
    m = _ORIGINAL.search(text or "")
    if not m:
        return None
    limit = min(today().isoformat(), feed_date or "9999")
    v, options = m.group(2), []
    if "/" in v:
        a, b, y = map(int, v.split("/"))
        y += 2000 if y < 100 else 0
        for month, dd in ((b, a),) if m.group("day_first") else ((a, b), (b, a)):
            try:
                options.append(date(y, month, dd).isoformat())
            except ValueError:
                pass
    else:
        v = re.sub(r"(?<=\d)(?:st|nd|rd|th)\b", "", v, flags=re.I)
        options = [parse_date(v if v[:4].isdigit() else v.replace("-", " "))]
    oldest = (today() - timedelta(days=3 * 365)).isoformat()
    options = [o for o in options if o and oldest <= o <= limit]
    return (max(options) if feed_date else options[0]) if options else None

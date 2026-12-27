"""Connected accounts: read a person's own GitHub, portfolio site or resume PDF
and propose items for their master resume.

Nothing goes into master_resume.yaml until the person ticks it on the Connections page. What each
source offered is kept in profiles/<id>/connections.json.

* GitHub: the public API and public READMEs (no login).
* Portfolio: the page itself, robots.txt respected; scripts are read as text and never executed.

Portfolio addresses come from users, so connections to private or local addresses are refused at
the socket, which also covers redirects and DNS tricks.
"""
from __future__ import annotations

import ipaddress
import json
import re
import time
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

import requests
from requests.adapters import HTTPAdapter
from urllib3.connection import HTTPConnection, HTTPSConnection
from urllib3.connectionpool import HTTPConnectionPool, HTTPSConnectionPool
from urllib3.exceptions import NewConnectionError

from .classify import CITIES
from .config import Settings, dump_yaml, load_yaml
from .http import Blocked, FetchError, HttpClient, RobotsDisallowed
from .profiles import Profile
from .util import norm, now_iso

SOURCES = {"github": "GitHub", "portfolio": "Portfolio", "resume": "Resume PDF"}
KINDS = ("projects", "experience", "education", "skills", "certifications", "volunteer", "awards",
         "languages", "contact")
MAX_PAGE = 5 * 1024 * 1024
MAX_REPOS = 20


class ConnectorError(Exception):
    """A message safe to show to the person."""


# ------------------------------------------------------------------ safe HTTP
class _PublicOnly:
    def _new_conn(self):
        sock = super()._new_conn()
        ip = ipaddress.ip_address(sock.getpeername()[0].split("%")[0])
        ip = getattr(ip, "ipv4_mapped", None) or ip
        if not ip.is_global or ip.is_multicast:
            sock.close()
            raise NewConnectionError(self, "refusing to connect to a private address")
        return sock


class _HTTP(_PublicOnly, HTTPConnection):
    pass


class _HTTPS(_PublicOnly, HTTPSConnection):
    pass


class _HTTPPool(HTTPConnectionPool):
    ConnectionCls = _HTTP


class _HTTPSPool(HTTPSConnectionPool):
    ConnectionCls = _HTTPS


class PublicAdapter(HTTPAdapter):
    """Only public addresses, and never more than MAX_PAGE bytes."""

    def init_poolmanager(self, *a, **kw):
        super().init_poolmanager(*a, **kw)
        self.poolmanager.pool_classes_by_scheme = {"http": _HTTPPool, "https": _HTTPSPool}

    def send(self, request, **kw):
        kw["stream"] = True
        r = super().send(request, **kw)
        body = b""
        for chunk in r.iter_content(65536):
            body += chunk
            if len(body) > MAX_PAGE:
                r.close()
                raise requests.exceptions.ContentDecodingError("page too large")
        r._content = body
        return r


def client(settings: Settings) -> HttpClient:
    s = requests.Session()
    s.trust_env = False          # a proxy would hide the real address from the check above
    s.mount("http://", PublicAdapter())
    s.mount("https://", PublicAdapter())
    h = settings["http"]
    return HttpClient(user_agent=h["user_agent"], min_interval=h["min_interval_seconds"], timeout=15,
                      max_retries=1, backoff_base=1, max_retry_after=5, session=s)


# ------------------------------------------------------------------ text helpers
_EMOJI = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\uFE0F\u200d]")


def plain(s: str) -> str:
    """Markdown / HTML fragment -> one plain line."""
    s = re.sub(r"!\[[^\]]*\]\([^)]*\)", " ", s or "")
    s = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", s)
    s = re.sub(r"<[^>]+>", " ", s)
    s = re.sub(r"(\*\*|__|`+|~~)", "", s)
    s = re.sub(r"(?<!\w)[*_](?=\S)|(?<=\S)[*_](?!\w)", "", s)
    return re.sub(r"\s+", " ", _EMOJI.sub("", s)).strip(" \\")


def clip(s: str, limit: int = 230) -> str:
    """Whole sentences up to the limit; a single longer sentence is cut at a word."""
    s = plain(s)
    if len(s) <= limit:
        return s
    out = ""
    for sent in re.split(r"(?<=[.!?])\s+", s):
        if len(out) + len(sent) + 1 > limit:
            break
        out = f"{out} {sent}".strip()
    if out:
        return out
    cut = s[:limit].rsplit(" ", 1)[0]
    if cut.rfind(",") > limit * 0.5:          # end a long list at a whole item
        cut = cut[:cut.rfind(",")]
    return cut.rstrip(" ,;:—-")


_NOT_A_FACT = re.compile(r"https?://|\b(roadmap|coming soon|to-?do|work in progress|can'?t|cannot|dataset link|"
                         r"clone (the|this)|install)\b", re.I)


def facts_only(bullets: list[str], limit: int = 7) -> list[str]:
    """Drop links, plans and set-up notes: a resume bullet says what was built."""
    out = [re.sub(r"^[~#>*\s]+", "", b) for b in bullets if not _NOT_A_FACT.search(b)]
    return _uniq([b for b in out if len(b) >= 15])[:limit]


def _uniq(items: list[str]) -> list[str]:
    seen, out = set(), []
    for x in items:
        if x and norm(x) not in seen:
            seen.add(norm(x))
            out.append(x)
    return out


_DATE = r"(?:[A-Za-z]{3,9}\.?\s+)?(?:19|20)\d{2}"


def period(text: str) -> dict:
    m = re.search(rf"({_DATE})(?:\s*(?:-|–|—|to)\s*({_DATE}|present|now|current))?", text or "", re.I)
    if not m:
        return {}
    return {"start": m.group(1), "end": m.group(2).capitalize()} if m.group(2) else {"date": m.group(1)}


# ------------------------------------------------------------------ GitHub
GH_USER = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$")


def github_username(value: str) -> str:
    v = (value or "").strip().rstrip("/")
    m = re.search(r"github\.com/([^/?#\s]+)", v, re.I)
    v = m.group(1) if m else v.lstrip("@")
    if not GH_USER.match(v):
        raise ConnectorError("Enter your GitHub username or profile link, like github.com/your-name.")
    return v


def readme_bullets(md: str) -> list[str]:
    """What the project is (opening paragraphs) and its feature list; setup instructions are skipped."""
    md = re.sub(r"(?s)```.*?(```|$)", "\n", md or "")
    md = re.sub(r"(?s)<!--.*?-->", "", md)
    intro, feats, quotes, para = [], [], [], []
    section, headings = "intro", 0

    def flush():
        text = plain(" ".join(para))
        para.clear()
        if section == "intro" and len(text) >= 40:
            intro.append(text)

    for ln in md.splitlines() + [""]:
        s = ln.strip()
        h = re.match(r"#{1,6}\s+(.*)", s)
        if h:
            flush()
            headings += 1
            t = plain(h.group(1)).lower()
            if re.search(r"feature|highlight|what it does|what you get|key point|result", t):
                section = "features"
            elif headings == 1 or re.search(r"about|overview|introduction|description", t):
                section = "intro"
            else:
                section = "skip"
            continue
        item = re.match(r"(?:[-*+]|\d+\.)\s+(.*)", s)
        if item:
            flush()
            if section == "features" and len(plain(item.group(1))) >= 15:
                feats.append(plain(item.group(1)))
        elif s.startswith(">"):
            q = plain(s.lstrip("> "))
            if section == "intro" and len(q) >= 40:
                quotes.append(q)
        elif not s or s.startswith(("|", "---", "<", "[![", "![")):
            flush()
        else:
            para.append(s)
    lead = [clip(x) for x in (intro or quotes)[:2]]
    return _uniq(lead + [clip(x, 200) for x in feats[:5]])


def pretty_repo(name: str) -> str:
    t = re.sub(r"[-_]+", " ", name).strip()
    return t.title() if t.islower() else t


def fetch_github(value: str, http) -> dict:
    user = github_username(value)
    api = "https://api.github.com"
    hdr = {"Accept": "application/vnd.github+json"}
    try:
        who = http.get_json(f"{api}/users/{user}", headers=hdr)
        repos = http.get_json(f"{api}/users/{user}/repos?per_page=100&sort=pushed", headers=hdr)
    except FetchError as e:
        if e.status == 404:
            raise ConnectorError(f"GitHub has no user called “{user}”.") from e
        if e.status in (403, 429):
            raise ConnectorError("GitHub's hourly limit was reached. Try again in an hour.") from e
        raise ConnectorError("GitHub could not be reached. Try again in a minute.") from e
    projects = []
    own = [r for r in repos if not r.get("fork") and not r.get("private")
           and r["name"].lower() not in (user.lower(), f"{user.lower()}.github.io")]
    for r in own[:MAX_REPOS]:
        try:
            md = http.get(f"https://raw.githubusercontent.com/{user}/{r['name']}/HEAD/README.md").text
        except FetchError:
            md = ""
        bullets = facts_only([clip(r.get("description") or ""), *readme_bullets(md)], 6)
        lang = r.get("language")
        tech = _uniq([{"Jupyter Notebook": "Python"}.get(lang, lang or ""),
                      *[t.replace("-", " ") for t in r.get("topics") or []]])
        projects.append({"name": pretty_repo(r["name"]), "link": f"github.com/{user}/{r['name']}",
                         "date": (r.get("pushed_at") or "")[:4], "tech": tech, "bullets": bullets,
                         "aliases": [r["name"]], "suggest": len(bullets) >= 2})
    contact = {"github": f"github.com/{user}"}
    site = (who.get("blog") or "").strip() or next(
        (r.get("homepage") for r in repos if r["name"].lower() == f"{user.lower()}.github.io"), "") or ""
    if re.match(r"^(https?://)?[\w-]+(\.[\w-]+)+", site) and "linkedin.com" not in site:
        contact["portfolio"] = re.sub(r"^https?://", "", site).rstrip("/")
    contact.update(find_city(who.get("location") or ""))
    return {"address": f"github.com/{user}", "items": {"projects": projects, "contact": contact}}


# ------------------------------------------------------------------ portfolio
_KEYS = {
    "name": ("title", "name", "t", "project", "heading"),
    "text": ("description", "desc", "summary", "s", "subtitle", "tagline", "blurb", "about", "overview"),
    "tech": ("tags", "tech", "stack", "technologies", "techstack", "tools", "skills"),
    "bullets": ("res", "results", "highlights", "bullets", "features", "achievements", "points", "details", "outcomes"),
    "when": ("yr", "year", "date", "dates", "period", "duration", "time"),
    "link": ("url", "link", "href", "github", "repo", "demo", "live", "source"),
}


class _Js:
    """Reads JavaScript array/object literals as data. Expressions become None; nothing is run."""

    def __init__(self, s: str):
        self.s, self.i = s, 0

    def ws(self):
        while True:
            m = re.compile(r"\s+|//[^\n]*|/\*.*?\*/", re.S).match(self.s, self.i)
            if not m:
                return
            self.i = m.end()

    def string(self) -> str:
        q, out = self.s[self.i], []
        self.i += 1
        while self.s[self.i] != q:
            c = self.s[self.i]
            if c == "\\":
                self.i += 1
                e = self.s[self.i]
                if e == "u" and re.match(r"[0-9a-fA-F]{4}", self.s[self.i + 1:self.i + 5]):
                    c = chr(int(self.s[self.i + 1:self.i + 5], 16))
                    self.i += 4
                else:
                    c = {"n": " ", "t": " ", "r": " "}.get(e, e)
            out.append(c)
            self.i += 1
        self.i += 1
        return "".join(out)

    def value(self, depth: int = 0):
        if depth > 12:
            raise ValueError("too deep")
        self.ws()
        c, start = self.s[self.i], self.i
        if c in "\"'`":
            v = self.string()
        elif c == "[":
            v = []
            self.i += 1
            while True:
                self.ws()
                if self.s[self.i] == "]":
                    self.i += 1
                    break
                v.append(self.value(depth + 1))
                self.ws()
                if self.s[self.i] == ",":
                    self.i += 1
        elif c == "{":
            v = {}
            self.i += 1
            while True:
                self.ws()
                if self.s[self.i] == "}":
                    self.i += 1
                    break
                if self.s[self.i] in "\"'":
                    k = self.string()
                else:
                    m = re.compile(r"[\w$]+").match(self.s, self.i)
                    if not m:
                        raise ValueError("not data")
                    k, self.i = m.group(0), m.end()
                self.ws()
                if self.s[self.i] != ":":
                    raise ValueError("not data")
                self.i += 1
                v[k] = self.value(depth + 1)
                self.ws()
                if self.s[self.i] == ",":
                    self.i += 1
        else:
            m = re.compile(r"-?\d+(?:\.\d+)?").match(self.s, self.i)
            v = m.group(0) if m else None
            self.i = m.end() if m else self.i
        self.ws()
        if self.s[self.i] not in ",]}":       # an expression: skip it, its value is unknown
            v = None if self.i == start or c not in "[{" else v
            self.skip()
        return v

    def skip(self):
        depth, end = 0, min(len(self.s), self.i + 20_000)
        while self.i < end:
            c = self.s[self.i]
            if c in "\"'`":
                self.string()
                continue
            if c in "([{":
                depth += 1
            elif c in ")]}":
                if depth == 0:
                    return
                depth -= 1
            elif c == "," and depth == 0:
                return
            self.i += 1
        raise ValueError("not data")


def js_objects(script: str, budget: float = 2.0) -> list[dict]:
    """Objects inside array literals such as `const projects = [{title: ...}, ...]`."""
    out, pos, stop = [], 0, time.monotonic() + budget
    rx = re.compile(r"\[\s*\{")
    while time.monotonic() < stop:
        m = rx.search(script, pos)
        if not m:
            break
        js = _Js(script + ",")
        js.i = m.start()
        try:
            v = js.value()
            out.extend(x for x in v if isinstance(x, dict))
            pos = max(js.i, m.end())
        except (ValueError, IndexError, RecursionError):
            pos = m.end()
    return out


def _pick(o: dict, kind: str):
    low = {k.lower(): v for k, v in o.items()}
    return next((low[k] for k in _KEYS[kind] if low.get(k)), None)


def _project_from_object(o: dict) -> dict | None:
    name, text, tech, bullets = (_pick(o, k) for k in ("name", "text", "tech", "bullets"))
    if not isinstance(name, str) or not 2 <= len(plain(name)) <= 90:
        return None
    text = text if isinstance(text, str) else ""
    tech = [plain(x) for x in tech if isinstance(x, str)] if isinstance(tech, list) else \
        [plain(x) for x in tech.split(",")] if isinstance(tech, str) else []
    bullets = [x for x in bullets if isinstance(x, str)] if isinstance(bullets, list) else []
    if not (tech or bullets) or not (text or bullets):
        return None
    link = _pick(o, "link")
    link = link if isinstance(link, str) else ""
    when = _pick(o, "when")
    p = {"name": plain(name), "tech": _uniq(tech)[:10],
         "bullets": facts_only([clip(text), *[clip(b) for b in bullets]]), "suggest": True,
         "aliases": [link.rstrip("/").split("/")[-1]] if link else [], **period(when if isinstance(when, str) else "")}
    if re.match(r"https?://", link):
        p["link"] = re.sub(r"^https?://(www\.)?", "", link).rstrip("/")
    return p


class _Page(HTMLParser):
    BLOCK = {"h1", "h2", "h3", "h4", "h5", "p", "li"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.blocks: list[tuple[str, str, str]] = []      # (tag, text, first link inside)
        self.scripts: list[str] = []
        self.srcs: list[str] = []
        self.links: list[str] = []
        self._tag, self._buf, self._href, self._mute, self._script = None, [], "", 0, False

    def _flush(self):
        text = re.sub(r"\s+", " ", "".join(self._buf)).strip()
        if self._tag and text:
            self.blocks.append((self._tag, text, self._href))
        self._tag, self._buf, self._href = None, [], ""

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "script":
            self._script = True
            if a.get("src"):
                self.srcs.append(a["src"])
        elif tag in ("style", "svg", "noscript"):
            self._mute += 1
        elif tag in self.BLOCK:
            self._flush()
            self._tag = tag
        elif tag == "a" and a.get("href"):
            self.links.append(a["href"])
            self._href = self._href or a["href"]
            if not self._tag and self.blocks and a["href"].startswith("http"):
                t, x, h = self.blocks[-1]
                self.blocks[-1] = (t, x, h or a["href"])
        elif tag in ("br", "span", "div"):
            self._buf.append(" ")

    def handle_endtag(self, tag):
        if tag == "script":
            self._script = False
        elif tag in ("style", "svg", "noscript"):
            self._mute = max(0, self._mute - 1)
        elif tag == self._tag:
            self._flush()

    def handle_data(self, data):
        if self._script:
            self.scripts.append(data)
        elif not self._mute and self._tag:
            self._buf.append(data)


def html_projects(blocks: list[tuple[str, str, str]]) -> list[dict]:
    """Projects written straight into the page: sub-headings under a 'Projects' / 'Work' heading."""
    out, level, cur = [], 0, None
    for tag, text, href in blocks:
        if tag[0] == "h":
            n = int(tag[1])
            if level and n > level:
                cur = {"name": plain(text)[:90], "tech": [], "bullets": [], "aliases": [], "suggest": True}
                if href.startswith("http"):
                    cur["link"] = re.sub(r"^https?://(www\.)?", "", href).rstrip("/")
                out.append(cur)
            else:
                level = n if re.search(r"\b(projects?|selected work|my work|portfolio|things i)\b", text, re.I) else 0
                cur = None
        elif cur is not None:
            if href.startswith("http") and "link" not in cur:
                cur["link"] = re.sub(r"^https?://(www\.)?", "", href).rstrip("/")
            if len(text) >= 25:
                cur["bullets"].append(clip(text))
            elif tag == "li" and len(cur["tech"]) < 10:
                cur["tech"].append(plain(text))
    for p in out:
        p["bullets"] = facts_only(p["bullets"])
    return [p for p in out if p["bullets"]]


def find_city(text: str) -> dict:
    """'Based in Windsor, Ontario' -> city and province, only for cities we know."""
    for m in re.finditer(r"([A-Z][\w.'-]+(?: [A-Z][\w.'-]+){0,2})\s*,\s*([A-Z][A-Za-z ]+)", text or ""):
        words = m.group(1).split()
        for i in range(len(words)):
            c = " ".join(words[i:])
            if norm(c) in CITIES:
                return {"city": c, "province": CITIES[norm(c)]}
    return {}


def portfolio_url(value: str) -> str:
    v = (value or "").strip()
    v = v if re.match(r"https?://", v, re.I) else f"https://{v}"
    u = urlsplit(v)
    try:
        port = u.port
    except ValueError:
        port = -1
    if not u.hostname or "." not in u.hostname or u.username or port not in (None, 80, 443):
        raise ConnectorError("Enter your portfolio's web address, like your-name.github.io.")
    if re.search(r"(^|\.)linkedin\.com$", u.hostname, re.I):
        raise ConnectorError("LinkedIn doesn't allow apps to read profiles. Enter your own website.")
    return v


def fetch_portfolio(value: str, http) -> dict:
    url = portfolio_url(value)
    try:
        r = http.get(url, headers={"Accept": "text/html"})
    except RobotsDisallowed as e:
        if "unreachable" in str(e):
            raise ConnectorError("Could not open that page. Check the address.") from e
        raise ConnectorError("That site's robots.txt doesn't allow automated reading.") from e
    except Blocked as e:
        raise ConnectorError("That site asks visitors to prove they're human, so it can't be read.") from e
    except FetchError as e:
        raise ConnectorError(f"Could not open that page{f' (error {e.status})' if e.status else ''}. "
                             "Check the address.") from e
    base = getattr(r, "final_url", "") or url
    page = _Page()
    page.feed(r.text)
    page.close()
    page._flush()
    scripts = list(page.scripts)
    host = urlsplit(base).hostname
    for src in [urljoin(base, s) for s in page.srcs if urlsplit(urljoin(base, s)).hostname == host][:3]:
        try:
            scripts.append(http.get(src).text)
        except FetchError:
            continue
    found = html_projects(page.blocks)
    for s in scripts:
        found += [p for p in map(_project_from_object, js_objects(s)) if p]
    projects: list[dict] = []
    for p in found:
        if match(p, projects) is None:
            projects.append(p)
    contact = {"portfolio": re.sub(r"^https?://", "", base).rstrip("/"),
               **find_city(" . ".join(t for _, t, _ in page.blocks))}
    for h in page.links:
        m = re.match(r"https?://(?:www\.)?(linkedin\.com/in/[\w%-]+|github\.com/[\w-]+)/?$", h)
        if m:
            contact.setdefault(m.group(1).split(".")[0], m.group(1))
    return {"address": contact["portfolio"], "items": {"projects": projects[:MAX_REPOS], "contact": contact}}


def read_resume(data: bytes) -> dict:
    from .docs.resume_parse import pdf_to_text
    from .docs.resume_sections import parse_sections
    try:
        s = parse_sections(pdf_to_text(data))
    except Exception as e:
        raise ConnectorError("That PDF could not be read.") from e
    items = {k: s.get(k) or [] for k in ("projects", "experience", "education", "volunteer", "awards", "languages")}
    items["skills"] = [x for v in (s.get("skills") or {}).values() for x in v]
    items["certifications"] = [c["name"] for c in s.get("licences_certifications") or []]
    if not any(items.values()):
        raise ConnectorError("No sections were recognised in that resume.")
    return {"address": "resume.pdf", "items": items}


# ------------------------------------------------------------------ matching and merging
_FILLER = {"app", "ai", "web", "system", "website", "the", "and", "using", "a", "an", "of", "for", "with",
           "project", "based", "platform", "application"}


def _tokens(s: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", norm(re.sub(r"[-_:/&]", " ", s or "")))) - _FILLER


def _same_name(a: str, b: str) -> bool:
    x, y = _tokens(a), _tokens(b)
    if not x or not y:
        return norm(a) == norm(b)
    small = min(x, y, key=len)
    if small <= (x if small is y else y) and any(len(t) >= 4 for t in small):
        return True
    return len(x & y) / len(x | y) >= 0.6


def _names(p: dict) -> list[str]:
    link = (p.get("link") or "").rstrip("/")
    repo = [link.split("/")[-1]] if link.count("/") >= 2 else []
    return [n for n in [p.get("name") or "", *(p.get("aliases") or []), *repo] if n]


def match(item: dict, existing: list[dict], kind: str = "projects") -> int | None:
    """Index of the entry in `existing` that is the same project / job / degree, or None."""
    for i, e in enumerate(existing):
        if kind == "projects":
            if any(_same_name(a, b) for a in _names(item) for b in _names(e)):
                return i
        elif kind == "education":
            if _same_name(item.get("school", ""), e.get("school", "")) and (
                    not item.get("credential") or not e.get("credential")
                    or _tokens(item["credential"]) & _tokens(e["credential"])):
                return i
        else:
            org = "organization" if kind == "volunteer" else "company"
            if _same_name(item.get("title", ""), e.get("title", "")) and (
                    not item.get(org) or not e.get(org) or _same_name(item[org], e[org])):
                return i
    return None


def _known_skills(master: dict) -> set[str]:
    from .docs.resume_sections import skill_names
    s = master.get("skills") or {}
    s = s if isinstance(s, dict) else {"Skills": s}
    return {norm(x) for x in skill_names(s)} | {norm(x) for v in s.values() for x in v or []}


def _new_bullets(item: dict, target: dict) -> list[str]:
    have = [_tokens(b) for b in target.get("bullets") or []]
    out = []
    for b in item.get("bullets") or []:
        t = _tokens(b)
        if t and not any(len(t & h) / min(len(t), len(h)) >= 0.55 for h in have if h):
            out.append(b)
            have.append(t)
    return out


def review(items: dict, master: dict) -> list[dict]:
    """Rows for the review form: only what the master resume doesn't already have."""
    rows = []
    for kind in ("projects", "experience", "education", "volunteer"):
        for i, x in enumerate(items.get(kind) or []):
            at = match(x, master.get(kind) or [], kind)
            row = {"id": f"{kind}:{i}", "kind": kind, "item": x, "on": x.get("suggest", True), "into": None,
                   "title": x.get("name") or ", ".join(v for v in (
                       x.get("title") or x.get("credential"), x.get("company") or x.get("school") or x.get("organization")) if v)}
            if at is not None:
                e = master[kind][at]
                fresh = _new_bullets(x, e) if kind != "education" else []
                if not fresh and not (kind == "projects" and x.get("link") and not e.get("link")):
                    continue
                row.update(into=e.get("name") or e.get("title"), item={**x, "bullets": fresh}, on=True)
            rows.append(row)
    known = _known_skills(master)
    skills = list(items.get("skills") or []) + [t for p in items.get("projects") or [] if p.get("suggest", True)
                                                for t in p.get("tech") or []]
    for s in _uniq(skills):
        if norm(s) not in known:
            rows.append({"id": f"skills:{s}", "kind": "skills", "title": s, "item": {}, "on": True, "into": None})
    certs = [_tokens(c.get("name", "") if isinstance(c, dict) else str(c))
             for c in master.get("licences_certifications") or []]
    for c in items.get("certifications") or []:
        t = _tokens(c)
        if t and not any(t <= h or h <= t for h in certs if h):
            rows.append({"id": f"certifications:{c}", "kind": "certifications", "title": c, "item": {}, "on": True, "into": None})
    for kind in ("awards", "languages"):
        have = {norm(str(a)) for a in master.get(kind) or []}
        rows += [{"id": f"{kind}:{a}", "kind": kind, "title": a, "item": {}, "on": True, "into": None}
                 for a in items.get(kind) or [] if norm(a) not in have]
    contact = master.get("contact") or {}
    for k, v in (items.get("contact") or {}).items():
        if v and k != "province" and not contact.get(k):
            shown = f"{v}, {items['contact']['province']}" if k == "city" and items["contact"].get("province") else v
            rows.append({"id": f"contact:{k}", "kind": "contact", "title": shown, "label": k, "item": {}, "on": True, "into": None})
    return rows


def apply_items(items: dict, chosen: set[str], master: dict, source: str) -> int:
    """Copy the ticked review rows into `master` (changed in place). Returns how many were added."""
    n = 0
    for row in review(items, master):
        if row["id"] not in chosen:
            continue
        kind, x = row["kind"], row["item"]
        if kind in ("projects", "experience", "education", "volunteer"):
            entries = master.get(kind) or []
            master[kind] = entries
            at = match(x, entries, kind)        # looked up again: an earlier tick may have added it
            if at is None:
                entries.append({k: v for k, v in {**x, "source": source}.items()
                                if k not in ("aliases", "suggest") and v not in ("", None, [])})
            else:
                e = entries[at]
                fresh = _new_bullets(x, e)
                if fresh:
                    e["bullets"] = list(e.get("bullets") or []) + fresh
                    e.setdefault("added_from", {}).setdefault(source, []).extend(fresh)
                if x.get("link") and not e.get("link"):
                    e["link"] = x["link"]
                if x.get("tech"):
                    e["tech"] = _uniq([*(e.get("tech") or []), *x["tech"]])[:10]
        elif kind == "skills":
            s = master.get("skills") or {}
            s = s if isinstance(s, dict) else {"Skills": list(s)}
            master["skills"] = s
            s.setdefault("Also used", []).append(row["title"])
        elif kind == "certifications":
            master["licences_certifications"] = [*(master.get("licences_certifications") or []),
                                                 {"name": row["title"], "source": source}]
        elif kind == "contact":
            c = master.setdefault("contact", {})
            c[row["label"]] = items["contact"][row["label"]]
            if row["label"] == "city" and items["contact"].get("province"):
                c["province"] = items["contact"]["province"]
        else:
            master[kind] = [*(master.get(kind) or []), row["title"]]
        n += 1
    return n


def remove_source(master: dict, source: str) -> int:
    """Take out the entries and bullets that `apply_items` added for this source."""
    n = 0
    for kind in ("projects", "experience", "education", "volunteer", "licences_certifications"):
        keep = []
        for e in master.get(kind) or []:
            if isinstance(e, dict) and e.get("source") == source:
                n += 1
                continue
            if isinstance(e, dict) and source in (e.get("added_from") or {}):
                gone = e["added_from"].pop(source)
                e["bullets"] = [b for b in e.get("bullets") or [] if b not in gone]
                if not e["added_from"]:
                    del e["added_from"]
                n += len(gone)
            keep.append(e)
        if kind in master:
            master[kind] = keep
    return n


# ------------------------------------------------------------------ storage
def load(p: Profile) -> dict:
    f = p.path("connections.json")
    try:
        d = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
    except ValueError:
        d = {}
    return d if isinstance(d, dict) else {}


def save(p: Profile, data: dict) -> None:
    p.path("connections.json").write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


def remember(p: Profile, source: str, found: dict) -> None:
    d = load(p)
    d[source] = {**found, "read_at": now_iso()}
    save(p, d)


def write_master(p: Profile, master: dict) -> None:
    """Save the master resume, keeping the previous version next to it."""
    f = p.path("master_resume.yaml")
    if f.exists():
        p.path("master_resume.previous.yaml").write_bytes(f.read_bytes())
    dump_yaml(master, f)


def read_master(p: Profile) -> dict:
    return load_yaml(p.path("master_resume.yaml")) or {}

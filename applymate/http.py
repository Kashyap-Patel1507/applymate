"""Polite HTTP client.

* 1 request/second per host (configurable), thread-safe
* robots.txt checked per host before every request (cached); unreachable robots (429/5xx)
  => treated as "disallow for now" per RFC 9309
* exponential backoff on 429/5xx/connection errors, honours Retry-After
* ETag / If-Modified-Since conditional GETs backed by a small SQLite cache
* captcha / bot-challenge pages are detected and reported as Blocked (never bypassed)
"""
from __future__ import annotations

import json
import random
import re
import sqlite3
import threading
import time
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

import requests

from .logging_setup import get_logger

log = get_logger("http")


class FetchError(Exception):
    """Request failed after retries."""

    def __init__(self, msg: str, status: int | None = None):
        super().__init__(msg)
        self.status = status


class RobotsDisallowed(FetchError):
    """robots.txt forbids this URL for our user agent."""


class Blocked(FetchError):
    """The server answered with a captcha / bot challenge. We stop; we never bypass."""


@dataclass
class Response:
    url: str
    status: int
    text: str
    headers: dict
    from_cache: bool = False
    not_modified: bool = False
    final_url: str = ""              # after redirects

    def json(self) -> Any:
        return json.loads(self.text)


# Hosts under these domains share one rate limiter (one CDN / one provider), so many tenants
# of the same ATS are never hit in parallel.
SHARED_DOMAINS = ("myworkdayjobs.com", "myworkdaysite.com", "icims.com", "taleo.net",
                  "successfactors.com", "successfactors.eu", "oraclecloud.com", "ultipro.com",
                  "dayforcehcm.com", "bamboohr.com", "eightfold.ai")


# Providers that ask for a slower pace than the usual one request per second (seconds between requests).
SLOWER = {"myworkdayjobs.com": 2.0, "myworkdaysite.com": 2.0}
COOL_FIRST, COOL_MAX = 300, 3600      # after "too many requests": leave the provider alone for 5 minutes, up to 1 hour
CAREFUL, CAREFUL_FOR = 5.0, 86400     # a provider that refused us gets one request per 5 seconds for the next day


def rate_key(host: str) -> str:
    h = host.lower().split(":")[0]
    for d in SHARED_DOMAINS:
        if h == d or h.endswith("." + d):
            return d
    return h


def cool_key(host: str) -> str:
    """Who gets left alone after "too many requests". Workday counts per data centre (wd3, wd5...), so one that refuses
    doesn't stop the others. The pace stays shared: all of them together get one request every two seconds."""
    m = re.search(r"(?:^|\.)(wd\d+\.(?:myworkdayjobs|myworkdaysite)\.com)$", host.lower().split(":")[0])
    return m.group(1) if m else rate_key(host)


CHALLENGE_MARKERS = ("captcha-box", "cf-challenge", "challenge-platform", "g-recaptcha",
                     "hcaptcha", "px-captcha", "are you a robot", "verify you are human")


def looks_like_challenge(text: str) -> bool:
    low = text[:20000].lower()
    return any(m in low for m in CHALLENGE_MARKERS)


class HttpClient:
    def __init__(self, user_agent: str, min_interval: float = 1.0, timeout: float = 30,
                 max_retries: int = 4, backoff_base: float = 2.0,
                 max_retry_after: float = 120, respect_robots: bool = True,
                 robots_cache_hours: float = 24, cache_path: Path | None = None,
                 session: requests.Session | None = None, sleep=time.sleep):
        self.user_agent = user_agent
        self.min_interval = min_interval
        self.timeout = timeout
        self.max_retries = max_retries
        self.backoff_base = backoff_base
        self.max_retry_after = max_retry_after
        self.respect_robots = respect_robots
        self.robots_ttl = robots_cache_hours * 3600
        self.session = session or requests.Session()
        self.session.headers.update({"User-Agent": user_agent,
                                     "Accept-Language": "en-CA,en;q=0.9"})
        self._sleep = sleep
        self._host_locks: dict[str, threading.Lock] = {}
        self._host_last: dict[str, float] = {}
        self._robots: dict[str, tuple[float, RobotFileParser | None, str]] = {}
        self._cooling: dict[str, tuple[float, float]] = {}      # provider -> (until, length of the pause)
        self._refused: dict[str, float] = {}                    # provider -> when it last refused (wall clock)
        self._eased: set[str] = set()                           # its pause was already shortened since then
        self._global = threading.Lock()
        self._cache_path = cache_path
        self._cache_lock = threading.Lock()
        if cache_path:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            with sqlite3.connect(cache_path) as c:
                c.execute("CREATE TABLE IF NOT EXISTS http_cache (key TEXT PRIMARY KEY, etag TEXT,"
                          " last_modified TEXT, body TEXT, status INTEGER, fetched_at REAL)")
                c.execute("CREATE TABLE IF NOT EXISTS cooling (key TEXT PRIMARY KEY, until REAL, pause REAL, refused REAL)")
                c.execute("CREATE TABLE IF NOT EXISTS robots (base TEXT PRIMARY KEY, at REAL, note TEXT, body TEXT)")
                now = time.time()                # a restart must not forget who asked for a pause, nor ask for the rules again
                for key, until, pause, refused in c.execute("SELECT key, until, pause, refused FROM cooling"):
                    self._cooling[key] = (time.monotonic() + min(COOL_MAX, max(0.0, until - now)), min(COOL_MAX, pause))
                    self._refused[key] = min(now, refused)
                for base, at, note, body in c.execute("SELECT base, at, note, body FROM robots WHERE at > ?", (now - self.robots_ttl,)):
                    rp = None
                    if body is not None:
                        rp = RobotFileParser()
                        rp.parse(body.splitlines())
                    self._robots[base] = (at, rp, note)

    @classmethod
    def from_settings(cls, settings, **kw) -> "HttpClient":
        h = settings["http"]
        return cls(user_agent=h["user_agent"], min_interval=h["min_interval_seconds"],
                   timeout=h["timeout_seconds"], max_retries=h["max_retries"],
                   backoff_base=h["backoff_base_seconds"],
                   max_retry_after=h["max_retry_after_seconds"],
                   respect_robots=h["respect_robots"], robots_cache_hours=h["robots_cache_hours"],
                   cache_path=settings.data_dir / "http_cache.db", **kw)

    # ------------------------------------------------------------------ rate limiting
    def _host_lock(self, host: str) -> threading.Lock:
        with self._global:
            return self._host_locks.setdefault(host, threading.Lock())

    def _wait_turn(self, host: str, extra: float = 0.0) -> None:
        last = self._host_last.get(host, 0.0)
        pace = max(self.min_interval, SLOWER.get(host, 0.0)) if self.min_interval else 0.0
        wait = pace + extra - (time.monotonic() - last)
        if wait > 0:
            self._sleep(wait)
        self._host_last[host] = time.monotonic()

    def cooling(self, host: str) -> float:
        """Seconds this provider should still be left alone after telling us to slow down."""
        return max(0.0, self._cooling.get(cool_key(host), (0.0, 0.0))[0] - time.monotonic())

    def next_ready(self, domain: str) -> float:
        """Seconds until the first paused part of a provider may be asked again; 0 when nothing is paused."""
        left = [self.cooling(k) for k in list(self._cooling) if k == domain or k.endswith("." + domain)]
        return min((x for x in left if x > 0), default=0.0)

    def _cool(self, host: str) -> None:
        """A pause for a provider shared by many employers: each "too many requests" doubles it."""
        key = cool_key(host)
        if rate_key(host) in SHARED_DOMAINS and not self.cooling(host):
            pause = min(COOL_MAX, self._cooling.get(key, (0.0, COOL_FIRST / 2))[1] * 2)
            self._cooling[key] = (time.monotonic() + pause, pause)
            self._refused[key] = time.time()
            self._eased.discard(key)
            self._keep_cooling(key)
            log.info("cooling down", extra={"data": {"host": key, "seconds": pause}})

    def _keep_cooling(self, key: str) -> None:
        if self._cache_path:
            until, pause = self._cooling[key]
            with self._cache_lock, sqlite3.connect(self._cache_path) as c:
                c.execute("INSERT OR REPLACE INTO cooling VALUES (?,?,?,?)",
                          (key, time.time() + max(0.0, until - time.monotonic()), pause, self._refused.get(key, 0.0)))

    def _careful(self, key: str) -> None:
        """Extra room between requests to a provider that refused us lately. Waited for outside the shared limiter,
        so its neighbours aren't held up."""
        if self.min_interval and time.time() - self._refused.get(key, 0.0) < CAREFUL_FOR:
            with self._host_lock("careful:" + key):
                wait = CAREFUL - (time.monotonic() - self._host_last.get("careful:" + key, 0.0))
                if wait > 0:
                    self._sleep(wait)
                self._host_last["careful:" + key] = time.monotonic()
            if self.cooling(key):                # refused someone else while this one waited
                raise Blocked(f"{key} asked us to slow down; trying again later", 429)

    # ------------------------------------------------------------------ robots.txt
    def robots_status(self, url: str) -> tuple[bool, str]:
        """Return (allowed, reason)."""
        if not self.respect_robots:
            return True, "robots checking disabled"
        parts = urlsplit(url)
        base = f"{parts.scheme}://{parts.netloc}"
        cached = self._robots.get(base)
        ttl = self.robots_ttl if cached and (cached[1] is not None or cached[2].startswith("allow")) else 900
        if cached and "HTTP 429" in cached[2]:
            ttl = 60                             # the pause below decides when to ask again
        if not cached or time.time() - cached[0] > ttl:
            rp, note = self._load_robots(base)
            cached = (time.time(), rp, note)
            self._robots[base] = cached
            if self._cache_path and (rp is not None or note.startswith("allow")):
                with self._cache_lock, sqlite3.connect(self._cache_path) as c:
                    c.execute("INSERT OR REPLACE INTO robots VALUES (?,?,?,?)", (base, cached[0], note, getattr(rp, "source", None)))
        _, rp, note = cached
        if rp is None:
            if note.startswith("allow"):
                return True, note
            return False, note
        ok = rp.can_fetch(self.user_agent, url)
        return ok, ("allowed by robots.txt" if ok else f"disallowed by {base}/robots.txt")

    def _load_robots(self, base: str) -> tuple[RobotFileParser | None, str]:
        host = rate_key(urlsplit(base).netloc)
        self._careful(cool_key(urlsplit(base).netloc))
        lock = self._host_lock(host)
        r = None
        for attempt in range(3):
            with lock:
                self._wait_turn(host, 0 if attempt == 0 else self._backoff(attempt + 1))
                try:
                    r = self.session.get(base + "/robots.txt", timeout=self.timeout,
                                         allow_redirects=True)
                except requests.RequestException as e:
                    return None, f"robots.txt unreachable ({type(e).__name__}); not fetching"
            if r.status_code != 429 or host in SHARED_DOMAINS:       # asking again at once only makes it worse
                break
        if r.status_code in (401, 403, 404, 410) or (400 <= r.status_code < 500 and r.status_code != 429):
            return None, f"allow (robots.txt HTTP {r.status_code})"
        if r.status_code == 429:
            self._cool(urlsplit(base).netloc)
        if r.status_code == 429 or r.status_code >= 500:
            return None, f"robots.txt HTTP {r.status_code}; treated as disallow for now"
        body = r.text
        if "<html" in body[:500].lower():
            # Some hosts serve an HTML page at /robots.txt: no valid rules => allow
            if looks_like_challenge(body):
                return None, "robots.txt returned a bot challenge; not fetching"
            return None, "allow (robots.txt is not a robots file)"
        rp = RobotFileParser()
        rp.parse(body.splitlines())
        rp.source = body
        return rp, "parsed"

    # ------------------------------------------------------------------ cache
    def _cache_get(self, key: str):
        if not self._cache_path:
            return None
        with self._cache_lock, sqlite3.connect(self._cache_path) as c:
            return c.execute("SELECT etag, last_modified, body, status FROM http_cache WHERE key=?",
                             (key,)).fetchone()

    def _cache_put(self, key: str, etag, lm, body: str, status: int) -> None:
        if not self._cache_path:
            return
        with self._cache_lock, sqlite3.connect(self._cache_path) as c:
            c.execute("INSERT OR REPLACE INTO http_cache VALUES (?,?,?,?,?,?)",
                      (key, etag, lm, body, status, time.time()))

    # ------------------------------------------------------------------ request
    def request(self, method: str, url: str, *, params: dict | None = None,
                json_body: Any = None, data: Any = None, headers: dict | None = None,
                conditional: bool = False, check_robots: bool = True) -> Response:
        host, key = rate_key(urlsplit(url).netloc), cool_key(urlsplit(url).netloc)
        if self.cooling(key):
            raise Blocked(f"{url}: {key} asked us to slow down; trying again later", 429)
        if check_robots:
            ok, why = self.robots_status(url)
            if not ok:
                raise RobotsDisallowed(f"{url}: {why}")
        hdrs = {"Accept": "application/json, text/html;q=0.9, */*;q=0.5"}
        hdrs.update(headers or {})
        cache_key = None
        cached = None
        if conditional and method.upper() == "GET":
            cache_key = url + ("?" + json.dumps(params, sort_keys=True) if params else "")
            cached = self._cache_get(cache_key)
            if cached:
                if cached[0]:
                    hdrs["If-None-Match"] = cached[0]
                if cached[1]:
                    hdrs["If-Modified-Since"] = cached[1]
        attempt = 0
        extra_wait = 0.0
        last_err = ""
        while True:
            self._careful(key)
            lock = self._host_lock(host)
            with lock:
                self._wait_turn(host, extra_wait)
                try:
                    r = self.session.request(method, url, params=params, json=json_body, data=data,
                                             headers=hdrs, timeout=self.timeout)
                except requests.RequestException as e:
                    r = None
                    last_err = redact(f"{type(e).__name__}: {e}")
            if r is not None:
                if r.status_code == 304 and cached:
                    return Response(url, 200, cached[2], dict(r.headers), from_cache=True,
                                    not_modified=True)
                if r.status_code < 400:
                    if key in self._cooling and key not in self._eased and not self.cooling(key):
                        self._eased.add(key)     # recovering: the next pause is shorter, once, not with every answer
                        self._cooling[key] = (0.0, max(COOL_FIRST / 2, self._cooling[key][1] / 2))
                        self._keep_cooling(key)
                    if looks_like_challenge(r.text) and "json" not in r.headers.get("content-type", ""):
                        raise Blocked(f"{url}: bot challenge page returned; skipping", r.status_code)
                    if cache_key:
                        self._cache_put(cache_key, r.headers.get("ETag"),
                                        r.headers.get("Last-Modified"), r.text, r.status_code)
                    return Response(url, r.status_code, r.text, dict(r.headers), final_url=getattr(r, "url", url) or url)
                if r.status_code in (429, 500, 502, 503, 504):
                    last_err = f"HTTP {r.status_code}"
                    ra = _retry_after_seconds(r.headers.get("Retry-After"))
                    if ra is not None and ra > self.max_retry_after:
                        raise FetchError(f"{url}: Retry-After {ra:.0f}s exceeds limit", r.status_code)
                    if r.status_code == 429 and ra is None and host in SHARED_DOMAINS and not looks_like_challenge(r.text):
                        self._cool(key)
                        raise Blocked(f"{url}: HTTP 429, too many requests; leaving {key} alone for a while", 429)
                    if r.status_code == 429 and ra is None and looks_like_challenge(r.text):
                        self._cool(key)
                        raise Blocked(f"{url}: HTTP 429 with captcha/bot challenge; not bypassing",
                                      429)
                    extra_wait = ra if ra is not None else self._backoff(attempt)
                else:
                    raise FetchError(f"{url}: HTTP {r.status_code}", r.status_code)
            else:
                extra_wait = self._backoff(attempt)
            attempt += 1
            if attempt > self.max_retries:
                if r is not None and r.status_code == 429:
                    self._cool(key)
                raise FetchError(f"{url}: giving up after {attempt} attempts ({last_err})",
                                 getattr(r, "status_code", None))
            log.info("retrying", extra={"data": {"url": url, "attempt": attempt,
                                                 "wait": round(extra_wait, 1), "err": last_err}})

    def _backoff(self, attempt: int) -> float:
        return self.backoff_base * (2 ** attempt) + random.uniform(0, 0.5)

    def get(self, url: str, **kw) -> Response:
        return self.request("GET", url, **kw)

    def post(self, url: str, **kw) -> Response:
        return self.request("POST", url, **kw)

    def get_json(self, url: str, **kw) -> Any:
        return self.get(url, **kw).json()

    def post_json(self, url: str, body: Any, **kw) -> Any:
        hdrs = {"Content-Type": "application/json"}
        hdrs.update(kw.pop("headers", {}) or {})
        return self.post(url, json_body=body, headers=hdrs, **kw).json()


_SECRET_RX = re.compile(r"((?:app_?key|api_?key|app_id|token|secret)=)[^&\s'\"]+", re.I)


def redact(text: str) -> str:
    """Blank out credentials that some APIs take as query parameters, before logging."""
    return _SECRET_RX.sub(r"\1***", text or "")


def _retry_after_seconds(value: str | None) -> float | None:
    if not value:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        pass
    try:
        dt = parsedate_to_datetime(value)
        return max(0.0, dt.timestamp() - time.time())
    except (TypeError, ValueError):
        return None

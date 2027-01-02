"""Continuous scanning: every source gets its own loop, so quick job systems are re-read every few
minutes and a slow one (Workday, Oracle...) never holds the others up.

All loops share one HttpClient, so the per-host limit (1 request/second) and robots.txt rules hold
exactly as in a normal fetch. Intervals: config.yaml -> fetch -> watch.
"""
from __future__ import annotations

import os
import threading
import time

import click

from .adapters import AGGREGATORS
from .config import Settings, load_companies
from .db import DB
from .http import HttpClient
from .logging_setup import get_logger
from .pipeline import run_fetch, select_boards

log = get_logger("watch")
_NOTIFY_LOCK = threading.Lock()
PROVIDERS = {"workday": ("myworkdayjobs.com", "myworkdaysite.com"), "icims": ("icims.com",), "taleo": ("taleo.net",),
             "oracle": ("oraclecloud.com",), "successfactors": ("successfactors.com", "successfactors.eu")}


class AlreadyRunning(Exception):
    pass


def acquire_lock(settings: Settings):
    """Only one scanner per data folder. Keep the returned file open; the OS frees it on exit."""
    try:
        import fcntl
    except ImportError:                                  # Windows: no lock available
        return None
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    f = open(settings.data_dir / "watch.lock", "w")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        raise AlreadyRunning("another scanner is already running on this data folder") from None
    return f


def sources(settings: Settings) -> list[str]:
    return sorted({b["ats"] for _, b in select_boards(settings, load_companies(settings))})


def interval_minutes(settings: Settings, source: str) -> float:
    every = settings.get("fetch", "watch", "every_minutes", default={}) or {}
    fallback = 360 if source in AGGREGATORS else 30
    return max(5.0, float(every.get(source, fallback if source in AGGREGATORS else every.get("default", fallback))))


def scan_once(settings: Settings, db: DB, http: HttpClient, source: str) -> dict:
    from .notify import notify_after_run
    # a pass cut short by a pause carries on with the boards it didn't reach, without reading the others again
    rr = run_fetch(settings, db, http, source=source, fresh_minutes=interval_minutes(settings, source) * 0.8)
    with _NOTIFY_LOCK:                                   # two loops must not send the same alert
        notify_after_run(settings, db, rr)
    return rr.totals()


def _loop(settings, db, http, source, stop) -> None:
    while not stop.is_set():
        started = time.monotonic()
        try:
            t = scan_once(settings, db, http, source)
            click.echo(f"[{time.strftime('%H:%M:%S')}] {source}: {t['new']} new, {t['closed']} closed, "
                       f"{t['fetched']} read in {time.monotonic() - started:.0f}s"
                       + (f", {t['errors']} errors" if t["errors"] else ""))
        except Exception:                                # keep going; the next pass retries
            log.exception("scan failed: %s", source)
            click.echo(f"[{time.strftime('%H:%M:%S')}] {source}: scan failed (see logs), will retry")
        wait = interval_minutes(settings, source) * 60 - (time.monotonic() - started)
        pause = min((x for x in map(http.next_ready, PROVIDERS.get(source, ())) if x), default=0.0) if http else 0.0
        if pause:                                        # cut short: carry on as soon as the provider allows it
            click.echo(f"[{time.strftime('%H:%M:%S')}] {source}: asked to slow down, continuing in {pause / 60:.0f} min")
            wait = pause + 5
        stop.wait(max(60.0, wait))


def _link_loop(settings, db, http, stop) -> None:
    from .linkcheck import check_links
    while not stop.wait(3600):
        try:
            check_links(db, http, limit=int(settings.get("link_check", "per_run", default=150)),
                        every_days=float(settings.get("link_check", "every_days", default=3)))
        except Exception:
            log.exception("link check failed")


def _ai_loop(settings, db, stop) -> None:
    """Claude judges the titles of new jobs, beside the scans so that it never holds them up."""
    from .ai_match import judge, on
    from .docs.llm import LLMUnavailable
    from .profiles import list_profiles
    wait = 20.0
    while not stop.wait(wait):
        wait = 300.0
        try:
            for p in list_profiles(settings) if on(settings) else []:
                n = judge(settings, db, p)
                if n:
                    click.echo(f"[{time.strftime('%H:%M:%S')}] matching: {n} job titles judged by meaning")
        except LLMUnavailable as e:                      # a limit was reached, or nobody is signed in
            log.warning("titles not judged", extra={"data": {"err": str(e)[:200]}})
            wait = 1800.0
        except Exception:
            log.exception("judging titles failed")


def watch(settings: Settings, db: DB, stop: threading.Event | None = None, parent: int | None = None) -> None:
    """Scan until `stop` is set, or until the process that started us (`parent`) is gone."""
    stop = stop or threading.Event()
    lock = acquire_lock(settings)
    try:
        http = HttpClient.from_settings(settings)
        srcs = sources(settings)
        click.echo("Scanning continuously: " + ", ".join(
            f"{s} ({interval_minutes(settings, s):.0f} min)" for s in srcs))
        for s in srcs:
            threading.Thread(target=_loop, args=(settings, db, http, s, stop), daemon=True, name=s).start()
        if settings.get("link_check", "enabled", default=True):
            threading.Thread(target=_link_loop, args=(settings, db, http, stop), daemon=True).start()
        threading.Thread(target=_ai_loop, args=(settings, db, stop), daemon=True, name="ai").start()
        while not stop.wait(5):
            if parent and os.getppid() != parent:
                stop.set()
    finally:
        if lock:
            lock.close()

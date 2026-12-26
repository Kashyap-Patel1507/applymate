"""Continuous scanning: intervals, one scanner at a time, one bad source doesn't stop the rest."""
import threading
import time

import pytest

from applymate import watch as w


def test_intervals(settings):
    settings.raw.setdefault("fetch", {})["watch"] = {"every_minutes": {"default": 40, "lever": 10, "ashby": 1}}
    assert [w.interval_minutes(settings, s) for s in ("lever", "workday", "ashby", "adzuna")] == [10, 40, 5, 360]


def test_only_one_scanner(settings):
    lock = w.acquire_lock(settings)
    with pytest.raises(w.AlreadyRunning):
        w.acquire_lock(settings)
    lock.close()
    w.acquire_lock(settings).close()


def test_every_source_is_scanned_even_if_one_fails(settings, db, monkeypatch):
    seen, stop = [], threading.Event()

    def scan(_s, _d, _h, source):
        seen.append(source)
        if source == "lever":
            raise RuntimeError("boom")
        return {"new": 1, "closed": 0, "fetched": 1, "errors": 0}
    monkeypatch.setattr(w, "sources", lambda s: ["ashby", "lever", "workday"])
    monkeypatch.setattr(w, "scan_once", scan)
    t = threading.Thread(target=w.watch, args=(settings, db, stop))
    t.start()
    for _ in range(100):
        if len(seen) == 3:
            break
        time.sleep(0.02)
    stop.set()
    t.join(10)
    assert sorted(seen) == ["ashby", "lever", "workday"] and not t.is_alive()

"""Fetch pipeline: adapters -> details (new/changed only) -> classify -> store (dedup) ->
lifecycle (closed jobs) -> health report -> per-profile scoring."""
from __future__ import annotations

import json
import threading
from datetime import datetime, timedelta, timezone
import traceback
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field

from .adapters import AGGREGATORS, AdapterError, FetchContext, get_adapter
from .classify import classify, is_canada, parse_location
from .config import Settings, load_companies, load_fields, save_companies
from .db import DB
from .http import Blocked, FetchError, HttpClient, RobotsDisallowed
from .keywords import extract_keywords
from .logging_setup import get_logger
from .matching import ProfileMatcher
from .profiles import Profile, list_profiles
from .store import (close_missing, company_key, have_detail, listing_sig, mark_skipped, read_jd, shown, touch_source,
                    upsert_job, was_skipped)
from .util import norm, now_iso, today

log = get_logger("pipeline")
_COMPANIES_LOCK = threading.Lock()          # several sources may be fetched at once (watch.py)
_SCORE_LOCK = threading.Lock()


@dataclass
class BoardStats:
    source: str
    company: str
    board: str
    fetched: int = 0
    new: int = 0
    updated: int = 0
    closed: int = 0
    kept: int = 0
    errors: int = 0
    status: str = "ok"
    error_msg: str = ""
    new_ids: list[int] = field(default_factory=list)
    updated_ids: list[int] = field(default_factory=list)


@dataclass
class RunResult:
    run_id: int
    boards: list[BoardStats]
    new_job_ids: list[int]
    updated_job_ids: list[int]
    started_at: str
    finished_at: str = ""
    link_check: dict | None = None

    def totals(self) -> dict:
        return {k: sum(getattr(b, k) for b in self.boards)
                for k in ("fetched", "new", "updated", "closed", "kept", "errors")}


def profile_keywords(profiles: list[Profile], extra: list[str] | None = None) -> list[str]:
    kws: list[str] = list(extra or [])
    for p in profiles:
        kws.extend(p.data.get("target_titles") or [])
    seen, out = set(), []
    for k in kws:
        n = norm(k)
        if n and n not in seen:
            seen.add(n)
            out.append(k)
    return out


def select_boards(settings: Settings, companies: list[dict], company: str | None = None,
                  source: str | None = None, include_aggregators: bool = True):
    for c in companies:
        if company and norm(company) not in (norm(c["name"]), norm(c.get("key", ""))) \
                and norm(company) not in norm(c["name"]):
            continue
        c.setdefault("key", company_key(c["name"]))
        for b in c.get("boards") or []:
            ats = b.get("ats")
            if not ats or (source and ats != source) or not settings.source_enabled(ats):
                continue
            if b.get("disabled"):
                continue
            yield c, b
    if include_aggregators and not company:
        for name in AGGREGATORS:
            if source and source != name:
                continue
            if settings.get("aggregators", name, "enabled", default=False):
                yield {"name": name.title(), "key": name}, {"ats": name}


def oldest_first(db: DB, boards) -> list[tuple[dict, dict]]:
    """The boards read longest ago come first, so a scan cut short by a rate limit or a restart
    carries on where the last one stopped. A board that was tried and refused goes to the back of
    the line, so it can't hold up the others."""
    boards = list(boards)
    read = {r["board_key"]: r["t"] or "" for r in db.q(
        "SELECT board_key, MAX(last_seen) AS t FROM job_sources GROUP BY board_key")}
    done = {r["k"]: r["t"] or "" for r in db.q(
        "SELECT h.source||':'||h.company||':'||h.board AS k, MAX(r.finished_at) AS t FROM health h"
        " JOIN runs r ON r.id=h.run_id WHERE COALESCE(h.error_msg,'') NOT LIKE '%asked us to slow down%' GROUP BY 1")}   # those were never tried

    def last_read(cb) -> str:
        c, b = cb
        a = get_adapter(b["ats"])
        return max(read.get(a.board_key(c, b), ""), done.get(f"{b['ats']}:{c['name']}:{a.board_id(b)}", ""))
    return sorted(boards, key=last_read)


def due(db: DB, boards, fresh_minutes: float) -> list[tuple[dict, dict]]:
    """Leave out boards read within `fresh_minutes`, and ones that failed three times in a row and were tried today."""
    row = {r["board_key"]: r for r in db.q("SELECT board_key, last_status, needs_fixing,"
                                           " (julianday('now') - julianday(last_run_at)) * 1440 AS age FROM board_health")}

    def wanted(cb) -> bool:
        c, b = cb
        r = row.get(f"{b['ats']}:{c['name']}:{get_adapter(b['ats']).board_id(b)}")
        if not r or r["age"] is None:
            return True
        return r["age"] >= (1440 if r["needs_fixing"] else fresh_minutes if r["last_status"] == "ok" else 0)
    return [x for x in boards if wanted(x)]


def set_aside_unconfirmed(db: DB, board_keys: list[str], days: float) -> int:
    """Jobs of a site that can't be read any more, last seen there more than `days` ago, may be long gone. They leave the
    lists until the site lists them again (the same state as a job seen only on a job board)."""
    n = 0
    with db.tx() as conn:
        for k in board_keys:
            n += conn.execute("UPDATE jobs SET status='unverified' WHERE status='open' AND julianday('now') - julianday(last_seen) > ?"
                              " AND id IN (SELECT job_id FROM job_sources WHERE board_key=? AND active=1)", (days, k)).rowcount
    return n


def scan_countries(settings: Settings) -> list[str]:
    """The countries whose jobs are read; empty: every country. Normally the ones people picked in their profiles, so a new
    person's country is added by itself."""
    from .world import country_name
    want = settings.get("fetch", "countries", default="profiles")
    if want == "profiles":
        picked = [p.data.get("countries") or [] for p in list_profiles(settings)]
        want = [] if not all(picked) else [c for cs in picked for c in cs]      # someone is open to every country
    return sorted({country_name(str(c)) or str(c) for c in want or []})


def elsewhere(raw, only: list[str]) -> bool:
    """Does the employer's list place this job for certain in other countries?"""
    found = [parse_location(x).country for x in raw.locations or [] if x]
    return bool(found) and all(found) and not {*found} & {*only}


def run_fetch(settings: Settings, db: DB, http: HttpClient | None = None, *,
              company: str | None = None, source: str | None = None,
              profile_ids: list[str] | None = None, dry_run: bool = False,
              keywords: list[str] | None = None, max_jobs: int | None = None,
              workers: int | None = None, fresh_minutes: float = 0) -> RunResult:
    http = http or HttpClient.from_settings(settings)
    fields = load_fields(settings)
    with _COMPANIES_LOCK:
        companies = load_companies(settings)
    profiles = [p for p in list_profiles(settings) if not profile_ids or p.id in profile_ids]
    kw = profile_keywords(profiles, keywords)
    only = scan_countries(settings)
    outside = "outside " + ", ".join(only)                     # postings set aside while other countries were read get another look
    db.x("DELETE FROM skipped_postings WHERE reason LIKE 'outside %' AND reason<>?", (outside if only else "",))
    per_pass = int(settings.get("fetch", "new_details_per_pass", default=200))
    started = now_iso()
    run_id = db.x("INSERT INTO runs (started_at, dry_run, args_json) VALUES (?,?,?)",
                  (started, int(dry_run), json.dumps({"company": company, "source": source,
                                                      "profiles": profile_ids, "keywords": keywords}))).lastrowid
    boards = oldest_first(db, select_boards(settings, companies, company, source))
    if fresh_minutes:
        boards = due(db, boards, fresh_minutes)
    failed_keys: list[str] = []
    log.info("run start", extra={"data": {"run_id": run_id, "boards": len(boards), "dry_run": dry_run}})
    results: list[BoardStats] = []
    verified_now: list[tuple[str, dict]] = []
    vocab_extra = [s for p in profiles for s in (p.data.get("skills") or [])]

    day_ago = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
    read_lately = {r["k"] for r in db.q(
        "SELECT DISTINCT h.source||':'||h.company||':'||h.board AS k FROM health h JOIN runs r ON r.id=h.run_id"
        " WHERE h.status='ok' AND r.dry_run=0 AND r.finished_at >= ?", (day_ago,))}

    def do_board(c: dict, b: dict) -> BoardStats:
        adapter = get_adapter(b["ats"])
        st = BoardStats(source=b["ats"], company=c["name"], board=adapter.board_id(b))
        bkey = adapter.board_key(c, b)
        ctx = FetchContext(http=http, settings=settings, keywords=kw, dry_run=dry_run, max_jobs=max_jobs, countries=only,
                           have_detail=lambda bk, e: have_detail(db, bk, e) or was_skipped(db, bk, e))
        seen: set[str] = set()
        partial, opened = False, 0
        try:
            for raw in adapter.fetch(ctx, c, b):
                st.fetched += 1
                seen.add(raw.external_id)
                if max_jobs and st.fetched > max_jobs:
                    partial = True
                    break
                raw.extra["listing_sig"] = listing_sig(raw)
                opened_page = raw.needs_detail          # fetch_detail() clears the flag
                if raw.needs_detail:
                    if raw.title and have_detail(db, raw.board_key, raw.external_id, raw.extra["listing_sig"]):
                        if not dry_run:
                            touch_source(db, raw.board_key, raw.external_id)
                        continue
                    if not raw.title and have_detail(db, raw.board_key, raw.external_id):
                        if not dry_run:
                            touch_source(db, raw.board_key, raw.external_id)
                        continue
                    if was_skipped(db, raw.board_key, raw.external_id):
                        continue
                    if only and elsewhere(raw, only):          # the list already says so: don't open its page
                        continue
                    if opened >= per_pass:                     # a big site takes several passes and doesn't hold up the others
                        continue
                    opened += 1
                    try:
                        raw = adapter.fetch_detail(ctx, raw)
                    except Blocked:
                        raise                    # the provider said stop: don't try the rest of this board
                    except (FetchError, AdapterError, ValueError, KeyError) as e:
                        st.errors += 1
                        st.error_msg = st.error_msg or f"detail: {e}"[:300]
                        if not raw.title:
                            continue
                if not raw.title:
                    continue
                cl = classify(raw, fields)
                if only and not {l.country for l in cl.locations} & set(only) and cl.primary.country not in only:
                    if opened_page and not dry_run:
                        mark_skipped(db, raw.board_key, raw.external_id, outside)
                    continue
                st.kept += 1
                if dry_run:
                    continue
                if not (cl.posted_at or cl.first_posted) and f"{st.source}:{st.company}:{st.board}" in read_lately \
                        and not db.one("SELECT 1 FROM job_sources WHERE board_key=? AND external_id=?",
                                       (raw.board_key, raw.external_id)):
                    cl.posted_at = today().isoformat()   # undated, but not there when we read this site within a day
                kws = extract_keywords(raw.title, cl.description_md, vocab_extra, fields)
                job_id, status, _changes = upsert_job(db, raw, cl, settings.jd_dir, kws)
                if status == "new":
                    st.new += 1
                    st.new_ids.append(job_id)
                elif status == "updated":
                    st.updated += 1
                    st.updated_ids.append(job_id)
                if not raw.is_employer_ats:
                    note_discovery(db, raw)
            if b["ats"] == "workday" and len(kw) and st.fetched >= int(
                    settings.get("fetch", "workday", "max_full_board", default=2500)):
                partial = True
            if not dry_run and adapter.employer_ats:
                st.closed = close_missing(db, bkey, seen, partial=partial, newest_abroad=adapter.newest_abroad)
            st.status = "ok" if st.fetched else "empty"
            if not b.get("verified") and st.fetched:
                verified_now.append((c["name"], b))
        except RobotsDisallowed as e:
            st.status, st.error_msg = "robots", str(e)[:300]
        except Blocked as e:
            st.status, st.error_msg = "blocked", str(e)[:300]
        except (FetchError, AdapterError) as e:
            st.status, st.error_msg = "error", str(e)[:300]
            st.errors += 1
            if getattr(e, "status", None) == 404:
                st.status = "not_found"
        except Exception as e:  # adapter bug: keep the run alive, record it
            st.status, st.error_msg = "error", f"{type(e).__name__}: {e}"[:300]
            st.errors += 1
            log.error("adapter crash", extra={"data": {"board": bkey, "tb": traceback.format_exc()[-2000:]}})
        if st.status != "ok":
            failed_keys.append(bkey)
        log.info("board done", extra={"data": {"board": bkey, **{k: getattr(st, k) for k in (
            "fetched", "new", "updated", "closed", "kept", "errors", "status")}}})
        return st

    n_workers = workers or int(settings.get("http", "max_workers", default=6))
    with ThreadPoolExecutor(max_workers=max(1, n_workers)) as ex:
        futs = [ex.submit(do_board, c, b) for c, b in boards]
        for f in as_completed(futs):
            results.append(f.result())

    finished = now_iso()
    rr = RunResult(run_id=run_id, boards=results, started_at=started, finished_at=finished,
                   new_job_ids=[i for b in results for i in b.new_ids],
                   updated_job_ids=[i for b in results for i in b.updated_ids])
    record_health(settings, db, rr, dry_run)
    if failed_keys and not dry_run:
        gone = set_aside_unconfirmed(db, failed_keys, float(settings.get("fetch", "unconfirmed_after_days", default=14)))
        if gone:
            log.info("set aside: not confirmed", extra={"data": {"jobs": gone}})
    if verified_now and not dry_run:
        with _COMPANIES_LOCK:
            mark_verified(settings, verified_now)
    db.x("UPDATE runs SET finished_at=?, stats_json=? WHERE id=?",
         (finished, json.dumps(rr.totals()), run_id))
    if not dry_run and not company and not source and settings.get("link_check", "enabled", default=True):
        from .linkcheck import check_links
        try:
            rr.link_check = check_links(db, http, limit=int(settings.get("link_check", "per_run", default=150)),
                                        every_days=float(settings.get("link_check", "every_days", default=3)))
        except Exception as e:  # never fail a fetch because of the link check
            log.warning("link check failed", extra={"data": {"err": str(e)[:200]}})
    if not dry_run:
        with _SCORE_LOCK:                        # scans of other sources may finish at the same moment
            for p in profiles:
                score_profile(settings, db, p)
    return rr


def note_discovery(db: DB, raw) -> None:
    """Aggregator found a company: remember it for auto-discovery if not in companies.yaml."""
    if not raw.company:
        return
    db.x("INSERT OR IGNORE INTO discovered_companies (name, seen_via, sample_url, first_seen)"
         " VALUES (?,?,?,?)", (raw.company, raw.source, raw.url, now_iso()))


def record_health(settings: Settings, db: DB, rr: RunResult, dry_run: bool) -> None:
    limit = int(settings.get("fetch", "needs_fixing_after_failures", default=3))
    now = now_iso()
    with db.tx() as conn:
        for b in rr.boards:
            conn.execute("INSERT INTO health (run_id, source, company, board, fetched, new, updated,"
                         " closed, kept, errors, error_msg, status) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                         (rr.run_id, b.source, b.company, b.board, b.fetched, b.new, b.updated,
                          b.closed, b.kept, b.errors, b.error_msg, b.status))
            if dry_run:
                continue
            key = f"{b.source}:{b.company}:{b.board}"
            failed = b.status in ("empty", "not_found", "error")
            row = conn.execute("SELECT consecutive_failures FROM board_health WHERE board_key=?",
                               (key,)).fetchone()
            cf = (row[0] if row else 0) + 1 if failed else 0
            conn.execute("INSERT INTO board_health (board_key, consecutive_failures, needs_fixing,"
                         " last_status, last_count, last_run_at, last_error) VALUES (?,?,?,?,?,?,?)"
                         " ON CONFLICT(board_key) DO UPDATE SET consecutive_failures=excluded.consecutive_failures,"
                         " needs_fixing=excluded.needs_fixing, last_status=excluded.last_status,"
                         " last_count=excluded.last_count, last_run_at=excluded.last_run_at,"
                         " last_error=excluded.last_error",
                         (key, cf, int(cf >= limit), b.status, b.fetched, now, b.error_msg))


def mark_verified(settings: Settings, items: list[tuple[str, dict]]) -> None:
    companies = load_companies(settings)
    changed = False
    for name, board in items:
        for c in companies:
            if c["name"] != name:
                continue
            for b in c.get("boards") or []:
                if all(b.get(k) == board.get(k) for k in ("ats", "tenant", "site", "token", "host")):
                    if not b.get("verified"):
                        b["verified"] = True
                        b["verified_at"] = now_iso()
                        b["verified_note"] = "verified by successful fetch"
                        changed = True
            c["verified"] = any(b.get("verified") for b in c.get("boards") or [])
    if changed:
        save_companies(settings, companies)


def health_report(db: DB, run_id: int | None = None) -> dict:
    if run_id is None:
        r = db.one("SELECT MAX(id) AS id FROM runs WHERE finished_at IS NOT NULL")
        run_id = r["id"] if r else None
    rows = db.q("SELECT * FROM health WHERE run_id=? ORDER BY source, company", (run_id,)) if run_id else []
    by_source: dict[str, dict] = {}
    for r in rows:
        s = by_source.setdefault(r["source"], {"boards": 0, "fetched": 0, "kept": 0, "new": 0,
                                               "errors": 0, "blocked": 0, "robots": 0})
        s["boards"] += 1
        for k in ("fetched", "kept", "new", "errors"):
            s[k] += r[k] or 0
        if r["status"] in ("blocked", "robots"):
            s[r["status"]] += 1
    needs = db.q("SELECT * FROM board_health WHERE needs_fixing=1 ORDER BY board_key")
    return {"run_id": run_id, "by_source": by_source, "boards": rows, "needs_fixing": needs}


# ----------------------------------------------------------------------------- scoring
def score_profile(settings: Settings, db: DB, profile: Profile, only_ids: list[int] | None = None,
                  force: bool = False) -> int:
    """(Re)compute profile_jobs rows for open jobs. Incremental unless force=True or the
    profile files changed since the last computation."""
    from .ai_match import fits
    m = ProfileMatcher(profile, settings, fits=fits(db, profile, settings))
    mtime = max((profile.path(f).stat().st_mtime for f in ("profile.yaml", "master_resume.yaml")
                 if profile.path(f).exists()), default=0)
    # job by job: a job that opens again after a long time must not cause all the others to be scored again
    changed = datetime.fromtimestamp(mtime, timezone.utc).isoformat()
    if only_ids:
        jobs = db.q(f"SELECT * FROM jobs WHERE id IN ({','.join('?' * len(only_ids))})", only_ids)
    elif force:
        jobs = db.q(f"SELECT * FROM jobs WHERE {shown()}")
    else:
        jobs = db.q("SELECT j.* FROM jobs j LEFT JOIN profile_jobs p ON p.job_id=j.id AND p.profile_id=?"
                    f" WHERE {shown('j.')} AND (p.job_id IS NULL OR p.computed_at < j.updated_at"
                    " OR p.computed_at < j.first_seen OR p.computed_at < ?)", (profile.id, changed))
    now = now_iso()
    # work the scores out first: the database stays locked only while they are written
    scored = [(j, m.evaluate(j, read_jd(j))) for j in jobs]
    with db.tx() as conn:
        for j, res in scored:
            conn.execute(
                "INSERT INTO profile_jobs (profile_id, job_id, score, kept, flagged, flag_reasons_json,"
                " matched_json, missing_json, breakdown_json, computed_at, first_matched_at, drop_reason)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(profile_id, job_id) DO UPDATE SET"
                " score=excluded.score, kept=excluded.kept, flagged=excluded.flagged,"
                " drop_reason=excluded.drop_reason,"
                " flag_reasons_json=excluded.flag_reasons_json, matched_json=excluded.matched_json,"
                " missing_json=excluded.missing_json, breakdown_json=excluded.breakdown_json,"
                " computed_at=excluded.computed_at,"
                " first_matched_at=COALESCE(profile_jobs.first_matched_at, excluded.first_matched_at)",
                (profile.id, j["id"], res.score, int(res.kept), int(res.flagged),
                 json.dumps(res.flag_reasons), json.dumps(res.matched), json.dumps(res.missing),
                 json.dumps(res.breakdown), now, now if res.kept else None, res.drop_reason))
    return len(scored)


def recheck_locations(db, source: str | None = None, dry_run: bool = False) -> list[dict]:
    """Move stored jobs that were placed in Canada by mistake (for example "San Jose, CA, US") to the country the current
    location rules give. Returns the affected jobs."""
    rows = db.q("SELECT id, company, title, location_raw, source FROM jobs"
                " WHERE status IN ('open','unverified') AND country='Canada'"
                + (" AND source=?" if source else ""), (source,) if source else ())
    bad = []
    for j in rows:
        locs = [parse_location(x) for x in (j["location_raw"] or "").split(" | ") if x.strip()]
        # act only when every location is positively foreign; unknown ones are left alone
        if locs and all(l.country and not is_canada(l) for l in locs):
            bad.append(j)
    if not dry_run:
        for j in bad:
            locs = [parse_location(x) for x in j["location_raw"].split(" | ") if x.strip()]
            db.x("UPDATE jobs SET city=?, province=?, country=?, locations_json=?, updated_at=? WHERE id=?",
                 (locs[0].city, locs[0].province, locs[0].country, json.dumps([l.label() for l in locs]), now_iso(), j["id"]))
    return bad


def relabel(settings, db, dry_run: bool = False) -> list[dict]:
    """Work out job type, seniority, experience and field again for stored open jobs, from their saved descriptions.
    Jobs whose details were lost when a description failed to load get everything back. Returns what changed."""
    from .classify import classify, classify_field, classify_seniority, parse_location
    from .config import load_fields
    from .models import RawJob
    from .store import read_jd
    fields, out = load_fields(settings), []
    for j in db.q(f"SELECT * FROM jobs WHERE {shown()}"):
        jd = read_jd(j)
        if not jd:
            if j["field"] not in fields:             # its field was split up and there is only a title to go by
                f, scores = classify_field(j["title"], "", fields)
                out.append({"id": j["id"], "company": j["company"], "title": j["title"], "old": {"field": j["field"]},
                            "new": {"field": f, "field_scores_json": json.dumps(scores)}})
            continue
        body = jd.split("\n---\n", 1)[-1]
        # a stored student label may be the mistake, so it isn't used as a hint
        hint = "full-time" if j["job_type"] in ("co-op", "internship") else j["job_type"]
        c = classify(RawJob(source=j["source"], company=j["company"], board_key=j["board"] or "", external_id=str(j["id"]),
                            title=j["title"], url=j["apply_url"] or "", locations=[], description_text=body,
                            employment_type=hint), fields)
        if j["job_type"] == "co-op" and c.job_type == "internship":
            c.job_type = "co-op"
        lost = j["yoe_min"] is None and c.yoe is not None and not j.get("education") and not j.get("flags")
        new = {"job_type": c.job_type, "yoe_min": c.yoe}
        # a level the employer gave (it differs from what the title and text say) is kept
        given = j["seniority"] != "junior" and classify_seniority(j["title"], j["job_type"], j["yoe_min"], None) != j["seniority"]
        if not given or "student" in (c.seniority, j["seniority"]):
            new["seniority"] = c.seniority
        # the field changes when its rules did; a department only the first fetch knew may have settled an unclear one
        if c.field != "other" and max(c.field_scores.values(), default=0) >= 2 or j["field"] not in fields:
            new |= {"field": c.field, "field_scores_json": json.dumps(c.field_scores)}
        if lost:
            new |= {"field": c.field, "field_scores_json": json.dumps(c.field_scores),
                    "credentials_json": json.dumps(c.credentials), "flags_json": json.dumps(c.flags),
                    "grad_eligibility": c.grad, "languages_json": json.dumps(c.languages),
                    "education_json": json.dumps(c.education)}
        elif c.job_type != j["job_type"]:
            new["grad_eligibility"] = c.grad
        if c.job_type != j["job_type"]:
            new |= {"term_start": c.term_start, "term_length_months": c.term_lengths[0] if c.term_lengths else None,
                    "term_lengths_json": json.dumps(c.term_lengths)}
        if not j["province"] and j["location_raw"]:                      # a place that couldn't be read before
            locs = [parse_location(x, "Canada") for x in j["location_raw"].split(" | ")]
            best = next((l for l in locs if l.province), None)
            if best:
                new |= {"city": best.city, "province": best.province, "locations_json": json.dumps([l.label() for l in locs])}
        diff = {k: v for k, v in new.items() if v != j.get(k)}
        if diff:
            out.append({"id": j["id"], "company": j["company"], "title": j["title"], "new": diff,
                        "old": {k: j.get(k) for k in diff}})
    if not dry_run:
        with db.tx() as conn:
            for x in out:
                conn.execute(f"UPDATE jobs SET {','.join(k + '=?' for k in x['new'])} WHERE id=?", [*x["new"].values(), x["id"]])
    return out


def reindex_keywords(settings, db, job_ids: list[int] | None = None) -> int:
    """Re-extract keywords for stored jobs from data/jd/<id>.md (after keyword-rule changes).
    Profiles' scores must be recomputed afterwards (score_profile(..., force=True))."""
    from .config import load_fields
    from .keywords import extract_keywords
    from .store import read_jd
    fields = load_fields(settings)
    rows = db.q(f"SELECT * FROM jobs WHERE {shown()}" + (
        f" AND id IN ({','.join('?' * len(job_ids))})" if job_ids else ""), tuple(job_ids or ()))
    n = 0
    for j in rows:
        jd = read_jd(j)
        if not jd:
            continue
        body = jd.split("\n---\n", 1)[-1]
        kws = extract_keywords(j["title"], body, fields=fields)
        db.x("UPDATE jobs SET keywords_json=? WHERE id=?", (json.dumps([k.as_dict() for k in kws]), j["id"]))
        n += 1
    return n

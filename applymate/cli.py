"""ApplyMate command line interface: `applymate --help`."""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

import click

from .config import Settings, load_companies, load_settings, save_companies
from .db import DB
from .logging_setup import setup_logging
from .profiles import ProfileError, create_profile, list_profiles, load_profile
from .util import slugify


class App:
    def __init__(self) -> None:
        self.settings: Settings = load_settings()
        lg = self.settings["logging"]
        setup_logging(self.settings.logs_dir, lg["level"], lg["max_bytes"], lg["backups"])
        self._db: DB | None = None

    @property
    def db(self) -> DB:
        if self._db is None:
            self._db = DB(self.settings.db_path)
        return self._db

    def profile(self, pid: str | None, required: bool = True):
        pid = pid or os.environ.get("APPLYMATE_PROFILE")
        if not pid:
            ps = list_profiles(self.settings)
            if len(ps) == 1:
                return ps[0]
            if not required:
                return None
            raise click.UsageError("choose a profile with --profile <id> (see `applymate profile list`)")
        try:
            return load_profile(self.settings, pid)
        except ProfileError as e:
            raise click.UsageError(str(e))


pass_app = click.make_pass_decorator(App, ensure=True)
profile_opt = click.option("--profile", "profile_id", help="Profile id (profiles/<id>/).")


def fmt_pay(r: dict) -> str:
    from .store import format_pay
    return format_pay(r.get("pay_min"), r.get("pay_max"), r.get("pay_period"), r.get("pay_currency")) or "-"


def print_jobs(rows: list[dict], show_reasons: bool = False) -> None:
    if not rows:
        click.echo("No jobs.")
        return
    for r in rows:
        score = r.get("score")
        sc = f"{score:5.1f}" if isinstance(score, (int, float)) else "   - "
        loc = ", ".join(x for x in [r.get("city"), r.get("province")] if x) or (r.get("country") or "?")
        if r.get("work_mode") == "remote":
            loc = f"{loc} (remote)"
        term = ""
        if r.get("job_type") in ("co-op", "internship") and (r.get("term_start") or r.get("term_length_months")):
            term = f" [{r.get('term_start') or '?'}{' / ' + str(r['term_length_months']) + 'mo' if r.get('term_length_months') else ''}]"
        flag = " ⚑" if r.get("flagged") else ""
        click.echo(f"{sc}  #{r['id']:<6} {r['company'][:28]:<28} {r['title'][:52]:<52} {loc[:24]:<24} "
                   f"{r.get('job_type') or '':<10}{term} {fmt_pay(r)} "
                   f"{'due ' + r['deadline'] if r.get('deadline') else ''}{flag}")
        click.echo(f"        {r.get('field') or ''} · {r.get('seniority') or ''} · "
                   f"{r.get('app_status') or 'new'} · {r.get('apply_url') or ''}")
        matched = r.get("matched") or r.get("matched_json") or []
        if isinstance(matched, str):
            matched = json.loads(matched)
        missing = r.get("missing") or r.get("missing_json") or []
        if isinstance(missing, str):
            missing = json.loads(missing)
        if matched or missing:
            click.echo(f"        ✓ {', '.join(matched[:6]) or '-'}" + (f"   ✗ missing: {', '.join(missing[:4])}" if missing else ""))
        if show_reasons:
            fr = r.get("flag_reasons") or r.get("flag_reasons_json") or []
            if isinstance(fr, str):
                fr = json.loads(fr)
            for f in fr:
                click.echo(f"        ⚑ {f['reason']}: “{f.get('sentence', '')[:160]}”")


@click.group()
@click.version_option(package_name="applymate")
def main() -> None:
    """ApplyMate — worldwide job finder + ATS-friendly resume & cover letter builder."""


# ----------------------------------------------------------------------------- profiles
@main.group()
def profile() -> None:
    """Create and list profiles (one per person)."""


@profile.command("create")
@click.argument("name")
@click.option("--id", "pid", help="Profile id (default: from name).")
@click.option("--email", default="")
@click.option("--city", default="")
@click.option("--from-resume", type=click.Path(exists=True, dir_okay=False),
              help="Parse a resume PDF to pre-fill skills, titles, licences and field.")
@pass_app
def profile_create(app: App, name, pid, email, city, from_resume) -> None:
    data, master = None, None
    if from_resume:
        from .docs.resume_parse import parse_resume_pdf
        parsed = parse_resume_pdf(Path(from_resume), app.settings)
        data, master = parsed["profile"], parsed["master_resume"]
        email = email or data.get("email", "")
        city = city or data.get("city", "")
        click.echo(f"Parsed resume: {len(data.get('skills', []))} skills, "
                   f"{len(data.get('target_titles', []))} titles, fields={data.get('fields')}")
    try:
        p = create_profile(app.settings, name, pid, email, city, data=data, master_resume=master)
    except ProfileError as e:
        raise click.ClickException(str(e))
    click.echo(f"Created profile '{p.id}' in {p.dir}")
    click.echo("Next: edit profile.yaml and master_resume.yaml, then run `applymate fetch`.")


@profile.command("list")
@pass_app
def profile_list(app: App) -> None:
    ps = list_profiles(app.settings)
    if not ps:
        click.echo("No profiles yet. Create one: applymate profile create \"Your Name\"")
    for p in ps:
        click.echo(f"{p.id:<20} {p.name:<28} fields={','.join(p.list('fields')) or '-'} "
                   f"types={','.join(p.list('job_types'))}")


# ----------------------------------------------------------------------------- fetching
@main.command("check-links")
@click.option("--limit", type=int, default=300, help="Most job pages to check this run.")
@click.option("--every-days", type=float, default=3, help="Skip jobs checked more recently than this.")
@pass_app
def check_links_cmd(app: App, limit, every_days) -> None:
    """Open each job's page on the employer site; close jobs the employer has taken down."""
    from .http import HttpClient
    from .linkcheck import check_links
    c = check_links(app.db, HttpClient.from_settings(app.settings), limit=limit, every_days=every_days)
    click.echo(f"checked {c['checked']}: live {c['live']}, gone {c['gone']} (closed {c['closed']}), "
               f"could not check {c['unknown']}")


@main.command()
@profile_opt
@click.option("--company", help="Only this company (name or key).")
@click.option("--source", help="Only this ATS/source (workday, greenhouse, ...).")
@click.option("--dry-run", is_flag=True, help="Fetch and classify but don't store or notify.")
@click.option("--keywords", multiple=True, help="Extra search keywords for large boards.")
@click.option("--max-jobs", type=int, help="Cap jobs per board (debugging).")
@click.option("--notify/--no-notify", default=True)
@pass_app
def fetch(app: App, profile_id, company, source, dry_run, keywords, max_jobs, notify) -> None:
    """Fetch jobs from all configured sources (shared), then score every profile."""
    from .pipeline import run_fetch
    pids = [profile_id] if profile_id else None
    t0 = time.time()
    rr = run_fetch(app.settings, app.db, company=company, source=source, profile_ids=pids,
                   dry_run=dry_run, keywords=list(keywords), max_jobs=max_jobs)
    tot = rr.totals()
    click.echo(f"Run #{rr.run_id} in {time.time() - t0:.0f}s: {len(rr.boards)} boards, "
               f"fetched={tot['fetched']} kept={tot['kept']} new={tot['new']} "
               f"updated={tot['updated']} closed={tot['closed']} errors={tot['errors']}")
    bad = [b for b in rr.boards if b.status not in ("ok",)]
    for b in sorted(bad, key=lambda x: x.status)[:40]:
        click.echo(f"  {b.status:<9} {b.source:<14} {b.company[:30]:<30} {b.error_msg[:90]}")
    if notify and not dry_run:
        from .notify import notify_after_run
        sent = notify_after_run(app.settings, app.db, rr, profile_ids=pids)
        for pid, n in sent.items():
            click.echo(f"  notified {pid}: {n} message(s)")


@main.command()
@click.option("--run-id", type=int)
@pass_app
def health(app: App, run_id) -> None:
    """Health report: per source/company counts and boards that need fixing."""
    from .pipeline import health_report
    h = health_report(app.db, run_id)
    click.echo(f"Run #{h['run_id']}")
    for src, s in sorted(h["by_source"].items()):
        click.echo(f"  {src:<16} boards={s['boards']:<4} fetched={s['fetched']:<6} kept={s['kept']:<6} "
                   f"new={s['new']:<5} errors={s['errors']:<4} blocked={s['blocked']} robots={s['robots']}")
    if h["needs_fixing"]:
        click.echo("Needs fixing (failed/empty 3+ runs in a row):")
        for r in h["needs_fixing"]:
            click.echo(f"  {r['board_key']}: {r['last_status']} {r['last_error'] or ''}"[:160])


@main.command()
@profile_opt
@click.option("--force", is_flag=True)
@pass_app
def score(app: App, profile_id, force) -> None:
    """Recompute match scores for a profile."""
    from .pipeline import score_profile
    p = app.profile(profile_id)
    n = score_profile(app.settings, app.db, p, force=force)
    click.echo(f"Scored {n} job(s) for {p.id}")


# ----------------------------------------------------------------------------- listing & search
@main.command("list")
@profile_opt
@click.option("--status", help="Tracker status: new, saved, applied, ...")
@click.option("--flagged", is_flag=True, help="Show the flagged list (eligibility/licence issues).")
@click.option("--min-score", type=float)
@click.option("--limit", type=int, default=30)
@pass_app
def list_cmd(app: App, profile_id, status, flagged, min_score, limit) -> None:
    """Jobs matching the active profile, ranked by score (newest first on ties)."""
    from .search import SearchParams, default_list
    p = app.profile(profile_id)
    rows = default_list(app.db, p, SearchParams(status=status or "", min_score=min_score, limit=limit),
                        flagged=True if flagged else None)
    print_jobs(rows, show_reasons=flagged)


@main.command()
@profile_opt
@click.option("--no-profile", is_flag=True, help="Search by keywords/location only (no profile).")
@click.option("--keywords", "-k", default="")
@click.option("--skills", default="", help="Comma-separated.")
@click.option("--company", default="")
@click.option("--field", default="")
@click.option("--job-type", default="")
@click.option("--seniority", default="")
@click.option("--location", default="", help="City, state or province, country, or 'remote'.")
@click.option("--work-mode", default="")
@click.option("--min-pay", type=float)
@click.option("--licence", default="", help="Show jobs asking for a licence you hold.")
@click.option("--term", default="", help="Co-op/intern start, e.g. 'May 2027'.")
@click.option("--term-length", type=int)
@click.option("--grad-only", is_flag=True)
@click.option("--min-score", type=float)
@click.option("--posted-within", type=int, help="Days (1, 7, 30).")
@click.option("--deadline-before", default="")
@click.option("--limit", type=int, default=30)
@click.option("--live", is_flag=True, help="Run a fresh fetch with these keywords first.")
@click.option("--save", "save_name", help="Save this search under a name.")
@click.option("--notify/--no-notify", "save_notify", default=False, help="Alerts for the saved search.")
@pass_app
def search(app: App, profile_id, no_profile, keywords, skills, company, field, job_type, seniority,
           location, work_mode, min_pay, licence, term, term_length, grad_only, min_score,
           posted_within, deadline_before, limit, live, save_name, save_notify) -> None:
    """Custom search. Blank options fall back to the profile; all blank = default ranking."""
    from .search import SearchParams, search as do_search
    params = SearchParams.from_dict(dict(
        keywords=keywords, skills=skills, company=company, field=field, job_type=job_type,
        seniority=seniority, location=location, work_mode=work_mode, min_pay=min_pay,
        licence=licence, term=term, term_length=term_length, grad_only=grad_only,
        min_score=min_score, posted_within_days=posted_within, deadline_before=deadline_before,
        limit=limit))
    p = None if no_profile else app.profile(profile_id, required=False)
    if live:
        from .pipeline import run_fetch
        kws = [k for k in [keywords] if k]
        rr = run_fetch(app.settings, app.db, company=company or None, keywords=kws,
                       profile_ids=[p.id] if p else [])
        click.echo(f"Live fetch: {rr.totals()['new']} new job(s)")
    rows = do_search(app.db, app.settings, p, params)
    print_jobs(rows)
    if save_name:
        if not p:
            raise click.UsageError("saving a search needs a profile")
        from .util import now_iso
        app.db.x("INSERT INTO saved_searches (profile_id, name, params_json, notify, created_at)"
                 " VALUES (?,?,?,?,?)", (p.id, save_name, json.dumps(params.to_dict()),
                                         int(save_notify), now_iso()))
        click.echo(f"Saved search '{save_name}' (alerts {'on' if save_notify else 'off'})")


@main.command()
@click.argument("job_id", type=int)
@profile_opt
@pass_app
def show(app: App, job_id, profile_id) -> None:
    """Show one job with its match details."""
    from .store import read_jd
    j = app.db.one("SELECT * FROM jobs WHERE id=?", (job_id,))
    if not j:
        raise click.ClickException(f"job {job_id} not found")
    p = app.profile(profile_id, required=False)
    if p:
        pj = app.db.one("SELECT * FROM profile_jobs WHERE profile_id=? AND job_id=?", (p.id, job_id))
        if pj:
            j.update(score=pj["score"], matched=pj["matched"], missing=pj["missing"],
                     flagged=pj["flagged"], flag_reasons=pj["flag_reasons"])
    print_jobs([j], show_reasons=True)
    click.echo("")
    click.echo(read_jd(j)[:4000])


# ----------------------------------------------------------------------------- tracker
@main.command()
@click.argument("job_id", type=int)
@click.argument("status")
@click.option("--note", default=None)
@profile_opt
@pass_app
def mark(app: App, job_id, status, note, profile_id) -> None:
    """Set tracker status: new, saved, applied, assessment, interview, offer, rejected, withdrawn."""
    from .tracker import TrackerError, set_status
    p = app.profile(profile_id)
    try:
        s = set_status(app.db, p.id, job_id, status, note)
    except TrackerError as e:
        raise click.ClickException(str(e))
    click.echo(f"{p.id}: job #{job_id} -> {s}")


@main.command("import")
@click.argument("csv_file", type=click.Path(exists=True, dir_okay=False))
@profile_opt
@pass_app
def import_cmd(app: App, csv_file, profile_id) -> None:
    """Import jobs from a CSV (e.g. from a login-only co-op portal) into the tracker."""
    from .jobio import import_csv
    from .pipeline import score_profile
    p = app.profile(profile_id)
    ids = import_csv(app.settings, app.db, p, Path(csv_file))
    score_profile(app.settings, app.db, p, only_ids=ids)
    click.echo(f"Imported {len(ids)} job(s) for {p.id}: {', '.join(map(str, ids))}")


@main.command()
@profile_opt
@click.option("--csv", "as_csv", is_flag=True, default=True)
@click.option("--out", type=click.Path(dir_okay=False))
@click.option("--all", "include_all", is_flag=True, help="Include flagged jobs.")
@pass_app
def export(app: App, profile_id, as_csv, out, include_all) -> None:
    """Export the profile's matching jobs as CSV."""
    from .jobio import export_rows
    from .search import SearchParams, default_list
    p = app.profile(profile_id)
    rows = default_list(app.db, p, SearchParams(limit=100000, include_flagged=include_all))
    data = export_rows(rows)
    if out:
        Path(out).write_text(data, encoding="utf-8")
        click.echo(f"Wrote {len(rows)} rows to {out}")
    else:
        sys.stdout.write(data)


# ----------------------------------------------------------------------------- companies
@main.command()
@click.argument("careers_url")
@click.option("--name", help="Company name (default: from domain).")
@click.option("--save/--no-save", default=True, help="Add/merge the result into companies.yaml.")
@click.option("--sectors", default="", help="Comma-separated sectors when saving.")
@click.option("--regions", default="", help="Comma-separated regions when saving.")
@pass_app
def discover(app: App, careers_url, name, save, sectors, regions) -> None:
    """Detect a company's ATS boards from its careers page and verify each with one request."""
    from .discovery import discover as do_discover
    from .http import HttpClient
    res = do_discover(careers_url, HttpClient.from_settings(app.settings), app.settings, name=name)
    for b in res["boards"]:
        ident = {k: v for k, v in b.items() if k not in ("verified", "verified_note", "verified_at", "kind")}
        click.echo(f"  {'✓' if b.get('verified') else '✗'} {ident}  ({b.get('verified_note')})")
    for n in res["notes"]:
        click.echo(f"  note: {n}")
    if save and res["boards"]:
        merge_company(app.settings, {**res, "sectors": [s for s in sectors.split(",") if s],
                                     "regions": [r for r in regions.split(",") if r], "priority": 2})
        click.echo(f"Saved {res['name']} to companies.yaml")


def merge_company(settings: Settings, new: dict) -> None:
    from .util import now_iso
    companies = load_companies(settings)
    key = new.get("key") or slugify(new["name"])
    existing = next((c for c in companies if c.get("key") == key or c["name"].lower() == new["name"].lower()), None)
    if existing is None:
        entry = {"name": new["name"], "key": key, "sectors": new.get("sectors") or [],
                 "regions": new.get("regions") or [], "priority": new.get("priority", 2),
                 "careers_url": new.get("careers_url"), "boards": [], "verified": False}
        companies.append(entry)
        existing = entry
    for b in new.get("boards") or []:
        same = [x for x in existing["boards"] if x.get("ats") == b.get("ats") and all(
            str(x.get(k, "")).lower() == str(b.get(k, "")).lower() for k in ("tenant", "site", "token", "host"))]
        if same:
            same[0].update(b)
        else:
            b.setdefault("source", "discovered")
            existing["boards"].append(b)
    existing["verified"] = any(b.get("verified") for b in existing["boards"])
    existing["updated_at"] = now_iso()
    save_companies(settings, companies)


@main.command("add-company")
@click.option("--name", required=True)
@click.option("--ats", required=True, help="workday, greenhouse, lever, ashby, smartrecruiters, icims, "
              "successfactors, oracle, eightfold, taleo, ultipro, dayforce, bamboohr, workable, jobvite, adp, html_jsonld")
@click.option("--token", help="Greenhouse/Lever/Ashby/SmartRecruiters/BambooHR/Workable/Jobvite id.")
@click.option("--tenant")
@click.option("--wd", type=int, help="Workday data-centre number (wd1, wd3, wd5...).")
@click.option("--site", help="Workday/Oracle site.")
@click.option("--host")
@click.option("--list-url", help="html_jsonld list page.")
@click.option("--link-pattern", help="html_jsonld posting link regex.")
@click.option("--kind", default="corporate", help="corporate, early-talent, retail, clinical, operations")
@click.option("--sectors", default="")
@click.option("--regions", default="")
@click.option("--careers-url", default=None)
@pass_app
def add_company(app: App, name, ats, token, tenant, wd, site, host, list_url, link_pattern, kind,
                sectors, regions, careers_url) -> None:
    """Add a company/board manually; it is verified with one live request."""
    from .adapters import FetchContext
    from .discovery import verify_board
    from .http import HttpClient
    from .util import now_iso
    board = {k: v for k, v in dict(ats=ats, token=token, tenant=tenant, wd=wd, site=site, host=host,
                                   list_url=list_url, link_pattern=link_pattern, kind=kind).items() if v}
    ctx = FetchContext(http=HttpClient.from_settings(app.settings), settings=app.settings)
    ok, note = verify_board(ctx, {"name": name, "key": slugify(name)}, board)
    board.update(verified=ok, verified_note=note, verified_at=now_iso() if ok else None, source="manual")
    merge_company(app.settings, {"name": name, "key": slugify(name), "careers_url": careers_url,
                                 "boards": [board], "sectors": [s for s in sectors.split(",") if s],
                                 "regions": [r for r in regions.split(",") if r]})
    click.echo(f"{'Verified' if ok else 'NOT verified'}: {note}. Saved to companies.yaml.")


@main.command()
@pass_app
def reindex(app: App) -> None:
    """Relabel stored jobs, re-extract their keywords and rescore every profile (after rule changes)."""
    from .pipeline import reindex_keywords, relabel, score_profile
    click.echo(f"Relabelled {len(relabel(app.settings, app.db))} jobs.")
    n = reindex_keywords(app.settings, app.db)
    click.echo(f"Re-extracted keywords for {n} jobs.")
    for p in list_profiles(app.settings):
        score_profile(app.settings, app.db, p, force=True)
        click.echo(f"Rescored profile {p.id}.")


@main.command("recheck-locations")
@click.option("--source", default=None, help="Only jobs from this ATS/source.")
@click.option("--dry-run", is_flag=True, help="List the affected jobs without closing them.")
@pass_app
def recheck_locations_cmd(app: App, source, dry_run) -> None:
    """Correct stored jobs that were placed in Canada by mistake (after location-rule changes)."""
    from .pipeline import recheck_locations
    bad = recheck_locations(app.db, source, dry_run)
    for j in bad:
        click.echo(f"{j['id']}  {j['source']}  {j['company']} - {j['title']} ({j['location_raw']})")
    click.echo(f"{len(bad)} jobs outside Canada {'found (nothing changed)' if dry_run else 'corrected'}.")


@main.command("export-jobs")
@click.argument("out", type=click.Path(dir_okay=False))
@pass_app
def export_jobs(app: App, out) -> None:
    """Write a jobs-only bundle (.tar.gz): public postings + health, never profile data."""
    from .sync import export_bundle
    click.echo(str(export_bundle(app.settings, app.db, Path(out))))


@main.command("import-jobs")
@click.argument("src")
@click.option("--notify/--no-notify", default=False, help="Send each profile's alerts after importing.")
@click.option("--snapshot/--no-snapshot", default=True)
@pass_app
def import_jobs(app: App, src, notify, snapshot) -> None:
    """Merge a jobs bundle (path or https URL, e.g. from the GitHub Actions data branch),
    rescore every local profile, then optionally notify. Personal data never leaves this machine."""
    from .pipeline import score_profile
    from .sync import import_bundle
    st = import_bundle(app.settings, app.db, src)
    click.echo(f"Imported: {st['jobs_new']} new, {st['jobs_updated']} updated, {st['jd_files']} descriptions")
    for p in list_profiles(app.settings):
        score_profile(app.settings, app.db, p)
    if notify:
        from .notify import notify_after_run
        sent = notify_after_run(app.settings, app.db)
        click.echo("Notifications: " + (", ".join(f"{k}={v}" for k, v in sent.items()) or "none"))
    if snapshot and app.settings.get("dashboard", "snapshot_daily", default=True):
        from .snapshot import export_snapshots
        export_snapshots(app.settings, app.db)


# ----------------------------------------------------------------------------- documents
@main.command()
@click.argument("job_id", type=int, required=False)
@profile_opt
@click.option("--top", type=int, help="Tailor for the top N matches.")
@click.option("--company", help="Tailor for every matching job at this company.")
@click.option("--force", is_flag=True, help="Regenerate even if files exist.")
@click.option("--instructions", default="", help="Extra instructions for this generation.")
@click.option("--no-llm", is_flag=True, help="Rule-based tailoring only (no Claude API call).")
@pass_app
def tailor(app: App, job_id, profile_id, top, company, force, instructions, no_llm) -> None:
    """Build a tailored resume + cover letter (PDF) and match_notes.md for job(s)."""
    from .docs.builder import tailor_job
    from .search import SearchParams, default_list
    p = app.profile(profile_id)
    ids: list[int] = []
    if job_id:
        ids = [job_id]
    elif top or company:
        rows = default_list(app.db, p, SearchParams(limit=top or 500, include_flagged=False))
        if company:
            rows = [r for r in rows if company.lower() in r["company"].lower()]
        ids = [r["id"] for r in rows[: top or len(rows)]]
    else:
        raise click.UsageError("give a JOB_ID, --top N or --company NAME")
    from .docs.builder import TailorError
    from .docs.render import RenderError
    for jid in ids:
        try:
            res = tailor_job(app.settings, app.db, p, jid, force=force, extra_instructions=instructions,
                             use_llm=not no_llm)
        except (TailorError, RenderError) as e:
            click.echo(f"#{jid} skipped: {e}", err=True)
            if "master_resume.yaml" in str(e):
                raise SystemExit(f"Fill in {p.path('master_resume.yaml')} first.")
            continue
        for n in res.get("notes") or []:
            click.echo(f"   note: {n}")
        tag = "reused" if res.get("reused") else "generated"
        click.echo(f"#{jid} {tag}: coverage {res.get('coverage')}% (master {res.get('before_coverage')}%),"
                   f" parse {'OK' if res.get('parse_ok') else 'FAILED'} -> {res.get('folder')}")


# ----------------------------------------------------------------------------- notifications / scheduler / web
@main.command()
@profile_opt
@click.option("--digest", is_flag=True, help="Send the weekly digest now.")
@click.option("--reminders", is_flag=True, help="Send deadline reminders now.")
@click.option("--dry-run", is_flag=True, help="Print messages instead of sending.")
@pass_app
def notify(app: App, profile_id, digest, reminders, dry_run) -> None:
    """Send pending notifications (new matches, reminders, digests)."""
    from .notify import send_digest, send_new_matches, send_reminders
    ps = [app.profile(profile_id)] if profile_id else list_profiles(app.settings)
    for p in ps:
        n = send_new_matches(app.settings, app.db, p, dry_run=dry_run)
        if reminders or not digest:
            n += send_reminders(app.settings, app.db, p, dry_run=dry_run)
        if digest:
            n += send_digest(app.settings, app.db, p, dry_run=dry_run, force=True)
        click.echo(f"{p.id}: {n} message(s)")


@main.command()
@click.option("--every-hours", type=float, default=6.0)
@click.option("--once", is_flag=True)
@pass_app
def schedule(app: App, every_hours, once) -> None:
    """Run fetch + notifications every N hours (also the server's worker). A failed run is logged
    and retried next cycle; a backup is taken at most once a day (APPLYMATE_BACKUP_KEEP, default 14)."""
    import logging
    from .backup import make_backup
    from .notify import notify_after_run
    from .pipeline import run_fetch
    from .snapshot import export_snapshots
    log = logging.getLogger("applymate.schedule")
    keep = int(os.environ.get("APPLYMATE_BACKUP_KEEP", "14") or 14)
    last_backup = 0.0
    while True:
        started = time.time()
        try:
            rr = run_fetch(app.settings, app.db)
            notify_after_run(app.settings, app.db, rr)
            export_snapshots(app.settings, app.db)
            click.echo(f"[{time.strftime('%Y-%m-%d %H:%M')}] run #{rr.run_id}: {rr.totals()}", )
        except Exception:                      # keep the worker alive; next cycle retries
            log.exception("scheduled fetch failed")
            click.echo(f"[{time.strftime('%Y-%m-%d %H:%M')}] fetch failed (see logs); retrying next cycle")
        if keep > 0 and time.time() - last_backup > 20 * 3600:
            try:
                click.echo(f"backup: {make_backup(app.settings, None, keep)}")
                last_backup = time.time()
            except Exception:
                log.exception("backup failed")
        if once:
            break
        time.sleep(max(60.0, every_hours * 3600 - (time.time() - started)))


@main.command()
@profile_opt
@pass_app
def snapshot(app: App, profile_id) -> None:
    """Export a static HTML snapshot of each profile's matches (data/snapshots/)."""
    from .snapshot import export_snapshots
    paths = export_snapshots(app.settings, app.db, [profile_id] if profile_id else None, force=True)
    for p in paths:
        click.echo(str(p))


@main.command()
@click.option("--parent", type=int, hidden=True, help="Stop when this process exits.")
@pass_app
def watch(app: App, parent) -> None:
    """Scan every source continuously, so new postings show up soon after they are published."""
    import signal
    from .watch import AlreadyRunning, watch as run
    signal.signal(signal.SIGTERM, lambda *_: os._exit(0))   # requests in flight can be dropped safely
    try:
        run(app.settings, app.db, parent=parent)
    except AlreadyRunning as e:
        raise click.ClickException(str(e))
    except KeyboardInterrupt:
        pass
    sys.stdout.flush()
    os._exit(0)


@main.command()
@click.option("--host", default=None)
@click.option("--port", type=int, default=None)
@click.option("--scan/--no-scan", default=None,
              help="Also scan for new jobs continuously (default: config fetch.watch.with_dashboard).")
@pass_app
def serve(app: App, host, port, scan) -> None:
    """Run the local dashboard (127.0.0.1:8000 by default)."""
    import subprocess
    import uvicorn
    from .web.app import create_app
    cfg = app.settings["dashboard"]
    host = host or cfg["host"]
    port = port or cfg["port"]
    if host not in ("127.0.0.1", "localhost", "::1") and not cfg.get("require_login"):
        raise click.ClickException("Refusing to bind beyond localhost without login: set "
                                   "dashboard.require_login: true in config.yaml and add users "
                                   "with `applymate user add`.")
    click.echo(f"ApplyMate dashboard on http://{host}:{port}")
    # Behind the HTTPS proxy (Caddy) trust X-Forwarded-For/Proto from the proxy only.
    trusted = os.environ.get("APPLYMATE_TRUSTED_PROXIES", "127.0.0.1")
    web = create_app(app.settings)
    if scan is None:       # on a server the separate worker does the fetching
        scan = bool(app.settings.get("fetch", "watch", "with_dashboard", default=False)) \
            and not os.environ.get("APPLYMATE_HOSTED")
    scanner = None
    if scan:
        scanner = subprocess.Popen([sys.executable, "-c", "from applymate.cli import main; main()",
                                    "watch", "--parent", str(os.getpid())])
    try:
        uvicorn.run(web, host=host, port=port, log_level="warning",
                    proxy_headers=True, forwarded_allow_ips=trusted, timeout_graceful_shutdown=3)
    finally:
        if scanner:
            scanner.terminate()


@main.command()
@click.option("--dest", type=click.Path(file_okay=False), default=None,
              help="Folder for backups (default: <data>/backups).")
@click.option("--keep", type=int, default=14, show_default=True, help="How many backups to keep.")
@pass_app
def backup(app: App, dest, keep) -> None:
    """Consistent snapshot of the database, logins and profiles into one .tar.gz (safe while running)."""
    from .backup import make_backup
    path = make_backup(app.settings, Path(dest) if dest else None, keep)
    click.echo(str(path))


@main.group()
def user() -> None:
    """Dashboard logins (only needed when hosting beyond localhost)."""


@user.command("add")
@click.argument("username")
@click.option("--profile", "profile_ids", multiple=True, required=True,
              help="Profile(s) this login may access.")
@click.password_option()
@pass_app
def user_add(app: App, username, profile_ids, password) -> None:
    from .web.auth import add_user
    for pid in profile_ids:
        app.profile(pid)
    add_user(app.settings, username, password, list(profile_ids))
    click.echo(f"User {username} can access: {', '.join(profile_ids)}")


if __name__ == "__main__":  # pragma: no cover
    main()

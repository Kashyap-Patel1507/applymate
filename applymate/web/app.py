"""Local web dashboard (FastAPI + server-rendered Jinja templates).

Security model:
- Binds to 127.0.0.1 by default (enforced in `applymate serve`).
- When dashboard.require_login is true, every page needs a login, and every /p/<profile>/...
  route checks that the login is allowed that profile: one person can never see another's
  resume, tracker or documents.
- All POSTs require a per-session CSRF token and a same-origin Origin/Referer.
- Documents are served only from paths recorded in the documents table for that profile,
  and only if they resolve inside that profile's folder.
"""
from __future__ import annotations

import asyncio
import hashlib
import io
import json
import re
import secrets
import time
import zipfile
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.parse import unquote, urlencode, urlparse

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import (FileResponse, HTMLResponse, JSONResponse, PlainTextResponse,
                               RedirectResponse, Response, StreamingResponse)
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware

from ..config import Settings, dump_yaml, load_fields
from ..db import DB
from ..docs.builder import kit_info, unproven
from ..docs.kit import linkedin_link
from ..logging_setup import get_logger
from ..profiles import (JOB_TYPES, SENIORITIES, Profile, ProfileError, create_profile,
                        list_profiles, load_profile)
from ..search import INDUSTRIES, REPOSTED, SearchParams, default_list, latest_when, posted_when, fill, pay_currency_of, pay_rank, restamped, search, stored_list, MONEY
from ..store import read_jd, shown, unconfirmed
from .. import ai_match, connectors, copilot
from ..autoapply import answers as app_answers
from ..autoapply.runner import OPEN_FORMS
from ..autoapply.history import MONTHS, month as job_month, span as job_span
from ..autoapply.service import BUSY, CantApply, Service, available
from ..tracker import (STATUSES, TrackerError, applications_by_company, closing_soon, list_by_status,
                       marks, record_submission, set_mark,
                       set_status, stats)
from ..util import now_iso, today
from ..world import COUNTRIES, country_list, country_name, country_of_zone
from . import auth, md, profile_form
from .ratelimit import RateLimiter

log = get_logger("web")
USERNAME_RE = re.compile(r"^[a-z0-9_-]{3,30}$")
HERE = Path(__file__).parent
MAX_UPLOAD = 8 * 1024 * 1024


LINKEDIN_HELP = "Enter your LinkedIn profile link, like linkedin.com/in/your-name. It goes on every resume."


def create_app(settings: Settings, db: DB | None = None, connector_http=connectors.client) -> FastAPI:
    db = db or DB(settings.db_path)
    app = FastAPI(title="ApplyMate", docs_url=None, redoc_url=None, openapi_url=None)
    secure = bool(settings.get("dashboard", "require_login", default=False))
    _signup = settings.get("dashboard", "allow_signup", default=None)
    allow_signup = (not secure) if _signup is None else bool(_signup)   # login servers: closed unless opened
    https_cookies = bool(settings.get("dashboard", "https_cookies", default=False))
    limiter = RateLimiter()
    auto = Service(settings, db)
    app.state.auto = auto
    app.add_middleware(SessionMiddleware, secret_key=auth.secret_key(settings),
                       session_cookie="applymate_session", same_site="strict", https_only=https_cookies,
                       max_age=14 * 24 * 3600)
    app.mount("/static", StaticFiles(directory=str(HERE / "static")), name="static")
    templates = Jinja2Templates(directory=str(HERE / "templates"))
    fields = load_fields(settings)
    env = templates.env
    env.globals.update(STATUSES=STATUSES, JOB_TYPES=JOB_TYPES, SENIORITIES=SENIORITIES,
                       FIELDS=fields, INDUSTRIES=INDUSTRIES, login_required=secure)
    env.globals.update(COUNTRIES=COUNTRIES, MONEY=MONEY, pay_currency_of=pay_currency_of)
    env.globals["job_countries"] = lambda: job_countries(db)
    env.filters["md"] = md.render
    env.filters["money"] = _money
    env.filters["fromjson"] = lambda s: json.loads(s) if isinstance(s, str) and s else (s or [])
    env.filters["posted"] = _posted
    env.filters["posted_more"] = _posted_more
    env.filters["ago"] = _ago
    env.filters["day"] = _day
    env.globals["checked"] = lambda job_id: checked(db, job_id)
    env.filters["flag"] = flag_text
    env.filters["unconfirmed"] = unconfirmed
    env.filters["nice"] = _nice
    # a new address after every change, so browsers never keep an old script with a new page
    env.globals["asset_v"] = hashlib.sha1(b"".join((HERE / "static" / f).read_bytes() for f in ("app.css", "app.js", "live.js", "apply.js", "logo.svg"))).hexdigest()[:10]

    # ------------------------------------------------------------------ helpers
    def user_of(request: Request) -> str | None:
        return request.session.get("user")

    def csrf_token(request: Request) -> str:
        tok = request.session.get("csrf")
        if not tok:
            tok = secrets.token_urlsafe(24)
            request.session["csrf"] = tok
        return tok

    def check_post(request: Request, token: str | None) -> None:
        if not token or not secrets.compare_digest(token, request.session.get("csrf") or ""):
            raise HTTPException(403, "invalid or missing CSRF token; reload the page")
        origin = request.headers.get("origin") or request.headers.get("referer")
        if origin and urlparse(origin).netloc != request.url.netloc:
            raise HTTPException(403, "cross-origin request refused")

    def profile_for(request: Request, pid: str) -> Profile:
        if not user_of(request):
            raise HTTPException(401, "login required")
        if not auth.can_access(settings, user_of(request), pid):
            raise HTTPException(404, "profile not found")  # don't reveal other profiles exist
        try:
            return load_profile(settings, pid)
        except ProfileError:
            raise HTTPException(404, "profile not found")

    def visible_profiles(request: Request) -> list[Profile]:
        allowed = auth.allowed_profiles(settings, user_of(request))
        return [p for p in list_profiles(settings) if p.id in allowed]

    def render(request: Request, name: str, ctx: dict, status: int = 200) -> HTMLResponse:
        base = {"request": request, "csrf": csrf_token(request), "user": user_of(request),
                "profiles": visible_profiles(request) if user_of(request) else [],
                "today": date.today().isoformat()}
        return templates.TemplateResponse(request, name, {**base, **ctx}, status_code=status)

    def client_ip(request: Request) -> str:
        # uvicorn runs with proxy_headers behind the HTTPS proxy, so this is the visitor's address
        return request.client.host if request.client else "?"

    @app.get("/healthz")
    def healthz():
        """For the host's health checks and uptime monitors: the app answers and the database opens."""
        n = db.one("SELECT COUNT(*) n FROM jobs WHERE status='open'")["n"]
        last = db.one("SELECT MAX(finished_at) t FROM runs WHERE dry_run=0")
        return {"ok": True, "open_jobs": n, "last_fetch": (last or {}).get("t")}

    @app.get("/fresh")
    def fresh(after: int = 0):
        """How many open jobs were added after job id `after` (the page polls this)."""
        return {"new": db.one(f"SELECT COUNT(*) n FROM jobs WHERE {shown()} AND id>?", (after,))["n"]}

    def scan_info() -> dict:
        return {"latest_id": db.one("SELECT COALESCE(MAX(id),0) n FROM jobs")["n"],
                "last_scan": (db.one("SELECT MAX(finished_at) t FROM runs WHERE dry_run=0") or {}).get("t")}

    TOKEN_RE = re.compile(r"^[0-9a-f]{32}$")
    upload_dir = lambda: settings.data_dir / "uploads"

    def doc_row(p: Profile, job_id: int) -> dict | None:
        return db.one("SELECT * FROM documents WHERE profile_id=? AND job_id=?", (p.id, job_id))

    def safe_doc_path(p: Profile, path_str: str | None) -> Path | None:
        if not path_str:
            return None
        try:
            path = Path(path_str).resolve()
            base = p.dir.resolve()
        except OSError:
            return None
        if base not in path.parents or not path.is_file():
            return None
        return path

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        resp = await call_next(request)
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("Referrer-Policy", "same-origin")
        resp.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        resp.headers.setdefault("Content-Security-Policy",
                                "default-src 'self'; img-src 'self' data:; style-src 'self'; "
                                "script-src 'self'; frame-src 'self'; object-src 'self'; frame-ancestors 'self'")
        return resp

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException):
        if exc.status_code == 401:
            return RedirectResponse(f"/login?next={request.url.path}", 303)
        if request.headers.get("accept", "").startswith("application/json") or \
                request.headers.get("x-requested-with") == "fetch":
            return JSONResponse({"error": exc.detail}, exc.status_code)
        return render(request, "error.html", {"code": exc.status_code, "detail": exc.detail}, exc.status_code)

    # ------------------------------------------------------------------ auth
    def safe_next(nxt: str | None) -> str:
        return nxt if nxt and nxt.startswith("/") and not nxt.startswith("//") else "/"

    @app.get("/login", response_class=HTMLResponse)
    def login_page(request: Request, next: str = "/"):
        if user_of(request):
            return RedirectResponse(safe_next(next), 303)
        return render(request, "login.html", {"next": safe_next(next)})

    @app.post("/login")
    def login(request: Request, username: str = Form(...), password: str = Form(...),
              csrf: str = Form(None), next: str = Form("/")):
        check_post(request, csrf)
        username = username.strip().lower()
        if not limiter.allow(f"login:{client_ip(request)}", limit=10, window=300) or \
                not limiter.allow(f"login-user:{username}", limit=10, window=900):
            return render(request, "login.html", {"error": "Too many attempts. Wait a few minutes and try again.",
                                                  "next": safe_next(next), "username": username}, 429)
        if not auth.authenticate(settings, username, password):
            return render(request, "login.html", {"error": "Wrong username or password.", "next": safe_next(next),
                                                  "username": username}, 401)
        request.session.clear()
        request.session["user"] = username
        return RedirectResponse(safe_next(next), 303)

    @app.post("/logout")
    def logout(request: Request, csrf: str = Form(None)):
        check_post(request, csrf)
        request.session.clear()
        return RedirectResponse("/jobs", 303)

    # ------------------------------------------------------------------ home + sign up
    @app.get("/", response_class=HTMLResponse)
    def home(request: Request):
        if not user_of(request):
            return RedirectResponse("/jobs", 303)
        ps = visible_profiles(request)
        if len(ps) == 1:
            return RedirectResponse(f"/p/{ps[0].id}/jobs", 303)
        return render(request, "profiles.html", {"profiles": ps})

    @app.get("/profiles/new")
    def new_profile(request: Request):
        return RedirectResponse("/signup", 303)

    def signup_form(request: Request, prefill: dict | None = None, parsed=None, error: str | None = None,
                    status: int = 200):
        return render(request, "signup.html", {"prefill": {"countries": here(request) or "", **(prefill or {})}, "parsed": parsed, "error": error}, status)

    @app.get("/signup", response_class=HTMLResponse)
    def signup_page(request: Request):
        if user_of(request):
            return RedirectResponse("/", 303)
        if not allow_signup:
            raise HTTPException(403, "sign-ups are closed on this server; ask the administrator for an account")
        return signup_form(request)

    @app.post("/signup/resume", response_class=HTMLResponse)
    async def signup_resume(request: Request, resume: UploadFile = File(...), csrf: str = Form(None)):
        check_post(request, csrf)
        if not limiter.allow(f"upload:{client_ip(request)}", limit=20, window=3600):
            raise HTTPException(429, "Too many uploads from your network. Try again later.")
        if not allow_signup:
            raise HTTPException(403, "sign-ups are closed on this server")
        data = await resume.read(MAX_UPLOAD + 1)
        if len(data) > MAX_UPLOAD:
            raise HTTPException(413, "file too large (8 MB max)")
        if not data.startswith(b"%PDF"):
            return signup_form(request, error="Please upload your resume as a PDF.", status=400)
        from ..docs.resume_parse import parse_resume_pdf
        try:
            parsed = parse_resume_pdf(data, settings)
        except Exception as e:  # malformed PDF
            return signup_form(request, error=f"Could not read that PDF: {e}", status=400)
        pf = parsed["profile"]
        token = secrets.token_hex(16)
        upload_dir().mkdir(parents=True, exist_ok=True)
        (upload_dir() / f"{token}.pdf").write_bytes(data)
        prefill = {"resume_token": token, "name": pf["name"], "email": pf["email"], "city": pf["city"],
                   "linkedin": (parsed["master_resume"].get("contact") or {}).get("linkedin") or "",
                   "skills": ", ".join(pf["skills"]), "target_titles": ", ".join(pf["target_titles"]),
                   "certifications_licences": ", ".join(pf["certifications_licences"]),
                   "fields": pf["fields"], "master_yaml": json.dumps(parsed["master_resume"])}
        return signup_form(request, prefill, parsed)

    @app.post("/signup")
    def signup(request: Request, csrf: str = Form(None), username: str = Form(...), password: str = Form(...),
               password2: str = Form(...), name: str = Form(...), email: str = Form(""), city: str = Form(""),
               linkedin: str = Form(""), target_titles: str = Form(""), skills: str = Form(""),
               fields_sel: list[str] = Form([]), job_types: list[str] = Form([]),
               seniority: list[str] = Form([]), certifications_licences: str = Form(""),
               anywhere: str = Form(""), countries: str = Form(""), master_yaml: str = Form(""), resume_token: str = Form("")):
        check_post(request, csrf)
        if not limiter.allow(f"signup:{client_ip(request)}", limit=5, window=3600):
            raise HTTPException(429, "Too many sign-ups from your network. Try again later.")
        if not allow_signup:
            raise HTTPException(403, "sign-ups are closed on this server")
        username = username.strip().lower()
        keep = {"name": name, "email": email, "city": city, "countries": countries, "linkedin": linkedin, "target_titles": target_titles, "skills": skills,
                "certifications_licences": certifications_licences, "fields": fields_sel,
                "master_yaml": master_yaml, "username": username, "resume_token": resume_token}
        problem = None
        if not USERNAME_RE.match(username):
            problem = "Username: 3 to 30 lowercase letters, digits, - or _."
        elif auth.user_exists(settings, username) or settings.profiles_dir.joinpath(username).exists():
            problem = "That username is taken. Pick another."
        elif len(password) < 10:
            problem = "Password must be at least 10 characters."
        elif password != password2:
            problem = "The two passwords don't match."
        elif not name.strip():
            problem = "Enter your full name."
        elif not linkedin_link(linkedin):
            problem = LINKEDIN_HELP
        elif country_list(countries)[1]:
            problem = f"“{country_list(countries)[1][0][:60]}” isn't a country ApplyMate knows. Check the spelling."
        if problem:
            return signup_form(request, keep, error=problem, status=400)
        split = lambda v: [x.strip() for x in v.split(",") if x.strip()]
        data = {"target_titles": split(target_titles), "skills": split(skills),
                "fields": [f for f in fields_sel if f in fields], "job_types": job_types or None,
                "seniority": seniority or None, "certifications_licences": split(certifications_licences),
                "preferred_locations": [city] if city else None, "anywhere_in_canada": bool(anywhere) or not city,
                "countries": country_list(countries)[0]}
        master = None
        if master_yaml:
            try:
                master = json.loads(master_yaml)
                master.setdefault("contact", {}).update({k: v for k, v in
                                                          {"name": name, "email": email, "city": city}.items() if v})
            except (ValueError, AttributeError):
                master = None
        try:
            p = create_profile(settings, name.strip(), username, email, city, data, master)
            m = connectors.read_master(p)
            m.setdefault("contact", {})["linkedin"] = linkedin_link(linkedin)
            dump_yaml(m, p.path("master_resume.yaml"))
            auth.add_user(settings, username, password, [p.id])
        except (ProfileError, ValueError) as e:
            return signup_form(request, keep, error=str(e), status=400)
        if TOKEN_RE.match(resume_token or ""):
            up = upload_dir() / f"{resume_token}.pdf"
            if up.is_file():
                up.replace(p.original_resume)
        from ..pipeline import score_profile
        score_profile(settings, db, p, force=True)
        request.session.clear()
        request.session["user"] = username
        return RedirectResponse(f"/p/{p.id}/jobs?welcome=1", 303)

    # ------------------------------------------------------------------ public job board (no account)
    def public_job(job_id: int) -> dict:
        j = db.one(f"SELECT j.*, {REPOSTED} AS reposted FROM jobs j WHERE j.id=?", (job_id,))
        if not j:
            raise HTTPException(404, "job not found")
        jd = (read_jd(j) or "").split("\n---\n", 1)[-1]
        return {"j": j, "jd_html": md.render(jd)}

    @app.get("/jobs", response_class=HTMLResponse)
    def public_jobs(request: Request):
        q = filters_in(request)
        first = first_country(request, q)
        params = SearchParams.from_dict({k: v for k, v in q.items() if k not in PAGE_KEYS})
        params.country = params.country or first
        params.limit = NO_LIMIT
        rows = search(db, settings, None, params, light=True)
        if q.get("hide_reposts"):
            rows = [r for r in rows if not r["reposted"]]
        sort = q.get("sort", "posted")
        rows = _sort(rows, sort if sort in SORT_KEYS else "posted",
                     q.get("dir", "asc" if sort in ("deadline", "company") else "desc"))
        total, per_page = len(rows), 20
        pages = max(1, -(-total // per_page))
        try:
            page = min(max(1, int(q.get("page", 1))), pages)
        except ValueError:
            page = 1
        rows = fill(db, rows[(page - 1) * per_page: page * per_page])
        try:
            sel = int(q.get("sel") or 0)
        except ValueError:
            sel = 0
        return render(request, "public_jobs.html", {**scan_info(), "open_drawer": bool(sel),
            "first": first, "locate": True,
            "rows": rows, "params": params, "q": q, "total": total, "page": page, "pages": pages, "sel": sel,
            "n_all": db.one(f"SELECT COUNT(*) n FROM jobs WHERE {shown()}")["n"],
            "n_companies": db.one(f"SELECT COUNT(DISTINCT company_key) n FROM jobs WHERE {shown()}")["n"],
            **(public_job(sel) if sel else {}),
            "qs": lambda **kw: urlencode({k: v for k, v in {**q, **kw}.items() if v not in (None, "")})})

    @app.get("/job/{job_id}", response_class=HTMLResponse)
    def public_job_page(request: Request, job_id: int):
        return render(request, "public_job.html", public_job(job_id))

    @app.get("/job/{job_id}/pane", response_class=HTMLResponse)
    def public_job_pane(request: Request, job_id: int):
        return render(request, "_public_pane.html", public_job(job_id))

    def resume_settings(p: Profile) -> dict:
        dates = lambda d: f"{d[1]:02}/{d[0]}" if d else ""
        jobs = [{**e, "from": dates(job_span(e)[0]), "to": dates(job_span(e)[1]), "now": job_span(e)[2]}
                for e in p.master_resume().get("experience") or [] if isinstance(e, dict)]
        schools = [{**e, "school": e.get("school") or e.get("company"), "credential": e.get("credential") or e.get("title"),
                    "from": dates(job_month(e.get("start"))), "to": dates(job_month(e.get("end") or e.get("date")))}
                   for e in p.master_resume().get("education") or [] if isinstance(e, dict)]
        return {"jobs_done": jobs, "schools": schools, "linkedin": (connectors.read_master(p).get("contact") or {}).get("linkedin") or "",
                "resume_prompt": p.resume_prompt(), "resume_rules": p.get("resume_rules") or {},
                "extra_skills": ", ".join(s for v in (connectors.read_master(p).get("confirmed_skills") or {}).values() for s in v)}

    @app.post("/p/{pid}/resume-settings")
    def save_resume_settings(request: Request, pid: str, csrf: str = Form(None), linkedin: str = Form(""),
                             resume_prompt: str = Form(""), style: str = Form(None), earliest_start: str = Form(None),
                             extra_skills: str = Form(None)):
        """The LinkedIn link every resume carries, and the person's own instructions for their documents."""
        check_post(request, csrf)
        p = profile_for(request, pid)
        link = linkedin_link(linkedin)
        if not link:
            return RedirectResponse(f"/p/{pid}/profile?linkedin=bad#resume-settings", 303)
        master = connectors.read_master(p)
        if (master.get("contact") or {}).get("linkedin") != link:
            master["contact"] = {**(master.get("contact") or {}), "linkedin": link}
            connectors.write_master(p, master)
        if extra_skills is not None:
            typed = list(dict.fromkeys(x.strip()[:60] for x in re.split(r"[,\n]", extra_skills) if x.strip()))[:200]
            groups = {g: [s for s in v if s in typed] for g, v in (master.get("confirmed_skills") or {}).items()}
            new = [s for s in typed if not any(s in v for v in groups.values())]
            groups = {g: v for g, v in ({**groups, "More": [*groups.get("More", []), *new]}).items() if v}
            if groups != (master.get("confirmed_skills") or {}):
                master["confirmed_skills"] = groups
                connectors.write_master(p, master)
        rules = dict(p.get("resume_rules") or {})
        if style in ("standard", "centered"):
            rules["style"] = style
        if earliest_start is not None:
            rules["earliest_start"] = earliest_start if re.fullmatch(r"20\d\d-(0[1-9]|1[0-2])", earliest_start) else ""
        if rules != (p.get("resume_rules") or {}):
            p.data["resume_rules"] = rules
            p.save()
        p.path("resume_prompt.md").write_text(resume_prompt.replace("\r\n", "\n")[:8000], encoding="utf-8")
        return RedirectResponse(f"/p/{pid}/profile?linkedin=ok#resume-settings", 303)

    @app.get("/p/{pid}/profile", response_class=HTMLResponse)
    def edit_profile(request: Request, pid: str, linkedin: str = "", history: str = "",
                     education: str = "", looking: str = "", details: str = ""):
        p = profile_for(request, pid)
        return render(request, "profile_edit.html", {
            "p": p, "here": here(request), "settings_note": {"ok": "Saved.", "bad": LINKEDIN_HELP}.get(linkedin),
            "settings_ok": linkedin == "ok", "history_note": "Saved." if history == "ok" else history[:300], "history_ok": history == "ok",
            "school_note": "Saved." if education == "ok" else education[:300], "school_ok": education == "ok",
            "look": profile_form.looking_for(p.data), "looking": looking[:300], "det": profile_form.details(connectors.read_master(p)),
            "details": details[:300], "PF": profile_form,
            "cover_base": "" if "master_resume.yaml" in p.cover_letter_base() else p.cover_letter_base(), "has_resume": p.original_resume.is_file(), **resume_settings(p),
            "apps": applications_by_company(db, p.id)})

    lines = lambda t: [x for x in (re.sub(r"^\s*[•*-]\s*", "", y).strip()[:600] for y in str(t).splitlines()[:40]) if x]

    @app.post("/p/{pid}/education")
    async def save_education(request: Request, pid: str):
        """Every school the person went to, as forms and resumes should show it."""
        form = await request.form()
        check_post(request, form.get("csrf"))
        p = profile_for(request, pid)
        master = connectors.read_master(p)
        rows, err = [dict(e) for e in master.get("education") or []], ""
        for i in range(len(rows) + 1):
            v = {k: " ".join(str(form.get(f"{k}{i}") or "").split())[:200] for k in ("school", "credential", "program", "city", "gpa", "start", "end")}
            if i == len(rows):
                if not v["school"] and not v["credential"]:
                    break
                rows.append({})
            elif f"school{i}" not in form:
                continue
            start, end = job_month(v["start"]), job_month(v["end"])
            if not v["school"] or not v["credential"] or v["start"] and not start or v["end"] and not end or start and end and end < start:
                err = f"{v['school'] or 'The new school'}: fill in the school and what you studied for, and write dates as MM/YYYY with the end after the start."
                break
            e = rows[i]
            names = {"school": "company" if "company" in e and "school" not in e else "school", "credential": "title" if "title" in e and "credential" not in e else "credential"}
            for k in ("school", "credential", "program", "city", "gpa"):
                if v[k]:
                    e[names.get(k, k)] = v[k]
                else:
                    e.pop(k, None)
            if start or end:
                e.pop("date", None)
            for k, d in (("start", start), ("end", end)):
                if d:
                    e[k] = f"{MONTHS[d[1] - 1].capitalize()} {d[0]}"
        if not err:
            master["education"] = rows
            connectors.write_master(p, master)
        return RedirectResponse(f"/p/{pid}/profile?" + urlencode({"education": err or "ok"}) + "#education", 303)

    @app.post("/p/{pid}/history")
    async def save_history(request: Request, pid: str):
        """Job titles, places and dates. Forms are checked against these."""
        form = await request.form()
        check_post(request, form.get("csrf"))
        p = profile_for(request, pid)
        master = connectors.read_master(p)
        rows, err = [dict(e) for e in master.get("experience") or []], ""
        for i in range(len(rows) + 1):
            v = {k: " ".join(str(form.get(f"{k}{i}") or "").split())[:200] for k in ("title", "company", "city", "start", "end")}
            if i == len(rows):
                if not v["title"] and not v["company"]:
                    break
                rows.append({"bullets": []})
            elif f"title{i}" not in form:
                continue
            start, end, now = job_month(v["start"]), job_month(v["end"]), form.get(f"now{i}") == "1"
            if not v["title"] or not v["company"] or not start or not (end or now) or end and not now and end < start:
                err = f"{v['company'] or v['title'] or 'The new job'}: fill in the title, company, start date and end date as MM/YYYY, with the end after the start."
                break
            text = lambda d: f"{MONTHS[d[1] - 1].capitalize()} {d[0]}"
            e = rows[i]
            for k in ("start", "end", "date"):
                e.pop(k, None)
            e.update(title=v["title"], company=v["company"], city=v["city"])
            e.update({"date": text(start)} if not now and start == end else {"start": text(start), "end": "Present" if now else text(end)})
            if f"did{i}" in form:
                e["bullets"] = lines(form[f"did{i}"])
        if not err:
            master["experience"] = rows
            connectors.write_master(p, master)
        return RedirectResponse(f"/p/{pid}/profile?" + ("history=ok" if not err else urlencode({"history": err})) + "#history", 303)

    @app.post("/p/{pid}/profile")
    async def save_looking_for(request: Request, pid: str):
        """What the person is looking for: it decides which jobs they see and in what order."""
        form = await request.form()
        check_post(request, form.get("csrf"))
        p = profile_for(request, pid)
        err = profile_form.save_looking_for(p.data, form, fields)
        if not err:
            p.save()
            await run_in_threadpool(rescore, p)
        return RedirectResponse(f"/p/{pid}/profile?" + urlencode({"looking": err or "ok"}) + "#looking", 303)

    @app.post("/p/{pid}/details")
    async def save_details(request: Request, pid: str):
        """Contact details, skills, projects, licences: the facts resumes are built from."""
        form = await request.form()
        check_post(request, form.get("csrf"))
        p = profile_for(request, pid)
        master = connectors.read_master(p)
        err = profile_form.save_details(master, form)
        if not err:
            connectors.write_master(p, master)
            p.path("cover_letter_base.md").write_text(str(form.get("cover_base") or "").replace("\r\n", "\n")[:8000], encoding="utf-8")
            await run_in_threadpool(rescore, p)
        return RedirectResponse(f"/p/{pid}/profile?" + urlencode({"details": err or "ok"}) + "#details", 303)

    # ------------------------------------------------------------------ jobs
    APPLIED = ("applied", "assessment", "interview", "offer")
    TABS = ("matches", "all", "liked", "applied", "hidden", "flagged")
    PAGE_KEYS = ("sort", "dir", "tab", "page", "sel", "hide_applied", "hide_reposts")

    def here(request: Request) -> str | None:
        """The country the person's computer is in. The page puts its time zone in a cookie."""
        return country_of_zone(unquote(request.cookies.get("tz", "")))

    def first_country(request: Request, q: dict, p: Profile | None = None, tab: str = "all") -> str:
        """The country the lists show: from the person's settings, else from where they are. A typed place is used instead."""
        if q.get("location") or tab not in ("matches", "all", "flagged"):
            return ""
        chosen = str(p.data.get("browse_country") or "") if p else ""
        if chosen:
            return "" if chosen == "any" else country_name(chosen) or ""
        land = here(request) or ""
        works = [country_name(str(c)) or str(c) for c in (p.data.get("countries") if p else None) or []]
        return "" if tab != "all" and works and land not in works else land      # away from where they can work: an empty list helps nobody

    def filters_in(request: Request) -> dict:
        """The filters in the address. Old links may still carry ones the page no longer has: the country and pay are set in the profile."""
        return {k: v for k, v in request.query_params.items() if k not in ("country", "auto", "min_pay", "currency", "min_score")}

    def _jobs_rows(p: Profile, q: dict, tab: str, first: str = "") -> tuple[list[dict], SearchParams]:
        params = SearchParams.from_dict({k: v for k, v in q.items() if k not in PAGE_KEYS})
        if first and (tab == "all" or [country_name(str(c)) for c in p.data.get("countries") or []] != [first]):    # else they are all there already
            params.country = first
        params.limit = NO_LIMIT                    # sorted and split into pages later; cutting here would hide new jobs
        if tab in ("all", "liked", "applied", "hidden"):   # every open posting, scored for this profile
            rows = stored_list(db, p, params, closed_too=tab in ("liked", "applied"), light=True)
        elif tab == "flagged":
            rows = default_list(db, p, params, flagged=True)
        elif params.is_blank():
            rows = default_list(db, p, params, flagged=False)
        else:
            params.include_flagged = False
            rows = search(db, settings, p, params)
            if params.keywords:                    # they look for something: show all of it, what fits them first
                have = {r["id"] for r in rows}
                lands = [] if params.country or params.location else [country_name(str(c)) or str(c) for c in p.data.get("countries") or []]
                more = [r for r in stored_list(db, p, params, light=True) if r["id"] not in have and (not lands or r["country"] in lands)]
                for r in more:
                    r["beside"] = True
                rows += more
        mk = marks(db, p.id)
        for r in rows:
            m = mk.get(r["id"]) or {}
            r["liked"], r["hidden"] = m.get("liked", 0), m.get("hidden", 0)
        if tab == "liked":
            rows = [r for r in rows if r["liked"]]
        elif tab == "applied":
            rows = [r for r in rows if (r.get("app_status") or "new") in APPLIED]
        elif tab == "hidden":
            rows = [r for r in rows if r["hidden"]]
        else:
            rows = [r for r in rows if not r["hidden"]]
        if q.get("hide_applied") and tab != "applied":
            rows = [r for r in rows if (r.get("app_status") or "new") not in APPLIED]
        if q.get("hide_reposts"):
            rows = [r for r in rows if not r.get("reposted")]
        return rows, params

    def pane_ctx(p: Profile, job_id: int) -> dict:
        j = db.one(f"SELECT j.*, {REPOSTED} AS reposted, pj.score, pj.matched_json, pj.missing_json, pj.flagged, pj.flag_reasons_json,"
                   " pj.breakdown_json, pj.drop_reason, a.status AS app_status, a.notes AS app_notes,"
                   " COALESCE(m.liked,0) AS liked, COALESCE(m.hidden,0) AS hidden FROM jobs j"
                   " LEFT JOIN profile_jobs pj ON pj.job_id=j.id AND pj.profile_id=?"
                   " LEFT JOIN applications a ON a.job_id=j.id AND a.profile_id=?"
                   " LEFT JOIN job_marks m ON m.job_id=j.id AND m.profile_id=? WHERE j.id=?",
                   (p.id, p.id, p.id, job_id))
        if not j:
            raise HTTPException(404, "job not found")
        jd = read_jd(j) or ""
        body = jd.split("\n---\n", 1)[-1]
        d = doc_row(p, job_id)
        notes_md = ""
        if d:
            np_ = safe_doc_path(p, d.get("notes_path"))
            notes_md = np_.read_text(encoding="utf-8") if np_ else ""
        sources = db.q("SELECT source, url, board_key, last_seen, active FROM job_sources WHERE job_id=?", (job_id,))
        events = db.q("SELECT status, at, note FROM application_events WHERE profile_id=? AND job_id=? ORDER BY at",
                      (p.id, job_id))
        auto_row = auto.state(p.id, job_id)
        sub = db.one("SELECT mode, chosen_at FROM submissions WHERE profile_id=? AND job_id=?", (p.id, job_id))
        kit = kit_info(d["folder"]) if d and safe_doc_path(p, d.get("resume_path")) else {}
        return {"auto": auto_row, "auto_open": j["source"] in OPEN_FORMS, "auto_busy": bool(auto_row and auto_row["state"] in BUSY),
                "j": j, "jd_html": md.render(body), "doc": d, "kit": kit, "notes_html": md.render(notes_md),
                "lacking": unproven(settings, db, p, job_id), "used_at": connectors.read_master(p), "sub": sub, "has_resume": p.original_resume.is_file(),
                "sources": sources, "events": events, "breakdown": _breakdown(j, settings)}

    @app.get("/p/{pid}/similar")
    def similar_ready(request: Request, pid: str, q: str = ""):
        """Has Claude answered which titles mean the same as this search? (the page polls this)"""
        profile_for(request, pid)
        return {"ready": ai_match.similar(db, q) is not None}

    @app.get("/p/{pid}/jobs", response_class=HTMLResponse)
    def jobs(request: Request, pid: str):
        p = profile_for(request, pid)
        q = filters_in(request)
        tab = q.get("tab") if q.get("tab") in TABS else "matches"
        first = first_country(request, q, p, tab)
        rows, params = _jobs_rows(p, q, tab, first)
        params.country = params.country or first
        sort = q.get("sort") if q.get("sort") in SORT_KEYS else "score"
        rows = _sort(rows, sort, q.get("dir", "asc" if sort in ("deadline", "company", "title") else "desc"))
        if params.keywords and sort == "score":      # a job named what was typed comes before one that mentions it
            rows.sort(key=lambda r: (bool(r.get("beside")), not r.get("in_title")))
        asking = bool(params.keywords) and ai_match.look_up(settings, db, params.keywords)
        n_alike = sum(1 for r in rows if r.get("alike"))
        total, rows_all = len(rows), rows
        wider = None                                 # nothing that new: say what a longer time shows
        for days, when in ((3, "from the past 3 days"), (7, "from the past week"), (30, "from the past month"), (0, "from any date")):
            if total or not params.posted_within_days or wider or 0 < days <= params.posted_within_days:
                continue
            n = len(_jobs_rows(p, {**q, "posted_within_days": days or ""}, tab, first)[0])
            wider = {"n": n, "days": days or None, "when": when} if n else None
        per_page = 20
        pages = max(1, -(-total // per_page))
        try:
            page = min(max(1, int(q.get("page", 1))), pages)
        except ValueError:
            page = 1
        rows = fill(db, rows[(page - 1) * per_page: page * per_page])
        try:
            sel = int(q.get("sel") or 0)
        except ValueError:
            sel = 0
        pane = pane_ctx(p, sel) if sel else None
        mk = db.one(f"SELECT SUM(m.liked) l, SUM(m.hidden AND {shown('j.')}) h FROM job_marks m JOIN jobs j ON j.id=m.job_id WHERE m.profile_id=?", (p.id,))
        counts = {
            "matches": db.one("SELECT COUNT(*) n FROM profile_jobs pj JOIN jobs j ON j.id=pj.job_id"
                              " LEFT JOIN job_marks m ON m.job_id=j.id AND m.profile_id=pj.profile_id"
                              f" WHERE pj.profile_id=? AND pj.kept=1 AND pj.flagged=0 AND {shown('j.')}"
                              " AND COALESCE(m.hidden,0)=0", (p.id,))["n"],
            "all": db.one(f"SELECT COUNT(*) n FROM jobs WHERE {shown()}" + (" AND country=?" if params.country else ""),
                          (params.country,) if params.country else ())["n"] - (mk["h"] or 0),
            "liked": mk["l"] or 0, "hidden": mk["h"] or 0,
            "applied": db.one("SELECT COUNT(*) n FROM applications WHERE profile_id=? AND status IN"
                              " ('applied','assessment','interview','offer')", (p.id,))["n"],
            "flagged": db.one("SELECT COUNT(*) n FROM profile_jobs pj JOIN jobs j ON j.id=pj.job_id"
                              " LEFT JOIN job_marks m ON m.job_id=j.id AND m.profile_id=pj.profile_id"
                              f" WHERE pj.profile_id=? AND pj.kept=1 AND pj.flagged=1 AND {shown('j.')} AND COALESCE(m.hidden,0)=0",
                              (p.id,))["n"],
        }
        return render(request, "jobs.html", {**scan_info(), "p": p, "rows": rows, "params": params, "q": q, "tab": tab,
                                             "first": first, "wider": wider, "asking": asking, "n_alike": n_alike, "n_fit": sum(1 for r in rows_all if not r.get("beside")),
                                             "locate": not p.data.get("browse_country"),
                                             "total": total, "page": page, "pages": pages, "sel": sel,
                                             "counts": counts, "n_flagged": counts["flagged"],
                                             "open_drawer": bool(pane), **(pane or {}),
                                             "qs": lambda **kw: urlencode({k: v for k, v in {**q, **kw}.items()
                                                                           if v not in (None, "")})})

    @app.get("/p/{pid}/job/{job_id}", response_class=HTMLResponse)
    def job_detail(request: Request, pid: str, job_id: int):
        p = profile_for(request, pid)
        return render(request, "job.html", {"p": p, **pane_ctx(p, job_id)})

    @app.get("/p/{pid}/job/{job_id}/pane", response_class=HTMLResponse)
    def job_pane(request: Request, pid: str, job_id: int):
        p = profile_for(request, pid)
        return render(request, "_pane.html", {"p": p, **pane_ctx(p, job_id)})

    @app.post("/p/{pid}/job/{job_id}/mark")
    def mark_job(request: Request, pid: str, job_id: int, csrf: str = Form(None),
                 liked: str = Form(None), hidden: str = Form(None)):
        check_post(request, csrf)
        p = profile_for(request, pid)
        flag = lambda v: None if v is None else v in ("1", "true", "on")
        try:
            m = set_mark(db, p.id, job_id, liked=flag(liked), hidden=flag(hidden))
        except TrackerError as e:
            return JSONResponse({"ok": False, "error": str(e)}, 400)
        return JSONResponse({"ok": True, **m})

    @app.post("/p/{pid}/job/{job_id}/skills")
    async def confirm_skills(request: Request, pid: str, job_id: int):
        """Skills the posting asks for that the person says they have, and where they used each one."""
        form = await request.form()
        check_post(request, form.get("csrf"))
        p = profile_for(request, pid)
        master, had = connectors.read_master(p), await run_in_threadpool(unproven, settings, db, p, job_id)
        picked = [k for k in had if k in form.getlist("have")]
        for k in picked:
            m = re.fullmatch(r"([ep])(\d{1,3})", str(form.get(f"where_{had.index(k)}") or ""))
            rows = master.get({"e": "experience", "p": "projects"}[m.group(1)]) or [] if m else []
            if m and int(m.group(2)) < len(rows):
                e = rows[int(m.group(2))]
                e["tech"] = [*(e.get("tech") or []), k]
        if picked:
            sk = master.get("skills") or {}
            master["skills"] = {**sk, "Additional skills": [*(sk.get("Additional skills") or []), *picked]} if isinstance(sk, dict) else [*sk, *picked]
            p.data["skills"] = [*(p.data.get("skills") or []), *picked]
            connectors.write_master(p, master)
            p.save()
            await run_in_threadpool(rescore, p)
        return RedirectResponse(f"/p/{pid}/job/{job_id}#resume", 303)

    @app.post("/p/{pid}/job/{job_id}/ask")
    def ask_copilot(request: Request, pid: str, job_id: int, csrf: str = Form(None),
                    question: str = Form(""), history: str = Form("[]")):
        check_post(request, csrf)
        p = profile_for(request, pid)
        ctx = pane_ctx(p, job_id)
        j = ctx["j"]
        jd = (read_jd(j) or "").split("\n---\n", 1)[-1]
        try:
            hist = json.loads(history or "[]")
        except ValueError:
            hist = []
        match = {"score": j.get("score"), "matched_skills": json.loads(j.get("matched_json") or "[]"),
                 "missing_skills": json.loads(j.get("missing_json") or "[]"),
                 "not_a_match_because": j.get("drop_reason"),
                 "flags": [f.get("reason") for f in json.loads(j.get("flag_reasons_json") or "[]")],
                 "component_scores_0_to_1": {b["key"]: b["value"] for b in ctx["breakdown"]}}
        try:
            answer = copilot.ask(question, hist, j, jd, p.master_resume(), match,
                                 model=settings.get("tailoring", "model", default="claude-opus-5-5"))
        except copilot.CopilotError as e:
            return JSONResponse({"ok": False, "error": str(e)}, 200)
        return JSONResponse({"ok": True, "answer": answer})

    @app.post("/p/{pid}/job/{job_id}/generate")
    def generate(request: Request, pid: str, job_id: int, csrf: str = Form(None), force: str = Form(""),
                 instructions: str = Form("")):
        check_post(request, csrf)
        p = profile_for(request, pid)
        from ..docs.builder import TailorError, tailor_job
        from ..docs.render import RenderError
        try:
            res = tailor_job(settings, db, p, job_id, force=bool(force), extra_instructions=instructions[:2000])
        except (TailorError, RenderError) as e:
            return JSONResponse({"ok": False, "error": str(e)}, 400)
        return JSONResponse({"ok": True, "reused": res.get("reused", False), "coverage": res.get("coverage"),
                             "before": res.get("before_coverage"), "parse_ok": bool(res.get("parse_ok")),
                             "notes": res.get("notes") or []})

    @app.get("/p/{pid}/doc/{job_id}/{kind}")
    def download(request: Request, pid: str, job_id: int, kind: str, inline: int = 0):
        p = profile_for(request, pid)
        d = doc_row(p, job_id)
        if not d:
            raise HTTPException(404, "Not generated yet")
        if kind == "zip":
            files = [safe_doc_path(p, f) for f in kit_info(d["folder"]).get("files", {}).values()] or \
                [safe_doc_path(p, d.get(k)) for k in ("resume_path", "cover_path")]
            files = [f for f in files if f]
            if not files:
                raise HTTPException(404, "Not generated yet")
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
                for f in files:
                    z.write(f, f.name)
            name = re.split(r"_(?:Resume|CoverLetter)_", files[0].name)[0] + "_" + Path(d["folder"]).parent.name.replace(" ", "_") + ".zip"
            return Response(buf.getvalue(), media_type="application/zip",
                            headers={"Content-Disposition": f'attachment; filename="{name}"'})
        col = {"resume": "resume_path", "cover": "cover_path", "notes": "notes_path"}.get(kind)
        f = safe_doc_path(p, d.get(col) if col else kit_info(d["folder"]).get("files", {}).get(kind))
        if not f:
            raise HTTPException(404, "Not generated yet")
        media = {".md": "text/markdown; charset=utf-8", ".pdf": "application/pdf", ".json": "application/json",
                 ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"}[f.suffix]
        disp = "inline" if inline else "attachment"
        return FileResponse(f, media_type=media, headers={"Content-Disposition": f'{disp}; filename="{f.name}"'})

    @app.post("/p/{pid}/resume")
    async def upload_resume(request: Request, pid: str, resume: UploadFile = File(...), csrf: str = Form(None)):
        check_post(request, csrf)
        p = profile_for(request, pid)
        data = await resume.read(MAX_UPLOAD + 1)
        if len(data) > MAX_UPLOAD:
            raise HTTPException(413, "file too large (8 MB max)")
        if not data.startswith(b"%PDF"):
            raise HTTPException(400, "Please upload your resume as a PDF.")
        p.original_resume.write_bytes(data)
        try:  # offer anything new in it for the resumes built per job
            connectors.remember(p, "resume", connectors.read_resume(data))
        except connectors.ConnectorError:
            return RedirectResponse(f"/p/{pid}/profile#resume", 303)
        return RedirectResponse(f"/p/{pid}/connections?done=resume", 303)

    # ------------------------------------------------------------------ connected accounts
    def connections_page(request: Request, p: Profile, error: str | None = None, source: str | None = None,
                         typed: str = "", status: int = 200, **ctx):
        master = connectors.read_master(p)
        saved = connectors.load(p)
        contact = master.get("contact") or {}
        gh = (saved.get("github") or {}).get("items", {}).get("contact", {})
        guess = {"github": contact.get("github") or "",
                 "portfolio": contact.get("portfolio") or gh.get("portfolio") or ""}
        cards = []
        for key, label in connectors.SOURCES.items():
            c = saved.get(key)
            if key == "resume" and not c:
                continue
            cards.append({"key": key, "label": label, "c": c, "typed": typed if key == source and typed else
                          (c or {}).get("address") or guess.get(key, ""), "error": error if key == source else None,
                          "rows": connectors.review(c["items"], master) if c else []})
        return render(request, "connections.html", {"p": p, "cards": cards, "added": -1, "removed": -1, **ctx}, status)

    @app.get("/p/{pid}/connections", response_class=HTMLResponse)
    def connections(request: Request, pid: str, done: str = "", added: int = -1, removed: int = -1):
        return connections_page(request, profile_for(request, pid), done=done, added=added, removed=removed)

    def connector_turn(request: Request, p: Profile) -> None:
        if not limiter.allow(f"connect:{p.id}", limit=20, window=3600) or \
                not limiter.allow(f"connect-ip:{client_ip(request)}", limit=40, window=3600):
            raise HTTPException(429, "Too many imports in the last hour. Try again later.")

    @app.post("/p/{pid}/connections/apply")
    def apply_connection(request: Request, pid: str, csrf: str = Form(None), source: str = Form(...),
                         item: list[str] = Form([])):
        check_post(request, csrf)
        p = profile_for(request, pid)
        c = connectors.load(p).get(source)
        if source not in connectors.SOURCES or not c:
            raise HTTPException(404, "not connected")
        master = connectors.read_master(p)
        n = connectors.apply_items(c["items"], set(item), master, source)
        if n:
            connectors.write_master(p, master)
            rescore(p)
        return RedirectResponse(f"/p/{pid}/connections?added={n}", 303)

    @app.post("/p/{pid}/connections/disconnect")
    def disconnect(request: Request, pid: str, csrf: str = Form(None), source: str = Form(...),
                   remove: str = Form("")):
        check_post(request, csrf)
        p = profile_for(request, pid)
        saved = connectors.load(p)
        if source not in connectors.SOURCES or source not in saved:
            raise HTTPException(404, "not connected")
        n = 0
        if remove:
            master = connectors.read_master(p)
            n = connectors.remove_source(master, source)
            if n:
                connectors.write_master(p, master)
                rescore(p)
        del saved[source]
        connectors.save(p, saved)
        return RedirectResponse(f"/p/{pid}/connections?removed={n}", 303)

    @app.post("/p/{pid}/connections/{source}")
    def connect(request: Request, pid: str, source: str, csrf: str = Form(None), address: str = Form("")):
        check_post(request, csrf)
        p = profile_for(request, pid)
        fetch = {"github": connectors.fetch_github, "portfolio": connectors.fetch_portfolio}.get(source)
        if not fetch:
            raise HTTPException(404, "unknown account type")
        connector_turn(request, p)
        try:
            found = fetch(address[:300], connector_http(settings))
        except connectors.ConnectorError as e:
            return connections_page(request, p, str(e), source, address[:300], 400)
        connectors.remember(p, source, found)
        return RedirectResponse(f"/p/{pid}/connections?done={source}#{source}", 303)

    def rescore(p: Profile) -> None:
        from ..pipeline import score_profile
        score_profile(settings, db, load_profile(settings, p.id), force=True)

    @app.get("/p/{pid}/resume.pdf")
    def my_resume(request: Request, pid: str, inline: int = 0):
        p = profile_for(request, pid)
        if not p.original_resume.is_file():
            raise HTTPException(404, "No resume uploaded yet")
        name = ((p.name or p.id).replace(" ", "_")) + "_Resume.pdf"
        return FileResponse(p.original_resume, media_type="application/pdf",
                            headers={"Content-Disposition": f'{"inline" if inline else "attachment"}; filename="{name}"'})

    @app.post("/p/{pid}/job/{job_id}/apply")
    def start_apply(request: Request, pid: str, job_id: int, csrf: str = Form(None), mode: str = Form(...)):
        """Pick how to apply: with your own resume as-is, or with one built for this job.
        Records the choice (shown on the Profile page by company) and returns the employer's apply link."""
        check_post(request, csrf)
        p = profile_for(request, pid)
        j = db.one("SELECT id, apply_url FROM jobs WHERE id=?", (job_id,))
        if not j:
            raise HTTPException(404, "job not found")
        if mode == "original":
            if not p.original_resume.is_file():
                return JSONResponse({"ok": False, "need_resume": True,
                                     "error": "Upload your resume on your Profile page first."}, 200)
            record_submission(db, p.id, job_id, "original", str(p.original_resume), None)
            files = {"resume_url": f"/p/{pid}/resume.pdf", "cover_url": None}
        elif mode == "tailored":
            from ..docs.builder import TailorError, tailor_job
            from ..docs.render import RenderError
            try:
                res = tailor_job(settings, db, p, job_id)
            except (TailorError, RenderError) as e:
                return JSONResponse({"ok": False, "error": f"Could not build the resume: {e}"}, 200)
            record_submission(db, p.id, job_id, "tailored", res.get("resume_path"), res.get("cover_path"))
            files = {"resume_url": f"/p/{pid}/doc/{job_id}/resume", "cover_url": f"/p/{pid}/doc/{job_id}/cover"}
        else:
            return JSONResponse({"ok": False, "error": "unknown apply option"}, 400)
        return JSONResponse({"ok": True, "mode": mode, "apply_url": j["apply_url"], **files})

    # ------------------------------------------------------------------ auto apply
    def answers_page(request: Request, p: Profile, note: str = ""):
        data, guess = app_answers.load(p), app_answers.suggestions(p.master_resume())
        return render(request, "answers.html", {
            "p": p, "a": data["answers"], "guess": guess,
            "groups": app_answers.groups_for(app_answers.home_country({**guess, **{k: v for k, v in data["answers"].items() if v}})),
            "extra": data["extra"], "pending": data["pending"], "auto_submit": data["auto_submit"],
            "left": app_answers.missing(data), "note": note, "off": available(settings)})

    @app.get("/p/{pid}/answers", response_class=HTMLResponse)
    def answers_form(request: Request, pid: str, saved: str = ""):
        return answers_page(request, profile_for(request, pid), "Saved." if saved else "")

    @app.post("/p/{pid}/answers")
    async def save_answers(request: Request, pid: str):
        form = await request.form()
        check_post(request, form.get("csrf"))
        p = profile_for(request, pid)
        data = app_answers.load(p)
        asked = app_answers.groups_for(app_answers.home_country({"country": form.get("country")}))
        for key, q in {x["key"]: x for _t, _h, qs in asked for x in qs}.items():
            v = str(form.get(key) or "").strip()[:300]
            if v and q["options"] and v not in q["options"]:
                continue
            data["answers"][key] = v
        lands = form.getlist("xc") or [""] * len(form.getlist("xq"))
        rows = [{"q": str(q)[:600], "a": str(v).strip()[:3000], **({"country": str(c)[:60]} if c else {})}
                for q, v, c in zip(form.getlist("xq"), form.getlist("xa"), lands)]
        done = [x for x in rows if x["q"] and x["a"]]
        data["extra"] = done[:200]
        data["pending"] = [x for x in data["pending"] if x["q"] not in {d["q"] for d in done}
                           and x["q"] not in form.getlist("forget")]
        data["auto_submit"] = form.get("auto_submit") == "1"
        app_answers.save(p, data)
        return RedirectResponse(f"/p/{pid}/answers?saved=1", 303)

    @app.post("/p/{pid}/job/{job_id}/auto")
    def auto_apply(request: Request, pid: str, job_id: int, csrf: str = Form(None), checked: str = Form("")):
        check_post(request, csrf)
        try:
            auto.add(profile_for(request, pid), job_id, checked=checked == "1")
            auto.base = str(request.base_url).rstrip("/")
        except CantApply as e:
            return JSONResponse({"ok": False, "error": str(e), "setup": e.setup}, 200)
        return JSONResponse({"ok": True, "open": f"/p/{pid}/job/{job_id}/apply" if auto.one_window() else None})

    @app.get("/p/{pid}/job/{job_id}/apply", response_class=HTMLResponse)
    def auto_screen(request: Request, pid: str, job_id: int):
        """The employer's page and the chat, together."""
        p = profile_for(request, pid)
        row, token = auto.state(p.id, job_id), auto.token(p.id, job_id)
        if not auto.one_window() or not token and not (row and row["state"] in BUSY):
            return RedirectResponse(f"/p/{pid}/job/{job_id}", 303)
        j = db.one("SELECT * FROM jobs WHERE id=?", (job_id,))
        return render(request, "apply.html", {"p": p, "j": j, "token": token or ""})

    @app.get("/p/{pid}/job/{job_id}/auto")
    def auto_state(request: Request, pid: str, job_id: int):
        s = auto.state(profile_for(request, pid).id, job_id)
        if not s:
            return JSONResponse({"state": None})
        out = {"state": s["state"], "note": s["note"], "busy": s["state"] in BUSY, "token": auto.token(pid, job_id)}
        if out["busy"] and auto.one_window():
            out["open"] = f"/p/{pid}/job/{job_id}/apply"
        if s["state"] == "review":
            out["answers"] = [{"q": x["q"], "a": ", ".join(x["a"])[:1500]} for x in auto.shown.get((pid, job_id), [])]
        return JSONResponse(out)

    # The chat window has no login of its own: its random address, known only to the window ApplyMate opens, is the key.
    @app.get("/auto/{token}", response_class=HTMLResponse)
    def auto_chat(request: Request, token: str):
        s = auto.panel(token)
        if not s:
            raise HTTPException(404, "this application has ended")
        return templates.TemplateResponse(request, "live.html", {"token": token, "title": s["title"]})

    @app.get("/auto/{token}/state")
    def auto_chat_state(token: str):
        s = auto.panel(token)
        return JSONResponse(s or {"error": "ended"}, 200 if s else 404)

    @app.post("/auto/{token}/say")
    def auto_chat_say(request: Request, token: str, text: str = Form("")):
        origin = request.headers.get("origin")
        if origin and urlparse(origin).netloc != request.url.netloc:
            raise HTTPException(403, "cross-origin request refused")
        ok = auto.hear(token, text)
        return JSONResponse({"ok": ok}, 200 if ok else 404)

    @app.get("/auto/{token}/live")
    async def auto_live(request: Request, token: str):
        """The employer's page as a stream of pictures, with what the person may do."""
        view = auto.view(token)
        if not view:
            raise HTTPException(404, "this application has ended")

        async def stream():
            seen, told, quiet = -1, None, 0
            view.watchers += 1
            try:
                async for part in pictures(seen, told, quiet):
                    yield part
            finally:
                view.watchers -= 1

        async def pictures(seen, told, quiet):
            while not await request.is_disconnected():
                closed = auto.over(token)
                info, quiet = json.dumps(view.info()), quiet + 1
                if info != told:
                    told, quiet = info, 0
                    yield f"event: info\ndata: {info}\n\n"
                if view.n != seen and view.image:
                    seen, quiet = view.n, 0
                    yield f"data: {view.image}\n\n"
                if closed:
                    yield "event: end\ndata: 1\n\n"
                    return
                if quiet > 500:
                    quiet = 0
                    yield ": still here\n\n"
                await asyncio.sleep(0.02)
        return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-store"})

    @app.post("/auto/{token}/do")
    async def auto_do(request: Request, token: str):
        """The person's clicks and typing, on their way to the employer's page. Never logged."""
        origin = request.headers.get("origin")
        if origin and urlparse(origin).netloc != request.url.netloc:
            raise HTTPException(403, "cross-origin request refused")
        view, body = auto.view(token), await request.body()
        if not view:
            raise HTTPException(404, "this application has ended")
        try:
            things = json.loads(body[:200_000])
        except ValueError:
            raise HTTPException(400, "not understood")
        return JSONResponse({"ok": view.push(things)})

    @app.post("/p/{pid}/job/{job_id}/auto/decide")
    def auto_decide(request: Request, pid: str, job_id: int, csrf: str = Form(None), send: str = Form("")):
        """The person looked at the finished application: send it, or not."""
        check_post(request, csrf)
        if not auto.decide(profile_for(request, pid).id, job_id, send == "1"):
            return JSONResponse({"ok": False, "error": "This application isn't waiting for you any more."}, 200)
        return JSONResponse({"ok": True})

    @app.post("/p/{pid}/job/{job_id}/status")
    def change_status(request: Request, pid: str, job_id: int, csrf: str = Form(None),
                      status: str = Form(...), note: str = Form("")):
        check_post(request, csrf)
        p = profile_for(request, pid)
        try:
            s = set_status(db, p.id, job_id, status, note[:1000] or None)
        except TrackerError as e:
            return JSONResponse({"ok": False, "error": str(e)}, 400)
        if request.headers.get("x-requested-with") == "fetch":
            return JSONResponse({"ok": True, "status": s})
        return RedirectResponse(request.headers.get("referer") or f"/p/{pid}/tracker", 303)

    # ------------------------------------------------------------------ find jobs
    @app.get("/p/{pid}/search", response_class=HTMLResponse)
    def find_jobs(request: Request, pid: str):
        p = profile_for(request, pid)
        q = dict(request.query_params)
        no_profile = q.pop("no_profile", "") in ("1", "on", "true")
        live = q.pop("live", "") in ("1", "on", "true")
        params = SearchParams.from_dict(q)
        params.limit, params.include_dropped = NO_LIMIT, True
        rows, ran, live_note, ruled_out = [], bool(q.get("run")), "", 0
        everything = q.pop("everything", "") == "1"
        if ran:
            if live and not params.keywords and not params.company:
                live_note = "Live search needs a keyword or company (so it doesn't fetch every board)."
            elif live:
                from ..pipeline import run_fetch
                rr = run_fetch(settings, db, company=params.company or None,
                               keywords=[params.keywords] if params.keywords else [],
                               profile_ids=[p.id], max_jobs=400)
                live_note = f"Live fetch finished: {rr.totals().get('new', 0)} new job(s)."
            rows = search(db, settings, None if no_profile else p, params)
            if params.keywords:                                     # a job named what was typed comes before one that mentions it
                rows.sort(key=lambda r: not r.get("in_title"))
            fits = [r for r in rows if not r.get("drop_reason")]
            ruled_out = len(rows) - len(fits)
            rows = fits + [r for r in rows if r.get("drop_reason")] if everything else fits
        total, per_page = len(rows), 20
        pages = max(1, -(-total // per_page))
        page = min(max(1, int(q["page"])), pages) if str(q.get("page", "")).isdigit() else 1
        rows = rows[(page - 1) * per_page: page * per_page]
        keep = {**{k: v for k, v in q.items() if k != "page"}, "no_profile": "1" if no_profile else "", "everything": "1" if everything else ""}
        saved = db.q("SELECT * FROM saved_searches WHERE profile_id=? ORDER BY created_at DESC", (p.id,))
        return render(request, "search.html", {"p": p, "rows": rows, "params": params, "ran": ran,
                                               "no_profile": no_profile, "live": live, "live_note": live_note,
                                               "saved": saved, "qs": urlencode(q), "total": total, "page": page, "pages": pages,
                                               "ruled_out": ruled_out, "everything": everything,
                                               "link": lambda **kw: urlencode({k: v for k, v in {**keep, **kw}.items() if v not in (None, "")})})

    @app.post("/p/{pid}/search/save")
    def save_search(request: Request, pid: str, csrf: str = Form(None), name: str = Form(...),
                    query: str = Form(""), notify: str = Form("")):
        check_post(request, csrf)
        p = profile_for(request, pid)
        from urllib.parse import parse_qsl
        params = SearchParams.from_dict({k: v for k, v in parse_qsl(query) if k not in ("run", "live", "no_profile")})
        db.x("INSERT INTO saved_searches (profile_id, name, params_json, notify, created_at) VALUES (?,?,?,?,?)",
             (p.id, name[:100], json.dumps(params.to_dict()), int(bool(notify)), now_iso()))
        return RedirectResponse(f"/p/{pid}/search", 303)

    @app.post("/p/{pid}/search/{sid}/delete")
    def delete_search(request: Request, pid: str, sid: int, csrf: str = Form(None)):
        check_post(request, csrf)
        p = profile_for(request, pid)
        db.x("DELETE FROM saved_searches WHERE id=? AND profile_id=?", (sid, p.id))
        return RedirectResponse(f"/p/{pid}/search", 303)

    @app.get("/p/{pid}/search/{sid}")
    def run_saved(request: Request, pid: str, sid: int):
        p = profile_for(request, pid)
        s = db.one("SELECT * FROM saved_searches WHERE id=? AND profile_id=?", (sid, p.id))
        if not s:
            raise HTTPException(404, "saved search not found")
        params = json.loads(s["params_json"])
        params["run"] = "1"
        return RedirectResponse(f"/p/{pid}/search?{urlencode(params, doseq=False)}", 303)

    # ------------------------------------------------------------------ company
    @app.get("/p/{pid}/company/{key}", response_class=HTMLResponse)
    def company(request: Request, pid: str, key: str):
        p = profile_for(request, pid)
        rows = db.q("SELECT j.*, pj.score, pj.kept, pj.flagged, pj.drop_reason, a.status AS app_status"
                    " FROM jobs j LEFT JOIN profile_jobs pj ON pj.job_id=j.id AND pj.profile_id=?"
                    " LEFT JOIN applications a ON a.job_id=j.id AND a.profile_id=?"
                    f" WHERE j.company_key=? AND {shown('j.')}"
                    " ORDER BY COALESCE(pj.kept,0) DESC, pj.score DESC", (p.id, p.id, key))
        if not rows:
            exists = db.one("SELECT company FROM jobs WHERE company_key=? LIMIT 1", (key,))
            if not exists:
                raise HTTPException(404, "company not found")
        name = rows[0]["company"] if rows else exists["company"]
        boards = db.q("SELECT * FROM board_health WHERE board_key LIKE ? ORDER BY board_key", (f"%:{key}:%",))
        by = {}
        for r in rows:
            by.setdefault(r.get("job_type") or "other", []).append(r)
        return render(request, "company.html", {"p": p, "name": name, "key": key, "rows": rows,
                                                "by_type": by, "boards": boards})

    # ------------------------------------------------------------------ tracker
    @app.get("/p/{pid}/tracker", response_class=HTMLResponse)
    def tracker(request: Request, pid: str):
        p = profile_for(request, pid)
        rows = list_by_status(db, p.id)
        groups = {s: [r for r in rows if r["app_status"] == s] for s in STATUSES}
        st = stats(db, p.id)
        weekly: dict[str, dict] = {}
        for r in st["weekly"]:
            w = weekly.setdefault(r["week"], {"total": 0, "field": {}, "job_type": {}, "company": {}})
            w["total"] += r["n"]
            for k in ("field", "job_type", "company"):
                w[k][r[k] or "-"] = w[k].get(r[k] or "-", 0) + r["n"]
        top = lambda d: sorted(d.items(), key=lambda x: -x[1])[:3]
        applied = sum(st["by_status"].get(s, 0) for s in ("applied", "assessment", "interview", "offer", "rejected"))
        progressed = sum(st["by_status"].get(s, 0) for s in ("assessment", "interview", "offer"))
        return render(request, "tracker.html", {
            "p": p, "groups": groups, "closing": closing_soon(db, p.id, 7), "by_status": st["by_status"],
            "weekly": sorted(weekly.items(), reverse=True), "top": top, "applied": applied,
            "response_rate": round(100 * progressed / applied) if applied else None})

    @app.get("/p/{pid}/export.csv")
    def export_csv(request: Request, pid: str):
        p = profile_for(request, pid)
        from ..jobio import export_rows
        rows = list_by_status(db, p.id)
        return PlainTextResponse(export_rows(rows), media_type="text/csv",
                                 headers={"Content-Disposition": f'attachment; filename="{p.id}_tracker.csv"'})

    @app.get("/healthz")
    def healthz():
        return {"ok": True}

    return app


# ---------------------------------------------------------------------- helpers
FLAGS = {"citizenship_required": "Asks for citizenship", "pr_required": "Asks for permanent residence or citizenship",
         "security_clearance": "Asks for a security clearance", "french_required": "Asks for French", "own_vehicle": "Asks for your own vehicle",
         "shift_night": "Has night, evening or rotating shifts", "no_sponsorship": "The employer won't sponsor a work permit",
         "union": "Is a unionized job", "return_to_school": "Is only for students going back to school",
         "bachelors_only": "Is only for bachelor's students", "graduating_by": "Has a graduation date rule", "physical_demands": "Has heavy lifting"}


def flag_text(reason: str) -> str:
    return FLAGS.get(reason) or re.sub(r"^requires licence/certification you don't list: ", "Asks for something not on your profile: ", str(reason))


def checked(db: DB, job_id: int) -> dict | None:
    """When this job was last seen on the employer's own hiring site, and whether that is recent."""
    r = db.one("SELECT MAX(last_seen) AS at FROM job_sources WHERE job_id=? AND is_employer_ats=1 AND active=1", (job_id,))
    if not r or not r["at"]:
        return None
    return {"day": _day(r["at"]), "recent": (date.today() - date.fromisoformat(r["at"][:10])).days <= 7}


def _money(r: dict) -> str:
    code = r.get("pay_currency")
    if r.get("pay_text"):
        plain = re.search(r"(?<![A-Z])\$", r["pay_text"]) and code and code not in r["pay_text"].upper()      # "$" alone could be any dollar
        return f"{r['pay_text']} {code}" if plain else r["pay_text"]
    lo, hi, per = r.get("pay_min"), r.get("pay_max"), r.get("pay_period")
    if not lo and not hi:
        return ""
    from ..store import format_pay
    return format_pay(lo, hi, per, code)


BREAKDOWN_LABELS = [("skills", "Skills"), ("title", "Role fit"), ("field", "Field"), ("seniority", "Experience level"),
                    ("location", "Location"), ("pay", "Pay"), ("job_type", "Job type"), ("licences", "Licences")]


def _breakdown(j: dict, settings) -> list[dict]:
    """Per-component match (0..1) with weights, strongest weight first, for the match bars."""
    raw = j.get("breakdown_json")
    try:
        bd = json.loads(raw) if isinstance(raw, str) and raw else (raw or {})
    except ValueError:
        bd = {}
    weights = settings.get("scoring", "weights", default={}) or {}
    out = []
    for key, label in BREAKDOWN_LABELS:
        if key in bd and bd[key] is not None:
            v = max(0.0, min(1.0, float(bd[key])))
            out.append({"key": key, "label": label, "value": round(v, 2), "pct": round(v * 100),
                        "weight": weights.get(key, 0),
                        "tier": "hi" if v >= 0.75 else ("mid" if v >= 0.4 else "lo")})
    return out


NICE = {"co-op": "Co-op", "new-grad": "New grad", "director+": "Director+", "on-site": "On-site",
        "full-time": "Full-time", "part-time": "Part-time"}


def _nice(v) -> str:
    """Display label: "full-time" -> "Full-time", "new-grad" -> "New grad". Values stay as stored."""
    if v is None:
        return ""
    v = str(v)
    return NICE.get(v.lower(), v[:1].upper() + v[1:])


def _posted(j: dict) -> str:
    """'Posted 5 hours ago', or 'Found 3 days ago' when the employer gives no usable posting date."""
    known, when = posted_when(j)
    if not known:
        return "Posting date unknown"
    return f"{'Reposted' if j.get('reposted') and not restamped(j) else 'Posted'} {_ago(when)}"


def _posted_more(j: dict) -> str:
    """The second half of the date label."""
    if restamped(j):
        return f"reposted {_ago(j['posted_at'])}"
    if j.get("reposted"):
        return f"first seen {_day(j['first_seen'])}"
    return "" if posted_when(j)[0] else f"found {_ago(j.get('first_seen'))}"


def _day(d: str | None) -> str:
    """'2026-12-07T22:11:39+00:00' -> 'Dec 7'."""
    t = date.fromisoformat(str(d)[:10])
    return f"{t:%b} {t.day}" + ("" if t.year == date.today().year else f", {t.year}")


def _ago(d: str | None) -> str:
    """'2026-12-04' -> '3 days ago'; a full UTC time less than a day old -> '5 hours ago'."""
    if not d:
        return "recently"
    if "T" in str(d):
        try:
            t = datetime.fromisoformat(str(d)).astimezone()
        except ValueError:
            return str(d)
        mins = int((datetime.now(timezone.utc) - t).total_seconds() // 60)
        if mins < 60:
            return "just now" if mins < 1 else f"{mins} minute{'s' if mins > 1 else ''} ago"
        if mins < 24 * 60:
            return f"{mins // 60} hour{'s' if mins >= 120 else ''} ago"
        d = t.date().isoformat()                           # the viewer's local day
    try:
        n = (date.today() - date.fromisoformat(str(d)[:10])).days
    except ValueError:
        return str(d)
    if n <= 0:
        return "today"
    if n == 1:
        return "yesterday"
    if n < 7:
        return f"{n} days ago"
    if n < 60:
        return f"{n // 7} week{'s' if n >= 14 else ''} ago"
    return f"{n // 30} months ago"


_seen_countries: dict = {}


def job_countries(db) -> list[tuple[str, int]]:
    """Countries with open jobs and how many, most first. Counted again every five minutes."""
    at, rows = _seen_countries.get(str(db.path), (0.0, []))
    if time.monotonic() - at > 300 or not at:
        rows = [(r["country"], r["n"]) for r in db.q(f"SELECT country, COUNT(*) n FROM jobs WHERE {shown()} AND country IS NOT NULL"
                                                     " GROUP BY 1 ORDER BY 2 DESC")]
        _seen_countries[str(db.path)] = (time.monotonic(), rows)
    return rows


NO_LIMIT = 1_000_000        # the lists are paged, so every open job must be counted and sorted

SORT_KEYS = {
    "score": lambda r: r.get("score") or 0,
    "posted": lambda r: "{:d}{}".format(*latest_when(r)),        # undated jobs come last
    "deadline": lambda r: r["deadline"] if (r.get("deadline") or "") >= today().isoformat() else "9999",     # past ones aren't "closing soon"
    "pay": pay_rank,
    "company": lambda r: (r.get("company") or "").lower(),
    "title": lambda r: (r.get("title") or "").lower(),
}


def _sort(rows: list[dict], key: str, direction: str) -> list[dict]:
    f = SORT_KEYS.get(key)
    if not f:
        return rows
    return sorted(rows, key=f, reverse=(direction != "asc"))

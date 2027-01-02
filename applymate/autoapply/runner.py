"""Fill in one application in a real Chrome window and submit it.

Greenhouse, Ashby, Lever and Workable take applications without an account. Sites that need an account
(Workday, SuccessFactors, ...) wait while the person signs in themselves, then are filled page by page; when that
gets stuck the window stays open so the person can finish. ApplyMate never asks for, reads or stores a password.
"""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit

from ..docs import llm
from ..docs.honesty import numbers_in
from ..logging_setup import get_logger
from ..util import norm
from . import answers as A, history
from .view import HANDS, Screen

log = get_logger("autoapply")
_js = lambda name: re.sub(r"^\s*//.*\n", "", (Path(__file__).parent / name).read_text(encoding="utf-8"), flags=re.M).strip()
SIDE = _js("side.js")                    # job alert, newsletter and search boxes are never part of an application
SCAN = f"() => {{ const SIDE = {SIDE}; return ({_js('scan.js')})(); }}"
FIND_APPLY = _js("find_apply.js")
EXTRA_SCHOOL = _js("extra_school.js")
PICK_DATE = _js("pick_date.js")
NEAR = _js("near.js")
SCHOOL = re.compile(r"(name of )?(school|university|college|institution)( (or|and) (school|university|college|institution))?( name)?")
PLACE = re.compile(r"(job |work |company |school )?(location|city|country|province|state|address|postal code|phone( number)?)( .*)?")
OPEN_FORMS = ("greenhouse", "ashby", "lever", "workable")
DONE = re.compile(r"thank(s| you) (so much )?for (applying|your (application|interest|submission))|application (has been |was |is )?"
                  r"(successfully )?(submitted|received|sent)|we(['’]ve| have) received your application|successfully (applied|submitted)", re.I)
SUBMIT = re.compile(r"^\s*(submit( (my |your )?application)?|send application|submit and apply)\s*$", re.I)
NAME = re.compile(r"\b(first|given|last|family|full|legal|your) name\b|^name$|pr[ée]nom|^nom\b")
APPLY = re.compile(r"^\s*apply\s*$", re.I)
NEXT = re.compile(r"^\s*(next|continue|save and continue|save & continue|next step)\s*$", re.I)
CHALLENGE = ("iframe[src*='recaptcha'][src*='bframe'], iframe[src*='hcaptcha'][src*='challenge'], iframe[title*='challenge'],"
             " iframe[src*='challenges.cloudflare.com']")
SCHEMA = {"type": "object", "properties": {"answers": {"type": "array", "items": {
    "type": "object", "properties": {"id": {"type": "string"}, "known": {"type": "boolean"},
                                     "values": {"type": "array", "items": {"type": "string"}},
                                     "basis": {"type": "array", "items": {"type": "string"}}},
    "required": ["id", "known", "values", "basis"], "additionalProperties": False}}},
    "required": ["answers"], "additionalProperties": False}


class Stop(Exception):
    """The application can't go on by itself. `state` is stored and shown to the person."""
    def __init__(self, state: str, note: str):
        super().__init__(note)
        self.state, self.note = state, note


@dataclass
class Task:
    settings: object
    profile: object
    job: dict                      # id, title, company, source, board, apply_url
    jd: str
    master: dict
    resume: Path
    cover: Path | None
    company_slug: str = ""
    external_id: str = ""
    filled: list[dict] = field(default_factory=list)
    approve: object = None         # approve(): "yes", "no" or None while the person looks at the preview
    told: set = field(default_factory=set)
    last: tuple = ("", "")         # the latest state and message, to show again after a pause
    texts: list = field(default_factory=list)   # descriptions of past jobs, from the resume built for this job
    room: object = None            # the chat beside the window (room.Room)
    panel_url: str = ""
    view: object = None            # shows the page inside ApplyMate (view.View); None: a Chrome window beside the chat
    screen: object = None          # the running side of it (view.Screen)
    parts: list = field(default_factory=list)   # what was filled in, for the chat: (group, question, answer)
    done: set = field(default_factory=set)      # questions on this page ApplyMate has answered
    mine: set = field(default_factory=set)      # questions on this page the person changed: hands off
    submitted: bool = False        # the submit button was pressed: never press it again
    attached: bool = False         # the resume was added to the form
    has_name: bool = False
    has_email: bool = False        # typed in, or known from the account the person signed in to


def form_url(source: str, board: str, external_id: str, apply_url: str) -> str:
    base = apply_url.split("?")[0].rstrip("/")
    if source == "greenhouse" and board and external_id.isdigit():
        return f"https://job-boards.greenhouse.io/embed/job_app?for={board.split(':')[-1]}&token={external_id}"
    if source == "lever":
        return base if base.endswith("/apply") else base + "/apply"
    if source == "ashby":
        return base if base.endswith("/application") else base + "/application"
    if source == "workable":
        return base if base.endswith("/apply") else base + "/apply"
    if source == "workday" and "myworkdayjobs.com" in base:
        return base + "/apply/applyManually"
    return apply_url


# ------------------------------------------------------------------ deciding the answers
def decide(task: Task, qs: list[dict], data: dict) -> tuple[dict[str, list[str]], list[dict]]:
    """({question id: values}, [required questions with no answer])."""
    data = A.for_country(data, task.job.get("country"))
    a, out, ask = data["answers"], {}, []
    fix, settled, notes = history.check(task.master.get("experience") or [], qs, A._plain, task.texts)
    out.update(fix)
    for n in notes:
        if task.room and n not in task.told:
            task.told.add(n)
            task.room.tell(n)
    qs = [q for q in qs if q["id"] not in fix and q["id"] not in settled]
    many = sum(bool(SCHOOL.fullmatch(A._plain(q["label"]))) for q in qs) > 1
    for q in qs:
        if q["kind"] == "file":
            continue
        label = A._plain(q["label"])
        if q["kind"] == "check" and q.get("history") and CURRENT.search(label):
            now = works_there(task.master, q["context"])
            if now is not None and now != bool(q["value"]):
                out[q["id"]] = ["Yes" if now else "No"]
            continue
        if q.get("history"):
            told = next((str(e["a"]) for e in data.get("extra") or [] if e.get("q") == asked_as(q)), None)     # answered for this job or school
            v = told if not told or not q["options"] else A.pick(q["options"], told)
            if not v and label.startswith("degree") and q["options"] and not many:
                v = A.degree_level(q["options"], str(a.get("degree") or ""))
            if v and not q["value"]:
                out[q["id"]] = [v]
                continue
        if q.get("history") and (many or PLACE.fullmatch(label)):       # about a past job or school, not the person today
            if not q["value"] and q["required"]:
                ask.append(q)
            continue
        if q["value"]:                  # some sites guess the person's address or country: the saved answer wins
            v = A.direct(q, data) if q["kind"] in ("text", "select", "menu") else None
            if v and norm(v) != norm(q["value"]) and label != "address":
                out[q["id"]] = [v]
            if label != "address":
                continue
        if label in ("address", "address optional") and not any("city" in A._plain(x["label"]) for x in qs) and a.get("address"):
            v = f"{a['address']}, {a.get('city')}, {a.get('province')} {a.get('postal')}"
            if norm(v) != norm(q["value"]):
                out[q["id"]] = [v]
            continue
        if q["kind"] == "check":
            notice = re.search(r"privacy|terms|policy|acknowledg|certify|accurate|consent|agree", label) and not re.search(
                r"criminal|convict|background|drug|arbitrat|clearance|sponsor|permit|relocat|salary", label)
            told = A.direct({**q, "options": ["Yes", "No"]}, data)
            if told:
                v = told if told == "Yes" else None
            elif re.search(r"future|other (jobs|roles|opportunit)|talent (pool|community)|marketing|newsletter", label):
                v = "Yes" if a.get("future_jobs") == "Yes" and q["required"] else None
            elif re.search(r"\b(sms|text messag\w*|whatsapp)\b", label):
                v = "Yes" if a.get("texts") == "Yes" else None
            else:
                v = "Yes" if notice and a.get("privacy") == "Yes" and q["required"] else None
            if v:
                out[q["id"]] = [v]
            elif told == "No":                      # the person chose to leave it empty: don't ask again
                task.mine.add(key(q))
            elif q["required"]:
                ask.append({**q, "options": ["Yes", "No"]})
            continue
        if re.search(r"^have you (ever |previously )?(been employed (by|at|with)|worked (for|at)).*", label) and \
                norm(task.job["company"]) in norm(label) and len(q["options"]) <= 3 and a.get("worked_for"):
            v = "Yes" if A.same_company(a["worked_for"], task.job["company"]) else "No"
            v = A.pick(q["options"], v) if q["options"] else v
        else:
            v = A.direct(q, data)
        if v and q["kind"] == "date":
            v = _iso(v)
        if v:
            out[q["id"]] = [v]
        elif q["required"]:
            ask.append(q)
    if ask:
        found = by_claude(task, ask, data)
        out.update(found)
        ask = [q for q in ask if q["id"] not in found]
    return out, ask


def _iso(v: str) -> str | None:
    m = re.fullmatch(r"\d{4}-\d\d-\d\d", v.strip())
    return max(v.strip(), date.today().isoformat()) if m else None


CURRENT = re.compile(r"\b(current(ly)?|still|present(ly)?)\b.*\b(work|working|employed|role|job|position|here)\b|\bcurrent (job|position|role|employer)\b")


def works_there(master: dict, context: str) -> bool | None:
    """Is the job in this block a current one? None when it isn't on the resume."""
    for e in master.get("experience") or []:
        if norm(str(e.get("company") or "")) and norm(str(e["company"])) in norm(context):
            return bool(re.search(r"present|current|now", str(e.get("end") or e.get("date") or ""), re.I))
    return None


def one_school(data: dict) -> bool:
    return data["answers"].get("form_schools") == A.ONE_SCHOOL and bool(data["answers"].get("school"))


def for_forms(master: dict, data: dict) -> dict:
    """The resume record as forms should show it."""
    if not one_school(data):
        return master
    mine = [e for e in master.get("education") or [] if A.same_company(data["answers"]["school"], str(e.get("school") or ""))]
    return {**master, "education": mine} if mine else master


def shortlist(q: dict, text: str) -> list[str]:
    """Some menus list thousands of schools: send only the choices that share a word with the record."""
    if len(q["options"]) <= 300:
        return q["options"]
    words = {w for w in norm(text).split() if len(w) > 3} | {"other"}
    return sorted(q["options"], key=lambda o: -len(words & set(norm(o.replace("_", " ")).split())))[:150]


def by_claude(task: Task, qs: list[dict], data: dict) -> dict[str, list[str]]:
    todo = [q for q in qs if q["kind"] != "check" and q["label"] and not A.PERSONAL.search(q["label"])]
    if not todo or not llm.backend(task.settings):
        return {}
    s = task.settings
    system = (s.prompts_dir / "apply_answers.md").read_text(encoding="utf-8")
    saved, master = A.for_claude(data), for_forms(task.master, data)
    form = [{"id": q["id"], "question": A.tidy(q["label"]), "type": q["kind"], "options": shortlist(q, json.dumps([saved, master], default=str)),
             "belongs_to": q.get("context", ""), "section": q.get("section", ""), "format": q.get("hint", "")} for q in todo]
    user = (f"<job>{task.job['title']} at {task.job['company']}</job>\n<posting>\n{task.jd[:14000]}\n</posting>\n"
            f"<saved_answers>\n{json.dumps(saved, ensure_ascii=False, indent=1)}\n</saved_answers>\n"
            f"<resume>\n{llm.master_with_ids(master)}\n</resume>\n<today>{date.today()}</today>\n"
            f"<form>\n{json.dumps(form, ensure_ascii=False, indent=1)}\n</form>")
    model, effort = s.get("tailoring", "model", default="claude-opus-5-5"), "medium"
    good: dict[str, list[str]] = {}
    for _turn in range(2):
        try:
            raw = llm.call_claude(system, user, model, effort, settings=s, schema=SCHEMA)
        except llm.LLMUnavailable as e:
            log.warning("answers: claude unavailable", extra={"data": {"err": str(e)[:200]}})
            return good
        problems = []
        for r in raw.get("answers") or []:
            q = next((x for x in todo if x["id"] == r.get("id")), None)
            if not q or not r.get("known") or q["id"] in good:
                continue
            values, why = check(q, r, saved, task)
            if why:
                problems.append(f"{q['id']}: {why}")
            else:
                good[q["id"]] = values
        if not problems:
            break
        user += "\n<rejected>Answer only these again, or set known=false:\n" + "\n".join(problems) + "\n</rejected>"
    return good


def check(q: dict, r: dict, saved: dict, task: Task) -> tuple[list[str], str | None]:
    """Refuse anything that isn't backed by a saved answer or the resume."""
    values = [str(v).strip() for v in r.get("values") or [] if str(v).strip()]
    basis = set(r.get("basis") or [])
    if not values:
        return [], "empty"
    if not basis & {*saved, "resume", "posting"}:
        return [], "no source given"
    if A.STRICT.search(q["label"]) and not basis & set(saved):
        return [], "this needs one of the saved answers, not the resume"
    if q["options"]:
        if any(v not in q["options"] for v in values):
            return [], "use the options exactly as written"
        return (values if q["kind"] == "checks" else values[:1]), None
    text = values[0]
    if q["kind"] in ("long", "text"):
        known = numbers_in(json.dumps(task.master, default=str) + json.dumps(saved) + task.jd + task.job["title"])
        when = re.fullmatch(r"(?:\d{1,2}[/-]){1,2}(\d{4})|(\d{4})(?:[/-]\d{1,2}){1,2}", text) if q.get("history") else None
        extra = numbers_in(when[1] or when[2] if when else text) - known        # 09/2024 is the resume's "Sep 2024"
        if extra:
            return [], f"numbers that aren't in the record: {', '.join(sorted(extra))}"
        if len(text) > 2500:
            return [], "too long"
    if q["kind"] == "number" and not re.fullmatch(r"\d+(\.\d+)?", text):
        return [], "digits only"
    return [text], None


# ------------------------------------------------------------------ the browser
def frame_of(page):
    """The frame that holds the form (some sites embed it)."""
    best, most = page.main_frame, -1
    for f in page.frames:
        if re.search(r"captcha|googleapis|cloudflare", f.url):
            continue
        try:
            n = f.evaluate("() => document.querySelectorAll('input:not([type=hidden]),select,textarea').length")
        except Exception:
            continue
        if n > most:
            best, most = f, n
    return best


def scan(fr) -> list[dict]:
    try:                                            # scroll through the whole page first: some parts load when seen
        fr.evaluate("""async () => { const h = Math.min(document.body.scrollHeight, 20000);
            for (let y = 0; y < h; y += 700) { scrollTo(0, y); await new Promise(r => setTimeout(r, 40)); } scrollTo(0, 0); }""")
    except Exception:
        pass
    qs = [q for q in fr.evaluate(SCAN)]
    for q in qs:
        if q["kind"] in ("combo", "menu") and not q["value"]:
            q["options"] = combo_options(fr, q)
    return qs


OPTIONS = "[role=option]:visible"


def left_open(fr, q: dict) -> list[str]:
    """Close the list of an earlier question. Returns its choices if the site keeps showing them. Notes that `q` is opened next."""
    opts = fr.locator(OPTIONS)
    if opts.count():
        fr.page.keyboard.press("Escape")
        for _ in range(6):
            fr.page.wait_for_timeout(250)
            if not opts.count():
                break
    mine = fr.evaluate("k => { const was = window.__amList; window.__amList = k; return was === k; }", key(q))
    return [] if mine else opts.all_inner_texts()


def its_options(fr, box, old: list[str]):
    """The choices of this question's own list, or None while only an earlier question's list is showing."""
    ids = box.evaluate("e => ((e.getAttribute('aria-controls') || '') + ' ' + (e.getAttribute('aria-owns') || '')).split(/\\s+/).filter(Boolean)",
                       timeout=2000)
    for i in ids:
        mine = fr.locator(f"[id={json.dumps(i)}]").locator(OPTIONS)
        if mine.count():
            return mine
    every = fr.locator(OPTIONS)
    return None if old and every.all_inner_texts() == old else every


def combo_options(fr, q: dict) -> list[str]:
    box = fr.locator(f'[data-am="{q["id"]}"]')
    try:
        old = left_open(fr, q)
        box.click(timeout=3000)
        got: list[str] = []
        for _ in range(8):                          # slow sites draw the list late: wait until it is there and stays the same
            fr.page.wait_for_timeout(250)
            opts, was = its_options(fr, box, old), got
            got = [t.strip() for t in opts.all_inner_texts() if t.strip()] if opts else []
            if got and got == was:
                break
        fr.page.keyboard.press("Escape")
        return got if len(got) <= 80 else []
    except Exception:
        return []


def button(fr, rx: re.Pattern):
    for b in fr.locator("button:visible, input[type=submit]:visible, input[type=button]:visible, [role=button]:visible").all():
        try:
            if rx.match((b.inner_text(timeout=500) or b.get_attribute("value") or "").strip()) and b.is_enabled() and \
                    not b.evaluate(SIDE):
                return b
        except Exception:
            continue
    return None


def send_button(fr):
    """The button that sends the application. Some sites call it just "Apply": that counts only on the form itself, on its last page."""
    return button(fr, SUBMIT) or (button(fr, APPLY) if looks_like_form(fr.evaluate(SCAN)) and not button(fr, NEXT) else None)


def choose(fr, one, value: str) -> None:
    """Pick from a menu. Long ones are often filled in only when used."""
    texts: list[str] = []
    for turn in range(10):
        texts = [t.strip() for t in one.evaluate("e => [...e.options].map(o => o.text)")]
        hit = value if value in texts else A.pick(texts, value)
        if hit:
            one.select_option(index=texts.index(hit), timeout=4000)
            return
        if not turn:
            one.focus(timeout=2000)
        fr.page.wait_for_timeout(400)
    raise ValueError(f"not one of the {len(texts)} choices, such as {texts[1:4]}")


def tick(box, on: bool) -> None:
    if box.is_checked(timeout=2500) == on:
        return
    try:
        box.click(timeout=2500)
    except Exception:
        if box.count() and box.is_checked(timeout=1000) != on:          # the real input is hidden behind a styled label
            box.evaluate("e => (e.labels && e.labels[0] || e).click()", timeout=2000)


def fill(fr, q: dict, values: list[str]) -> None:
    at = lambda i: fr.locator(f'[data-am="{q["id"]}-{i}"]')
    one, kind = fr.locator(f'[data-am="{q["id"]}"]'), q["kind"]
    if kind in ("radio", "checks"):
        for v in values:
            box = at(q["options"].index(v))
            if not box.is_checked():
                try:
                    box.check(timeout=2500)
                except Exception:                      # the real input is hidden behind a styled label
                    box.evaluate("e => (e.labels && e.labels[0] || e).click()")
    elif kind == "buttons":
        at(q["options"].index(values[0])).click(timeout=4000)
    elif kind == "check":
        tick(one, values[0] != "No")
    elif kind == "select":
        choose(fr, one, values[0])
    elif kind == "menu":
        old = left_open(fr, q)
        one.click(timeout=4000)
        for _ in range(12):
            fr.page.wait_for_timeout(250)
            opts = its_options(fr, one, old)
            texts = [t.strip() for t in opts.all_inner_texts()] if opts else []
            hit = values[0] if values[0] in texts else A.pick(texts, values[0])
            if hit:
                opts.nth(texts.index(hit)).click(timeout=3000)
                return
        fr.page.keyboard.press("Escape")
        raise ValueError("no matching choice")
    elif kind == "combo":
        old = left_open(fr, q)
        one.click(timeout=4000)
        one.press_sequentially(values[0][:60] if q["options"] else values[0].split(",")[0], delay=25)
        for _ in range(16):
            fr.page.wait_for_timeout(250)
            opts = its_options(fr, one, old)
            texts = [t.strip() for t in opts.all_inner_texts()] if opts else []
            hit = values[0] if values[0] in texts else A.pick(texts, values[0]) or next(
                (t for t in texts if not q["options"] and same_place(t, values[0])), None)
            if hit:
                opts.nth(texts.index(hit)).click(timeout=3000)
                return
        fr.page.keyboard.press("Escape")
        raise ValueError("no matching choice")
    else:
        one.fill(values[0], timeout=4000)
        if kind == "date":
            one.press("Tab")


def same_place(option: str, want: str) -> bool:
    """"Windsor, ON, Canada" is "Windsor, Ontario, Canada"; "Windsor, England" isn't."""
    from ..classify import parse_location
    if "," not in want:
        return norm(option).startswith(norm(want))
    o, w = parse_location(option), parse_location(want)
    return bool(o.city and w.city and norm(o.city) == norm(w.city) and o.province == w.province and o.country == w.country)


def attach(fr, qs: list[dict], task: Task) -> None:
    files = [q for q in qs if q["kind"] == "file" and not q["value"]]
    for q in files:
        what = f"{q['label']} {q['name']}".lower()
        if "cover" in what:
            path = task.cover
        elif re.search(r"resume|résumé|\bcv\b|systemfield_resume", what):
            path = None if task.attached and not q["required"] else task.resume
        else:
            if q["required"]:
                raise Stop("needs_you", f"The form asks for another file: {A.tidy(q['label'])[:120] or 'unnamed'}.")
            continue
        if path:
            fr.locator(f'[data-am="{q["id"]}"]').set_input_files(str(path))
            task.attached = task.attached or path == task.resume
            task.parts.append(("Documents", "Cover letter" if path == task.cover else "Resume", "Made for this job"))
            fr.page.wait_for_timeout(1500 if task.job["source"] in OPEN_FORMS else 5000)      # some sites read the resume first


def challenged(page) -> bool:
    for f in page.locator(CHALLENGE).all():
        try:
            b = f.bounding_box()
            if b and b["width"] > 200 and b["height"] > 200 and f.is_visible() and b["y"] > -100:
                return True
        except Exception:
            continue
    return False


def said_done(page) -> bool:
    for f in page.frames:
        try:
            if DONE.search(f.evaluate("() => document.body ? document.body.innerText : ''") or ""):
                return True
        except Exception:
            continue
    return False


def wait_done(page, seconds: float, say, was_done: bool, task: Task | None = None) -> bool:
    """Wait for the employer's confirmation. A CAPTCHA is left to the person."""
    end, told = time.monotonic() + seconds, False
    while time.monotonic() < end:
        if page.is_closed():
            return False
        if said_done(page) and not was_done:
            return True
        if challenged(page) and not told:
            told = True
            end = time.monotonic() + 300
            say("captcha", "The site shows a CAPTCHA. Solve it in the Chrome window and ApplyMate carries on.")
        nap(page, task, 700)
    return False


def errors_on(fr) -> str:
    try:
        got = fr.evaluate("""() => [...document.querySelectorAll('[role=alert],[class*=error i],[data-automation-id*=error i]')]
            .filter(e => e.offsetParent && e.innerText.trim()).map(e => { const field = e.querySelector('select,input,textarea'), l = e.querySelector('label');      // a whole field marked red: its name is enough
                return (field ? (l ? l.innerText + ' needs an answer' : '') : e.innerText).trim().replace(/\\s+/g,' '); }).filter(Boolean).slice(0, 4)""")
        return "; ".join(dict.fromkeys(got))[:300]
    except Exception:
        return ""


def wants_login(page) -> bool:
    """A sign-in or create-account page: a password box, or nothing but sign-in buttons."""
    try:
        for f in page.frames:
            if f.locator("input[type=password]:visible").count():
                return True
        fr = frame_of(page)
        if button(fr, SUBMIT) or button(fr, NEXT) or any(q["kind"] != "check" for q in fr.evaluate(SCAN)):
            return False
        return bool(button(fr, re.compile(r"^\s*(sign in|log in|login|create account|sign in with .{3,20})\s*$", re.I)))
    except Exception:
        return True                                 # the page is changing: look again


def let_person_sign_in(page, task: Task, say, seconds: int, show: bool) -> bool:
    """Wait while the person signs in or creates an account in the window. True when there was a login."""
    if not wants_login(page):
        return False
    host = urlsplit(page.url).hostname or "the site"
    if not show:
        raise Stop("needs_login", f"{host} needs you to sign in, and the Chrome window is turned off in config.yaml.")
    say("login", f"Sign in or create your account on {host} in the Chrome window. ApplyMate carries on when you're in.")
    to_front(page, task)
    end, clear = time.monotonic() + seconds, 0
    while time.monotonic() < end:
        nap(page, task, 1000)
        hold(page, task, say)
        clear = 0 if wants_login(page) else clear + 1
        if clear >= 3:                              # not just between two pages
            return True
    raise Stop("needs_login", f"Nobody signed in on {host} in time. Press Auto apply to try again.")


def nap(page, task: Task | None, ms: int) -> None:
    """Wait a little. In ApplyMate's own screen the person can use the page meanwhile."""
    if task and task.screen:
        task.screen.nap(page, ms)
    else:
        page.wait_for_timeout(ms)


def to_front(page, task: Task) -> None:
    if not task.screen or task.view.shown:
        page.bring_to_front()


def order(task: Task, *kinds: str) -> str | None:
    return task.room.take(*kinds) if task.room else None


def values_on(page) -> dict[str, str]:
    try:
        return {key(q): q["value"] for q in frame_of(page).evaluate(SCAN)}
    except Exception:
        return {}


def pause(page, task: Task, say, note: str, seconds: int = 3600) -> None:
    """Hands off until the person says continue. Whatever they change meanwhile stays as they left it."""
    was = values_on(page)
    say("paused", note)
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        nap(page, task, 500)
        if order(task, "end"):
            raise Stop("cancelled", "You ended it. Nothing was sent.")
        if order(task, "continue"):
            now = values_on(page.context.pages[-1])
            task.mine |= {k for k, v in now.items() if k in was and v != was[k]}
            say("filling", "Carrying on.")
            return
    raise Stop("not_sent", "It was paused for an hour, so it was closed. Nothing was sent.")


def hold(page, task: Task, say) -> bool:
    """Called between steps: obeys Pause and End."""
    if task.screen:
        task.screen.tick()
    if order(task, "end"):
        raise Stop("cancelled", "You ended it. Nothing was sent.")
    if order(task, "pause"):
        before = task.last
        pause(page, task, say, "Paused. Change anything you like in Chrome, then press Continue. I won't touch what you change.")
        if before[0] in ("asking", "help", "login"):
            say(*before)                            # still waiting for this
        return True
    return False


ABOUT = re.compile(r"(?:company|employer|school|university)[^:;]*: ([^;]+)", re.I)


def asked_as(q: dict) -> str:
    """How a question is written in the chat and saved: a past job's or school's detail carries its name."""
    label = A.tidy(q["label"])
    about = ABOUT.search(q.get("context") or "") if q.get("history") else None
    return (f"{label} ({about[1].replace('_', ' ').strip()})" if about and label else label)[:600]


def key(q: dict) -> str:
    """The same question after the page redraws itself. In a list of jobs it is counted within its own job, because
    a new box in one job would shift the count of the ones after it."""
    return f"{q['kind']}|{q.get('section')}|{q['label']}|{q['name']}|{q.get('block')}|{q.get('nth')}"


def type_in(fr, q: dict, value: str, enter: bool) -> None:
    """Key by key, for date pickers and other boxes that ignore a pasted value."""
    box = fr.locator(f'[data-am="{q["id"]}"]')
    box.click(timeout=3000)
    fr.page.keyboard.press("ControlOrMeta+A")
    fr.page.keyboard.press("Backspace")
    box.press_sequentially(value, delay=35)
    fr.page.keyboard.press("Enter" if enter and q["kind"] != "long" else "Tab")


def kept(q: dict, want: str, got: str) -> bool:
    """Does the box hold what was entered? Sites may restyle it (spaces, dashes, a $ sign) but not change or cut it."""
    if not got:
        return False
    a, b = history.whole(want, q.get("hint", "")), history.whole(got, q.get("hint", ""))
    if a and b:
        return a[:2] == b[:2] and (a[2] == b[2] or a[2] is None or b[2] is None)
    if a and q["kind"] == "date":
        return False
    plain = lambda t: re.sub(r"^https?://(www\.)?|[\W_]", "", t.lower())
    if plain(want) == plain(got) or q.get("max") and len(got) >= q["max"] and plain(want).startswith(plain(got)):
        return True
    x, y = re.sub(r"\D", "", want), re.sub(r"\D", "", got)
    if not re.search(r"[a-z]", want + got, re.I) and len(x) >= 7:                   # a phone number, with or without the 1
        return x.removeprefix("1") == y.removeprefix("1")
    try:
        return float(re.sub(r"[^\d.]", "", want)) == float(re.sub(r"[^\d.]", "", got)) and not re.search(r"[a-z]", want, re.I)
    except ValueError:
        return False


STEP = {"type": "object", "properties": {"action": {"type": "string", "enum": ["click", "type", "give_up"]}, "target": {"type": "integer"},
                                         "text": {"type": "string"}}, "required": ["action", "target", "text"], "additionalProperties": False}


def by_sight(fr, q: dict, value: str, task: Task, steps: int = 8) -> bool:
    """Last resort for a calendar or menu nothing else can work: Claude looks at what is clickable around the box and says what to
    press. The value is already decided and is checked afterwards. Personal and contact details are never sent."""
    s = task.settings
    if A.PERSONAL.search(q["label"]) or q["kind"] not in ("date", "menu", "combo") and not history.whole(value) or not llm.backend(s):
        return False
    system, did = (s.prompts_dir / "work_control.md").read_text(encoding="utf-8"), []
    same = lambda: next((x for x in fr.evaluate(SCAN) if key(x) == key(q)), None)
    now = same()
    if not now:
        return False
    fr.locator(f'[data-am="{now["id"]}"]').click(timeout=3000)
    for _ in range(steps):
        fr.page.wait_for_timeout(300)
        now = same()
        if not now:
            return False
        if did and kept(now, value, now["value"]):
            return True
        box = fr.locator(f'[data-am="{now["id"]}"]')
        near = box.evaluate(NEAR)
        try:
            r = llm.call_claude(system, json.dumps({"question": A.tidy(q["label"])[:200], "value": value, "format": q.get("hint", ""),
                                "box_now": now["value"][:80], "done_so_far": did, "clickable": near}, ensure_ascii=False),
                                s.get("tailoring", "model", default="claude-opus-5-5"), "low", settings=s, schema=STEP)
        except llm.LLMUnavailable:
            return False
        if r.get("action") == "click" and any(x["n"] == r.get("target") for x in near):
            fr.locator(f'[data-am-near="{r["target"]}"]').first.click(timeout=3000)
            did.append("clicked " + near[r["target"]]["says"])
        elif r.get("action") == "type" and kept({**now, "kind": "text"}, value, str(r.get("text") or "")):
            type_in(fr, now, str(r["text"]), enter=True)
            did.append(f"typed {r['text']}")
        else:
            return False
    now = same()
    return bool(now and kept(now, value, now["value"]))


def click_date(fr, q: dict, when: tuple[int, int, int | None]) -> None:
    box = fr.locator(f'[data-am="{q["id"]}"]')
    fr.page.keyboard.press("Escape")
    box.evaluate("e => e.blur()")
    box.click(timeout=3000)
    fr.page.wait_for_timeout(500)
    how = box.evaluate(PICK_DATE, list(when))
    if how != "ok":                                 # what the box is made of, for fixing it later; no answers in it
        made = box.evaluate("e => { const p = e.parentElement.parentElement.cloneNode(true); p.querySelectorAll('input').forEach(x => x.removeAttribute('value')); return p.outerHTML.slice(0, 1500); }")
        log.warning("auto apply: calendar", extra={"data": {"how": how, "made": made}})
        type_in(fr, q, history.typed(when, q.get("hint", "")) or (f"{when[1]:02}/{when[2]:02}/{when[0]}" if when[2] else f"{when[1]:02}/{when[0]}"), enter=True)


# Enter in a box, or a badly made calendar button, can send the whole form. Only the person's Submit may do that.
HOLD = """on => { window.__amStop = window.__amStop || (e => { e.preventDefault(); e.stopImmediatePropagation(); });
  window[on ? 'addEventListener' : 'removeEventListener']('submit', window.__amStop, true); }"""


def fill_again(fr, q: dict, values: list[str], task: Task | None = None) -> None:
    """Fill one question with sending switched off."""
    fr.evaluate(HOLD, True)
    try:
        _fill_again(fr, q, values, task)
    finally:
        try:
            fr.evaluate(HOLD, False)
        except Exception:                           # the page is gone, and the hold with it
            pass


def _fill_again(fr, q: dict, values: list[str], task: Task | None) -> None:
    """Fill one question and look that the box kept it: put it in, else type it, else click it in the calendar, else let Claude
    work the control. Sites redraw the form after an answer, so find the question again if it moved."""
    err: Exception | None = None
    for turn in range(3):
        now = next((x for x in fr.evaluate(SCAN) if key(x) == key(q)), None)
        if now:
            try:
                if not fr.locator(f'[data-am="{now["id"]}"], [data-am="{now["id"]}-0"]').count():
                    continue
                now = {**now, "options": now["options"] or q["options"]}
                when = history.whole(values[0], now.get("hint", "")) if now["kind"] in ("text", "date") else None
                full = when and (when if when[2] else (*when[:2], history.day_for(when[:2], A._plain(now["label"]))))
                value = when and (history.typed(when, now.get("hint", "")) or history.typed(full, now.get("hint", ""))) or values[0]
                if when and (turn == 2 or not fr.locator(f'[data-am="{now["id"]}"]').is_editable(timeout=1000)):
                    click_date(fr, now, full)
                elif turn and now["kind"] in ("text", "long", "date", "number"):
                    type_in(fr, now, value, enter=turn == 2)
                else:
                    fill(fr, now, [value, *values[1:]])
                if now["kind"] not in ("text", "long", "date", "number", "select"):
                    return
                fr.page.wait_for_timeout(200)       # some boxes empty themselves: look before moving on
                after = next((x for x in fr.evaluate(SCAN) if key(x) == key(q)), None)
                if not after or after["value"] and (now["kind"] == "select" or kept(after, value, after["value"])):
                    return
                err = ValueError(f"the box didn't keep it ({now['kind']}, hint {now['hint']!r})")
            except Exception as e:
                err = e
        fr.page.wait_for_timeout(700)
    if task and q["kind"] in ("text", "date", "menu", "combo") and len(values) == 1:
        try:
            if by_sight(fr, q, values[0], task):
                return
        except Exception as e:
            log.warning("auto apply: by sight", extra={"data": {"q": q["label"][:120], "err": f"{type(e).__name__}: {e}"[:200]}})
    raise err or ValueError("the question is gone")


def wait_for(page, seconds: int, ready, task: Task | None = None, say=None, skip: bool = False) -> bool:
    """Wait until ready(). With a task it also obeys the chat; `skip` lets Continue end the wait."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        nap(page, task, 1000)
        if task:
            if hold(page, task, say) or skip and order(task, "continue"):
                if skip:
                    return True
                end = time.monotonic() + seconds
        try:
            if ready():
                return True
        except Exception:
            if page.is_closed():
                raise
    return False


def ask_person(page, task: Task, unknown: list[dict], say, seconds: int, show: bool) -> None:
    """Put the questions on the answers page and wait there, with the form left open."""
    data = A.load(task.profile)
    for q in unknown:
        A.ask_later(data, {**q, "label": asked_as(q)}, task.job["company"], task.job.get("country"))
    A.save(task.profile, data)
    labels = {asked_as(q) for q in unknown}
    note = f"{len(unknown)} question{'s' if len(unknown) > 1 else ''} your profile doesn't answer yet: " + \
        "; ".join(asked_as(q)[:90] or "an unlabelled question" for q in unknown[:3])
    if not show or "" in labels:
        raise Stop("needs_answers", note)
    if task.room:
        task.room.questions = [{"q": asked_as(q), "options": q["options"]} for q in unknown]
    say("asking", note + ". Answer in the chat; ApplyMate carries on from the same page.")
    want = {key(q) for q in unknown}

    def ready() -> bool:
        if not labels & {x["q"] for x in A.load(task.profile)["pending"]}:
            return True
        return all(any(key(x) == k and x["value"] for x in frame_of(page).evaluate(SCAN)) for k in want)     # answered in Chrome
    if not wait_for(page, seconds, ready, task, say):
        raise Stop("needs_answers", note)
    data = A.load(task.profile)
    if labels & {x["q"] for x in data["pending"]}:
        data["pending"] = [x for x in data["pending"] if x["q"] not in labels]
        A.save(task.profile, data)
        if task.room:
            task.room.questions = []
        task.mine |= want
        return
    if labels - {x["q"] for x in data["extra"]}:
        raise Stop("needs_answers", "A question the employer requires was removed without an answer.")


def keep_one_school(page, fr, task: Task, say, seconds: int, show: bool) -> None:
    """Forms copy every school from the resume. Leave only the one the person wants on forms."""
    data = A.load(task.profile)
    if not one_school(data):
        return
    school, rows = data["answers"]["school"], task.master.get("education") or []
    mine = [e for e in rows if A.same_company(school, str(e.get("school") or ""))]
    others = [e for e in rows if e not in mine]
    facts = lambda es: {w for e in es for w in [str(e.get("school") or ""), str(e.get("credential") or ""),
                        *re.findall(r"\b(?:19|20)\d\d\b", f"{e.get('start')} {e.get('end')}")] if w}
    schools = lambda: [q for q in fr.evaluate(SCAN) if SCHOOL.fullmatch(A._plain(q["label"])) and q["history"]]
    want, unwanted = {school} | facts(mine), facts(others)
    ok = lambda d: d.accept()
    page.on("dialog", ok)                                   # "Are you sure you want to delete this?"
    try:
        for _ in range(6):
            now = schools()
            if len(now) < 2:
                return
            found = fr.evaluate(EXTRA_SCHOOL, [[q["id"] for q in now], sorted(want - unwanted), sorted(unwanted - want)])
            if found != "found":
                break
            fr.locator("[data-am-drop]").first.click(timeout=4000)
            page.wait_for_timeout(1000)
            if len(schools()) >= len(now):
                sure = fr.locator("[role=dialog] button:visible, [class*=modal] button:visible").filter(
                    has_text=re.compile(r"^\s*(yes|ok|delete|remove|confirm)", re.I))
                if sure.count():
                    sure.first.click(timeout=3000)
                    page.wait_for_timeout(1000)
            if len(schools()) >= len(now):
                break
            log.info("auto apply: removed an extra school", extra={"data": {"job": task.job["id"]}})
    finally:
        page.remove_listener("dialog", ok)
    if any(q["required"] and not q["value"] for q in schools()) and len(schools()) > 1:
        note = f"Couldn't remove the extra school. Please delete every education entry except {school} in the Chrome window."
        if not show:
            raise Stop("needs_you", note)
        say("help", note + " ApplyMate fills in the rest.")
        if not wait_for(page, seconds, lambda: len(schools()) < 2, task, say, True):
            raise Stop("needs_you", note)
        say("filling", "Filling in the form")


def part_of(q: dict) -> str:
    """The heading a filled-in question goes under in the chat."""
    label, about = A._plain(q["label"]), A._plain(f"{q.get('section') or ''} {q.get('context') or ''}")
    if SCHOOL.fullmatch(label) or re.search(r"\b(degree|gpa|field of study|major|graduat\w*)\b", label) \
            or q.get("history") and re.search(r"education|school|university|college", about):
        return "Education"
    if q.get("history"):
        return "Experience"
    if NAME.search(label) or re.search(r"\be ?mail\b|\bphone\b|\b(street |home |mailing )?address\b|\bcity\b|postal|\bzip\b|linkedin|github|website|portfolio", label):
        return "Your details"
    return "Questions"


def mark(fr, task: Task, ids: list[str], colour: str = "#4338ca") -> None:
    """Outline the question being worked on, so it can be followed on ApplyMate's screen. No ids: take it away."""
    if not task.screen:
        return
    try:
        fr.evaluate("""([ids, colour]) => {
            for (const e of window.__amMarked || []) { e.style.removeProperty('outline'); e.style.removeProperty('outline-offset'); }
            window.__amMarked = ids.map(i => document.querySelector(`[data-am="${i}"]`)).filter(Boolean).map(e => {
                let box = e;                        // a drop-down's own text box can be a few pixels wide: mark what is seen
                for (let n = 0; n < 5 && e.type !== 'radio' && e.type !== 'checkbox' && box.parentElement && box.getBoundingClientRect().width < 60; n++) box = box.parentElement;
                return box; });
            for (const e of window.__amMarked) { e.style.setProperty('outline', '3px solid ' + colour, 'important'); e.style.setProperty('outline-offset', '2px', 'important'); }
            if (window.__amMarked[0]) window.__amMarked[0].scrollIntoView({ block: 'center' }); }""", [ids, colour])
    except Exception:
        pass                                        # only for show


def fill_page(page, task: Task, say, show: bool = True, patience: int = 900) -> None:
    """Attach files, then answer; more than once, because answers can open more questions."""
    fr = frame_of(page)
    attach(fr, fr.evaluate(SCAN), task)
    keep_one_school(page, fr, task, say, patience, show)
    tried: set[str] = set()
    asked = 0
    for _round in range(8):
        hold(page, task, say)
        qs = [q for q in scan(fr) if key(q) not in tried | task.mine and not (key(q) in task.done and q["value"])]
        got, unknown = decide(task, qs, A.load(task.profile))
        if not got and not unknown:
            return
        for q in qs:
            if q["id"] not in got:
                continue
            hold(page, task, say)
            tried.add(key(q))
            if key(q) in task.mine:
                continue
            task.done.add(key(q))
            mark(fr, task, [q["id"]])
            try:
                fill_again(fr, q, got[q["id"]], task)
            except Exception as e:
                log.warning("auto apply: could not fill", extra={"data": {"job": task.job["id"], "q": q["label"][:120], "kind": q["kind"],
                                                                          "err": f"{type(e).__name__}: {e}"[:200]}})
                if q["required"]:
                    help_with(page, fr, task, q, say, patience, show)
                continue
            task.filled.append({"q": A.tidy(q["label"])[:300], "a": got[q["id"]] if not A.PERSONAL.search(q["label"]) else ["(diversity answer)"]})
            task.parts.append((part_of(q), task.filled[-1]["q"], ", ".join(task.filled[-1]["a"])))
        mark(fr, task, [])
        unknown = [q for q in unknown if key(q) not in task.mine]
        if unknown:
            asked += 1
            if asked > 3:
                raise Stop("needs_you", f"Couldn't use the answer to: {A.tidy(unknown[0]['label'])[:120]}")
            mark(fr, task, [x["id"] for x in unknown], "#d97706")
            ask_person(page, task, unknown, say, patience, show)
            mark(fr, task, [])
            say("filling", "Filling in the form")
        page.wait_for_timeout(600)


def help_with(page, fr, task: Task, q: dict, say, seconds: int, show: bool) -> None:
    """One question ApplyMate can't work: the person answers it in the window, then ApplyMate goes on."""
    what = asked_as(q)[:200]
    log.warning("auto apply: needs a hand", extra={"data": {"job": task.job["id"], "q": q["label"][:120], "kind": q["kind"], "name": q["name"][:80],
                "hint": q.get("hint"), "choices": len(q["options"]), "first": q["options"][:4], "history": q.get("history")}})
    if not show:
        raise Stop("needs_you", f"Couldn't fill in: {what}")
    was = next((x["value"] for x in fr.evaluate(SCAN) if key(x) == key(q)), "")           # wrong or cut off: it has to change
    say("help", f"Please answer this one in the Chrome window: {what}. ApplyMate fills in the rest.")
    if not wait_for(page, seconds, lambda: any(key(x) == key(q) and x["value"] and x["value"] != was for x in fr.evaluate(SCAN)), task, say, True):
        raise Stop("needs_you", f"Couldn't fill in: {what}")
    task.mine.add(key(q))
    say("filling", "Filling in the form")


def page_mark(page) -> str:
    """Changes when the site moves to another step."""
    fr = frame_of(page)
    return fr.url + "|" + "|".join(sorted({q["label"] for q in fr.evaluate(SCAN)})) + "|" + str(bool(button(fr, SUBMIT)))


def moved(page, before: str) -> bool:
    return page_mark(page) != before and not errors_on(frame_of(page))


SIDE_WIDTH = 380


def place(ctx, page, left: int, top: int, width: int, height: int) -> None:
    s = ctx.new_cdp_session(page)
    w = s.send("Browser.getWindowForTarget")["windowId"]
    s.send("Browser.setWindowBounds", {"windowId": w, "bounds": {"windowState": "normal"}})
    s.send("Browser.setWindowBounds", {"windowId": w, "bounds": {"left": left, "top": top, "width": width, "height": height}})


def open_chat(pw, ctx, page, task: Task, folder: Path):
    """The employer's page on the left, the chat on the right, together filling the screen. The chat runs in its
    own browser so the employer's page has no way to reach it."""
    try:
        left, top, w, h = page.evaluate("() => [screen.availLeft || 0, screen.availTop || 0, screen.availWidth, screen.availHeight]")
        place(ctx, page, left, top, w - SIDE_WIDTH, h)
        side = pw.chromium.launch_persistent_context(str(folder), channel="chrome", headless=False, no_viewport=True,
                                                     args=[f"--app={task.panel_url}", f"--window-size={SIDE_WIDTH},{h}"])
        chat = side.pages[0] if side.pages else side.new_page()
        if not chat.url.startswith(task.panel_url):
            chat.goto(task.panel_url, timeout=10000)
        place(side, chat, left + w - SIDE_WIDTH, top, SIDE_WIDTH, h)
        return side
    except Exception as e:                          # the application can go on without it: the job page shows the same
        log.warning("auto apply: no chat window", extra={"data": {"err": str(e)[:300]}})
        return None


def apply(task: Task, url: str, say, *, show: bool = True, profile_dir: Path | None = None, wait: int = 45,
          login_wait: int = 900, shot: Path | None = None) -> tuple[str, str]:
    """Returns (state, note): submitted, unconfirmed, needs_answers, needs_login, needs_you or failed."""
    from playwright.sync_api import Error as PlaywrightError, sync_playwright
    tell = say

    def say(state: str, note: str) -> None:
        task.last = (state, note)
        if task.view:
            task.view.can = state in HANDS
        tell(state, note)
    profile_dir.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as pw:
        try:
            size = {"no_viewport": True} if show else {"viewport": {"width": 1180, "height": 900}}
            if task.view and show:
                size |= {"args": ["--window-size=1180,900"], "chromium_sandbox": True}
            ctx = pw.chromium.launch_persistent_context(str(profile_dir), channel="chrome", headless=not show, **size)
        except PlaywrightError as e:
            return "failed", f"Chrome could not start: {str(e).splitlines()[0][:160]}"
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        if task.view:
            try:
                task.screen = Screen(ctx, task.view)
            except PlaywrightError as e:            # go on in the Chrome window: the chat works the same
                log.warning("auto apply: no live view", extra={"data": {"err": str(e)[:300]}})
                task.view.shown = True
        side = open_chat(pw, ctx, page, task, profile_dir.parent / f"{profile_dir.name}-chat") if show and task.panel_url and not task.view else None

        def ended(state: str, note: str) -> tuple[str, str]:
            if task.view:
                task.view.can, task.view.menu = False, None
            if task.room:
                task.room.tell(note)
                task.room.closed = not task.view       # in ApplyMate's own screen the service closes it, once the result is saved
            if side and state != "cancelled":       # time to read it; the job page keeps it too
                try:
                    side.pages[0].wait_for_timeout(12000)
                except Exception:
                    pass
            return state, note
        again = False
        try:
            while True:
                try:
                    return ended(*_run(page, task, url, say, wait, login_wait, show, again))
                except Stop as s:
                    if s.state not in ("needs_you", "needs_answers") or not show or task.submitted or not task.room:
                        return ended(s.state, s.note)
                    if task.submitted is False and said_done(ctx.pages[-1]) and not looks_like_form(frame_of(ctx.pages[-1]).evaluate(SCAN)):
                        return ended("submitted", "You finished it and the employer's site confirmed it.")
                    pause(ctx.pages[-1], task, say, s.note + " Fix it in Chrome, then press Continue and I'll do the rest.")
                    page, again = ctx.pages[-1], True
                except PlaywrightError:
                    if page.is_closed() or not show or task.submitted or not task.room:
                        raise
                    log.warning("auto apply: step failed", exc_info=True)
                    pause(ctx.pages[-1], task, say, "Something on this page didn't respond. Check it in Chrome, then press Continue.")
                    page, again = ctx.pages[-1], True
                except Exception:                   # a mistake in ApplyMate must not cost the person a half-filled form
                    if not show or task.submitted or not task.room:
                        raise
                    log.error("auto apply: step failed", exc_info=True)
                    pause(ctx.pages[-1], task, say, "I ran into a problem on this page. Finish this page in Chrome, then press Continue.")
                    page, again = ctx.pages[-1], True
        except PlaywrightError as e:
            log.warning("auto apply browser error", extra={"data": {"job": task.job["id"], "err": str(e)[:300]}})
            if task.submitted:
                return ended("unconfirmed", "The page closed after submitting. Check your email before applying again.")
            return ended("failed", "The Chrome window was closed or stopped responding. Nothing was sent.")
        finally:
            try:
                if shot and not page.is_closed() and not wants_login(page):
                    page.screenshot(path=str(shot), full_page=True, timeout=8000)
            except Exception:
                pass
            for c in (ctx, side):
                try:
                    c and c.close()
                except Exception:
                    pass


def settle(page, seconds: int = 20) -> None:
    """These sites draw themselves slowly: wait until there is something to click."""
    for _ in range(seconds):
        try:
            if any(f.locator("button:visible, a:visible, input:visible").count() for f in page.frames):
                return
        except Exception:
            pass                                    # moving to another page
        page.wait_for_timeout(1000)
    raise Stop("needs_you", "The employer's page stayed empty.")


REVIEW_SECONDS = 300


def review(page, task: Task, say, was_done: bool) -> None:
    """Nothing is sent until the person says so. They can still change things in the window meanwhile."""
    say("review", "Everything is filled in. Check it in the Chrome window, then press Submit here within 5 minutes.")
    to_front(page, task)
    end = time.monotonic() + REVIEW_SECONDS
    while time.monotonic() < end:
        answer = task.approve() if task.approve else None
        if answer == "yes":
            return
        if answer == "no":
            raise Stop("cancelled", "You cancelled it. Nothing was sent.")
        if hold(page, task, say):
            say("review", "Check it again, then press Submit within 5 minutes.")
            end = time.monotonic() + REVIEW_SECONDS
        nap(page, task, 700)
        if said_done(page) and not was_done:
            return
    raise Stop("not_sent", "Not sent: you didn't press Submit within 5 minutes. Press Auto apply to do it again.")


def open_account_form(page, title: str):
    """Get from the job page to the sign-in page or the form: find this job's own Apply button and press it,
    again if it opens a menu with a second one."""
    settle(page)
    used: list[str] = []
    for _ in range(4):
        if wants_login(page) or looks_like_form(frame_of(page).evaluate(SCAN)):
            break
        go = None
        for _wait in range(6):                      # the button is often drawn last
            go = page.evaluate(FIND_APPLY, [title, used])
            if go:
                break
            page.wait_for_timeout(1000)
        if not go:
            break
        used.append(go["key"])
        log.info("auto apply: pressing", extra={"data": {"button": go["text"][:80]}})
        was = page.url
        press(page.locator("[data-am-go]").first)
        page = wait_opened(page, was, title, used)
        settle(page)
    return page


def press(button) -> None:
    """Click once. The site may take long to answer: that is waited for afterwards and is no reason to stop."""
    try:
        button.click(timeout=15000, no_wait_after=True)
    except Exception as e:
        if "click action done" not in str(e):
            raise


def wait_opened(page, was: str, title: str, used: list[str], seconds: int = 60):
    """After pressing Apply: wait for the form, a sign-in page, or a menu with a second Apply button. Slow sites get a minute."""
    login = 0
    for n in range(seconds):
        page.wait_for_timeout(1000)
        now = page.context.pages[-1]                # some open the form in a new tab
        try:
            if n < 2 or now.evaluate("() => document.readyState") == "loading":
                continue
            login = login + 1 if wants_login(now) else 0
            qs = frame_of(now).evaluate(SCAN)
            if login > 1 or looks_like_form(qs) or now.url != was and (qs or button(frame_of(now), NEXT)) \
                    or n > 2 and now.evaluate(FIND_APPLY, [title, used]):
                return now
        except Exception:
            if now.is_closed():
                raise                               # otherwise it is moving to another page: look again
    return page.context.pages[-1]


def looks_like_form(qs: list[dict]) -> bool:
    """An application asks for a resume or a name. A page with only an email box doesn't count."""
    return any(q["kind"] == "file" or NAME.search(A._plain(q["label"])) for q in qs)


def note_seen(task: Task, qs: list[dict]) -> None:
    for q in qs:
        label = A._plain(q["label"])
        if q["value"] and NAME.search(label):
            task.has_name = True
        if q["value"] and re.search(r"e-?mail", label):
            task.has_email = True


def _run(page, task: Task, url: str, say, wait: int, login_wait: int, show: bool, again: bool = False) -> tuple[str, str]:
    """`again`: carry on from the page that is open now."""
    hold(page, task, say)
    if not again:
        page.goto(url, timeout=45000, wait_until="domcontentloaded")
        if task.screen:
            task.screen.tick()                      # its address shows at once
        page.wait_for_timeout(3500)
    open_form = task.job["source"] in OPEN_FORMS
    if not open_form and not again:
        page = open_account_form(page, task.job["title"])
    for step in range(1 if open_form else 20):
        if not open_form and let_person_sign_in(page, task, say, login_wait, show):
            task.has_email = True
            fr = frame_of(page)
            on_form = button(fr, NEXT) or button(fr, SUBMIT) or any(q["kind"] == "file" or q["required"] for q in fr.evaluate(SCAN))
            if not on_form:                         # some sites go to a home page after signing in
                page.goto(url, timeout=45000, wait_until="domcontentloaded")
                page.wait_for_timeout(3000)
                page = open_account_form(page, task.job["title"])
        if step:
            task.done.clear()
            task.mine.clear()
        say("filling", "Filling in the form" + (f", page {step + 1}" if step else ""))
        fr = frame_of(page)
        if open_form and not any(q["kind"] == "file" for q in fr.evaluate(SCAN)):
            raise Stop("failed", "The application form didn't open. The job may be closed.")
        if step == 0 and not looks_like_form(fr.evaluate(SCAN)) and not button(fr, NEXT):
            raise Stop("needs_you", "Couldn't find the application form on this page. Nothing was filled in.")
        fill_page(page, task, say, show, login_wait)
        note_seen(task, fr.evaluate(SCAN))
        empty = lambda: [q for q in fr.evaluate(SCAN) if q["required"] and not q["value"] and q["kind"] not in ("buttons", "combo")
                         and not (q["kind"] == "file" and (task.attached or "cover" in q["label"].lower()) or key(q) in task.mine
                                  or q["kind"] == "check" and q["history"])]          # "I currently work here": empty is an answer
        if empty():
            fill_page(page, task, say, show, login_wait)            # a second try: boxes can appear or empty themselves late
        for q in empty():
            help_with(page, fr, task, q, say, login_wait, show)
        note_seen(task, fr.evaluate(SCAN))
        send = send_button(fr)
        if send:                                    # the last check before anything is sent
            lacks = [w for w, ok in (("your resume", task.attached), ("your name", task.has_name), ("your email", task.has_email)) if not ok]
            if lacks:
                raise Stop("needs_you", f"Not sent: {' and '.join(lacks)} isn't on the form yet.")
        if send:
            before = said_done(page)
            review(page, task, say, before)
            if said_done(page) and not before:
                return "submitted", "You sent it yourself and the employer's site confirmed it."
            send = send_button(frame_of(page))
            if not send:
                raise Stop("needs_you", "The Submit button is gone.")
            say("submitting", "Sending the application")
            task.submitted = True
            press(send)
            if wait_done(page, wait, say, before, task):
                return "submitted", "The employer's site confirmed it."
            err = errors_on(frame_of(page))
            if err and send_button(frame_of(page)):
                task.submitted = False              # refused, and the form is still there: it may be sent again after a new review
                raise Stop("needs_you", f"The site didn't accept the form: {err}")
            return "unconfirmed", "It was sent, but the site showed no confirmation. Check your email before applying again."
        nxt = button(fr, NEXT)
        if not nxt:
            break
        hold(page, task, say)
        before = page_mark(page)
        press(nxt)
        page.wait_for_timeout(1500)
        wait_for(page, 45, lambda: moved(page, before) or errors_on(frame_of(page)))
        if not moved(page, before):
            fill_page(page, task, say, show, login_wait)         # the site may now show what it still wants
            again = button(frame_of(page), NEXT)
            if again and page_mark(page).split("|")[0] == before.split("|")[0]:
                press(again)
            if not wait_for(page, 12, lambda: moved(page, before)):
                why = errors_on(frame_of(page))
                if not show:
                    raise Stop("needs_you", f"The site didn't move to the next page. {why}".strip())
                say("help", f"The site wants something changed on this page{': ' + why if why else ''}. Fix it in the Chrome window"
                            " and press Next; ApplyMate fills in the rest.")
                if not wait_for(page, login_wait, lambda: page_mark(page) != before, task, say, True):
                    raise Stop("needs_you", f"The site didn't move to the next page. {why}".strip())
    raise Stop("needs_you", "Couldn't find the next step on this site.")

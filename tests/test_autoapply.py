"""Auto apply: answers are matched, never guessed; forms are sent once, only when complete."""
import json
import shutil
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from applymate.autoapply import answers as A, history, runner, service
from applymate.autoapply.room import Room, command, on_screen
from applymate.autoapply.view import Screen, View
from applymate.docs import llm
from test_matching import job_row
from test_web import csrf_of, local  # noqa: F401

GOOD = {"first_name": "Jordan", "last_name": "Lee", "email": "jordan@example.com", "phone": "519-555-0100", "address": "1 Main St",
        "city": "Windsor", "province": "Ontario", "postal": "N9A 1A1", "country": "Canada", "linkedin": "https://linkedin.com/in/jordan",
        "authorized": "Yes", "status": "Permanent resident", "sponsorship": "No", "adult": "Yes", "start_date": "2099-05-03",
        "term_lengths": "4", "notice": "None", "pay_hour": "28", "pay_year": "60000", "full_time": "Yes", "shifts": "No", "relocate": "Yes", "onsite": "Yes",
        "travel": "None", "licence": "None", "enrolled": "Yes", "school": "UWindsor", "degree": "MAC", "graduation": "December 2027",
        "coop": "Yes", "returning": "Yes", "clearance": "None", "clearance_ok": "Yes", "background_ok": "Yes", "convicted": "No",
        "worked_for": "Beta Corp", "contact_employer": "Yes", "noncompete": "No", "english": "Fluent", "french": "None",
        "source": "Company website", "texts": "No", "future_jobs": "No", "privacy": "Yes"}


def data(**kw):
    return {**A.blank(), "answers": {**GOOD, **kw}, "auto_submit": True}


def q(label, options=(), kind="text"):
    return {"id": "q0", "label": label, "options": list(options), "kind": kind, "required": True, "value": "", "name": ""}


def test_only_the_same_question_gets_the_saved_answer():
    yn = ["Yes", "No"]
    d = data()
    assert A.direct(q("Full name ✱"), d) == "Jordan Lee"
    assert A.direct(q("Will you now or in the future require sponsorship?*", yn), d) == "No"
    assert A.direct(q("Are you able to work without sponsorship?", yn), d) is None
    assert A.direct(q("Are you legally authorized to work in the United States?", yn), d) is None
    assert A.direct(q("Gender", ["Male", "Female", "Decline to self-identify"]), d) == "Decline to self-identify"
    assert A.direct(q("Country*", ["United States +1", "Canada +1"]), d) == "Canada +1"
    assert A.direct(q("Location (City)*"), d) == "Windsor, Ontario, Canada"
    assert runner.same_place("Windsor, ON, Canada", "Windsor, Ontario, Canada")
    assert not runner.same_place("Windsor, England, United Kingdom", "Windsor, Ontario, Canada")
    assert A.pick(["Other", "Windsor, University of"], "University of Windsor") == "Windsor, University of"
    assert A.missing(data()) == [] and "Your permission to submit applications" in A.missing({**data(), "auto_submit": False})
    assert "gender" not in A.for_claude(data(gender="Man")) and "phone" not in A.for_claude(data())


def task(settings, profile, **job):
    r = settings.root / "Resume.pdf"
    r.write_bytes(b"%PDF-1.4 resume for this job")
    return runner.Task(settings, profile, {"id": 1, "title": "Data Analyst", "company": "Acme", "source": "greenhouse", "country": "Canada", **job},
                       "We use SQL.", {"skills": ["SQL"]}, r, None, approve=lambda: "yes")


def test_consent_boxes(settings, profile):
    t, box = task(settings, profile), lambda label: [q(label, kind="check")]
    assert runner.decide(t, box("I have read the privacy policy"), data())[0]
    got, ask = runner.decide(t, box("I agree to a criminal record check"), data())        # not covered by the privacy answer
    assert not got and ask[0]["options"] == ["Yes", "No"]
    d = {**data(), "extra": [{"q": "I agree to a criminal record check", "a": "Yes"}]}
    assert runner.decide(t, box("I agree to a criminal record check"), d) == ({"q0": ["Yes"]}, [])
    assert not runner.decide(t, box("I have read the privacy policy"), data(privacy="No"))[0]


def test_long_and_declined_boxes_are_asked_once(settings, profile):
    t, long = task(settings, profile), "Invitation to self-identify " + "word " * 200
    d = data()
    A.ask_later(d, q(long, ["Yes", "No"]), "Acme")
    d["extra"], d["pending"] = [{"q": d["pending"][0]["q"], "a": "No"}], []
    assert runner.decide(t, [q(long, kind="check")], d) == ({}, []) and t.mine
    d["extra"][0]["a"] = "Yes"
    assert runner.decide(t, [q(long, kind="check")], d) == ({"q0": ["Yes"]}, [])
    assert not [k for k in A.for_claude({**d, "extra": [{"q": "Sex", "a": "x"}]}) if k.startswith("extra")]


def test_claude_answers_need_a_source(settings, profile, monkeypatch):
    t, saved = task(settings, profile), A.for_claude(data())
    say = lambda qq, v, *b: runner.check(qq, {"values": [v], "basis": list(b)}, saved, t)[1]
    yn = ["Yes", "No"]
    assert say(q("Do you know SQL?", yn), "Yes", "resume") is None
    assert say(q("Do you know SQL?", yn), "Yes") and say(q("Do you know SQL?", yn), "Sure", "resume")
    assert say(q("Do you hold a valid work permit?", yn), "Yes", "resume")            # legal: saved answers only
    assert say(q("Do you hold a valid work permit?", yn), "No", "status") is None
    assert say(q("Why us?", kind="long"), "I have 9 years of SQL.", "resume")         # invented number
    monkeypatch.setattr(llm, "backend", lambda s: "api")
    monkeypatch.setattr(llm, "call_claude", lambda *a, **k: pytest.fail("diversity questions must not be sent"))
    assert runner.by_claude(t, [q("What is your sexual orientation?", yn)], data()) == {}


FORM = """<html><body><h1>Data Analyst</h1><form method=post enctype=multipart/form-data action=/send>
<label for=a>First Name*</label><input id=a name=first><label for=b>Last Name*</label><input id=b name=last>
<label for=c>Email*</label><input id=c name=email required>
<label for=ad>Address (Optional)</label><input id=ad name=addr value="Fergus, Canada">
<label for=r>Attach</label><input type=file id=resume name=resume>
<fieldset><legend>Are you at least 18 years of age? *</legend><label><input type=radio name=age value=y>YES</label><label><input type=radio name=age value=n>NO</label></fieldset>
<div><div>Are you legally authorized to work in Canada?*</div><div><button type=button onclick="s.value='yes';this.className='active'">Yes</button><button type=button onclick="s.value='no'">No</button><input type=checkbox style=display:none></div></div>
<input type=hidden id=s name=auth>
<div class=field><label id=l1 for=sp>Will you now or in the future require sponsorship?*</label>
<div class=control><input id=sp role=combobox aria-required=true autocomplete=off onclick="m.hidden=false" onkeydown="if(event.key=='Escape')m.hidden=true">
<div id=m hidden><div role=option onclick="pick('Yes')">Yes</div><div role=option onclick="pick('No')">No</div></div></div><input type=hidden id=spv name=sponsor></div>
<label><input type=checkbox name=priv required> I have read and agree to the privacy policy</label>
EXTRA
<button>Submit application</button></form><script>function pick(v){sp.value=v;spv.value=v;m.hidden=true}</script></body></html>"""


@pytest.fixture
def site():
    got = []

    class H(BaseHTTPRequestHandler):
        extra, reply = "", "<h1>Thank you for applying!</h1>"

        def _out(self, html):
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(html.encode())

        def do_GET(self):
            if "slow" in self.path:
                time.sleep(11)
            self._out(self.page if "/login" in self.path else FORM.replace("EXTRA", H.extra))

        page = "<form method=post><input type=email name=user><input type=password name=pw></form>"

        def do_POST(self):
            got.append(self.rfile.read(int(self.headers["Content-Length"])).decode("latin1"))
            self._out(H.reply)

        def log_message(self, *a):
            pass
    s = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    yield H, got, f"http://127.0.0.1:{s.server_port}"
    s.shutdown()


chrome = pytest.mark.skipif(not (Path("/Applications/Google Chrome.app").exists() or shutil.which("google-chrome")), reason="needs Chrome")


def go(t, url, tmp_path, d=None, **kw):
    A.save(t.profile, d or data())
    seen = []
    return runner.apply(t, url, lambda s, n: seen.append(s), show=False, profile_dir=tmp_path / "b", wait=3, **kw), seen


@chrome
def test_fills_in_and_sends_a_form(settings, profile, site, tmp_path):
    H, got, url = site
    (state, _), seen = go(task(settings, profile), url, tmp_path, shot=tmp_path / "s.png")
    assert state == "submitted" and len(got) == 1 and "submitting" in seen and (tmp_path / "s.png").exists()
    for part in ('name="first"\r\n\r\nJordan', 'name="last"\r\n\r\nLee', "jordan@example.com", "resume for this job", 'name="age"\r\n\r\ny',
                 'name="addr"\r\n\r\n1 Main St, Windsor, Ontario N9A 1A1', 'name="auth"\r\n\r\nyes', 'name="sponsor"\r\n\r\nNo', 'name="priv"\r\n\r\non'):
        assert part in got[0], part


@chrome
def test_a_form_sent_with_a_plain_apply_button(settings, profile, site, tmp_path, monkeypatch):
    H, got, url = site
    monkeypatch.setitem(globals(), "FORM", FORM.replace("<button>Submit application</button>", '<span role=button onclick="document.forms[0].requestSubmit()">Apply</span>'))
    t = task(settings, profile)
    t.approve = lambda: "no"
    assert go(t, url, tmp_path)[0][0] == "cancelled" and got == []               # never without the person's Submit
    (state, note), seen = go(task(settings, profile), url, tmp_path)
    assert state == "submitted" and "review" in seen and len(got) == 1, note


@chrome
def test_stops_before_sending_when_an_answer_is_missing(settings, profile, site, tmp_path):
    H, got, url = site
    H.extra = "<label for=z>Do you own a forklift?*</label><input id=z name=z>"
    (state, note), _ = go(task(settings, profile), url, tmp_path)
    assert state == "needs_answers" and "forklift" in note and got == []
    d = A.load(profile)
    assert [x["q"] for x in d["pending"]] == ["Do you own a forklift?"]
    d["extra"], d["pending"] = [{"q": "Do you own a forklift?", "a": "No"}], []       # answered once, then reused
    (state, _), _ = go(task(settings, profile), url, tmp_path, d)
    assert state == "submitted" and 'name="z"\r\n\r\nNo' in got[0]


@chrome
def test_no_confirmation_is_not_called_applied(settings, profile, site, tmp_path):
    H, got, url = site
    H.reply = "<p>Hmm</p>"
    (state, _), _ = go(task(settings, profile), url, tmp_path)
    assert state == "unconfirmed" and len(got) == 1


@chrome
def test_waits_for_the_person_to_sign_in_then_fills_in(settings, profile, site, tmp_path, monkeypatch):
    H, got, url = site
    H.page = ("<h1>Sign in</h1><input type=email name=user><input type=password name=pw>"
              "<script>setTimeout(()=>location.href='/form', 6000)</script>")          # stands in for the person
    monkeypatch.setattr(runner, "let_person_sign_in", lambda p, t, say, s, show, real=runner.let_person_sign_in: real(p, t, say, s, True))
    (state, _), seen = go(task(settings, profile, source="workday"), url + "/login", tmp_path, login_wait=20)
    assert state == "submitted" and seen.index("login") < seen.index("filling") and len(got) == 1


@chrome
def test_apply_now_opens_the_form_and_is_not_a_submission(settings, profile, site, tmp_path):
    H, got, url = site
    H.page = ("<h1>Data Analyst</h1><p>Great job</p><button class=t onclick=\"m.hidden=!m.hidden;this.title='x'\">Apply now</button>"
              "<div id=m hidden><a role=menuitem id=go href='/form'>Apply Now</a></div>")
    (state, _), _ = go(task(settings, profile, source="successfactors"), url + "/login", tmp_path)
    assert state == "submitted" and len(got) == 1 and "Jordan" in got[0]
    H.page = "<h1>Data Analyst</h1><form method=post><button>Submit</button></form>"
    (state, _), _ = go(task(settings, profile, source="successfactors"), url + "/login", tmp_path)
    assert state == "needs_you" and len(got) == 1


ALERT = ("<div><h3>Get notified for similar jobs</h3><p>Sign up to receive job alerts</p><form method=post action=/alert>"
         "<label for=n>Email address</label><input type=email id=n name=notifiedEmail required><button>Submit</button></form></div>")


@chrome
def test_job_alert_box_is_never_the_application(settings, profile, site, tmp_path):
    H, got, url = site
    other = "<a href='/wrong' aria-label='Apply Now Wealth Planning Advisor'>Apply Now</a>"
    H.page = f"<h1>Data Analyst</h1>{ALERT}{other}<div><a href='/form' aria-label='Apply Now Data Analyst'>Apply now</a></div>"
    (state, _), _ = go(task(settings, profile, source="sitemap_jsonld"), url + "/login", tmp_path)
    assert state == "submitted" and len(got) == 1 and "resume for this job" in got[0] and "notifiedEmail" not in got[0]
    H.page = f"<h1>Data Analyst</h1>{ALERT}{other}"                       # only another job's button: do nothing
    (state, note), _ = go(task(settings, profile, source="sitemap_jsonld"), url + "/login", tmp_path)
    assert state == "needs_you" and "Nothing was filled in" in note and len(got) == 1


PICKER = """<div class=block><label for=c>Company*</label><input id=c value=Gamma><label for=t>To*</label><input id=t required onclick="open_()"
 oninput="this.value=''"><div id=cal></div></div><script>let y=2026; const M=['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sept','Oct','Nov','Dec'];
function open_(){ cal.innerHTML=`<div class=pop><button aria-label="Previous Year" onclick="y--;open_()">x</button><span>${y}</span><button aria-label="Next Year" onclick="y++;open_()">x</button><div>`
 +M.map((m,i)=>`<div class=cell onclick="t.value='${String(i+1).padStart(2,'0')}/'+y;cal.innerHTML=''">${m}</div>`).join('')+'</div></div>' }</script>"""


@chrome
def test_calendar_that_only_takes_clicks():
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        b = pw.chromium.launch(channel="chrome")
        page = b.new_page()
        page.set_content(PICKER)
        q_ = next(x for x in page.evaluate(runner.SCAN) if x["label"] == "To*")
        runner.fill_again(page.main_frame, q_, ["09/2024"])
        assert page.input_value("#t") == "09/2024"
        b.close()


DAYS = """<label for=t>Earliest start date*</label><input id=t required readonly onclick="draw()"><div id=cal></div><script>
const N=['January','February','March','April','May','June','July','August','September','October','November','December']; let y=2026,m=10; const MENUS=__MENUS__;
function draw(){ const first=new Date(y,m,1).getDay(), last=new Date(y,m+1,0).getDate(), before=new Date(y,m,0).getDate(); let c='';
 for(let i=first;i>0;i--) c+=`<td class=other>${before-i+1}</td>`; for(let d=1;d<=last;d++) c+=`<td onclick="set(${d})">${d}</td>`; for(let d=1;d<8;d++) c+=`<td>${d}</td>`;
 const head=MENUS?`<select onchange="m=+this.value;draw()">${N.map((n,i)=>`<option value=${i} ${i==m?'selected':''}>${n}</option>`).join('')}</select>
  <select onchange="y=+this.value;draw()">${[2025,2026,2027,2028].map(v=>`<option ${v==y?'selected':''}>${v}</option>`).join('')}</select>`
  :`<button type=button aria-label="Previous year" onclick="y--;draw()">«</button><button type=button aria-label="Previous month" onclick="m--;if(m<0){m=11;y--}draw()">‹</button><b><span>${N[m]}</span> <span>${y}</span></b>
  <button type=button aria-label="Next year" onclick="y++;draw()">»</button><button type=button aria-label="Next month" onclick="m++;if(m>11){m=0;y++}draw()">›</button>`;
 cal.innerHTML=`<div class=pop>${head}<table><tr>${c}</tr></table></div>` }
function set(d){ t.value=`${String(m+1).padStart(2,'0')}/${String(d).padStart(2,'0')}/${y}`; cal.innerHTML='' }</script>"""


@chrome
def test_the_exact_day_is_picked_and_boxes_are_read_back(settings, profile, monkeypatch):
    from playwright.sync_api import sync_playwright
    t = task(settings, profile)
    with sync_playwright() as pw:
        b = pw.chromium.launch(channel="chrome")
        page = b.new_page()
        page.set_default_timeout(1500)

        def put(html, value, **kw):
            page.set_content(html)
            runner.fill_again(page.main_frame, page.evaluate(runner.SCAN)[0], [value], **kw)
            return page.input_value("#t")
        for menus in ("false", "true"):
            for day, want in (("2027-05-15", "05/15/2027"), ("2027-05-31", "05/31/2027"), ("2026-09-02", "09/02/2026")):
                assert put(DAYS.replace("__MENUS__", menus), day) == want, (menus, day)
        assert put(DAYS.replace("__MENUS__", "false").replace("Earliest start date", "End date"), "02/2024") == "02/29/2024"
        assert put('<label for=t>Start date</label><input id=t placeholder="DD/MM/YYYY">', "2027-05-03") == "03/05/2027"
        assert put('<label for=t>Start date</label><input id=t type=date>', "2027-05-03") == "2027-05-03"
        with pytest.raises(ValueError, match="didn't keep it"):                      # cut off is not filled in
            put('<label for=t>Company</label><input id=t oninput="this.value=this.value.slice(0,4)">', "Northwind")
        # a control nothing else can work: Claude may press what is listed, and the box is read back
        odd = """<form onsubmit="document.title='sent';return false"><label for=t>Start date</label><input id=t readonly placeholder="yyyy-mm-dd">
          <button>Go</button><button type=submit>Submit</button><div class=picker><button type=button onclick="t.value='2027-05-04'">A</button>
          <button type=button onclick="t.value='2027-05-03'">B</button></div></form>"""
        seen = []

        def claude(system, user, *a, **kw):
            near = json.loads(user)["clickable"]
            seen.append([x["says"] for x in near])
            return {"action": "click", "target": next(x["n"] for x in near if x["says"] == ("A" if len(seen) == 1 else "B")), "text": ""}
        monkeypatch.setattr(llm, "backend", lambda s: "api")
        monkeypatch.setattr(llm, "call_claude", claude)
        assert put(odd, "2027-05-03", task=t) == "2027-05-03" and len(seen) == 2
        assert not {"Go", "Submit"} & set(seen[0]) and page.title() != "sent"
        monkeypatch.setattr(llm, "backend", lambda s: None)                            # Enter in a box must not send the form
        page.set_content("""<form onsubmit="document.title='sent';return false"><label for=t>Start date</label><input id=t oninput="this.value=''"><button>Go</button></form>""")
        with pytest.raises(ValueError):
            runner.fill_again(page.main_frame, page.evaluate(runner.SCAN)[0], ["2027-05-03"])
        assert page.title() != "sent"
        page.click("button")
        assert page.title() == "sent"                                                  # and the person's own press still works
        b.close()


def test_a_month_ends_on_its_last_day():
    from datetime import date
    rows = [{"title": "Clerk", "company": "Gamma", "start": "Sep 2023", "end": "Feb 2024"}]

    def ask(label, value="", **kw):
        got = history.check(rows, [{**q(label, kind=kw.pop("kind", "text")), "value": value, "history": True, "context": "Company: Gamma", **kw}], A._plain)
        return got[0].get("q0", ["kept"])[0]
    assert ask("End date*", hint="MM/DD/YYYY") == "02/29/2024" and ask("Start date*", hint="MM/DD/YYYY") == "09/01/2023"
    assert ask("To", hint="DD/MM/YYYY") == "29/02/2024" and ask("End date", kind="date") == "2024-02-29" and ask("To", hint="MM/YYYY") == "02/2024"
    assert ask("End date", "2024-02-01", kind="date") == "2024-02-29" and ask("End date", "2024-02-29", kind="date") == "kept"
    assert ask("Start date", "2023-09-01", kind="date") == "kept"
    now = date.today()
    assert history.day_for((now.year, now.month), "end date") == now.day               # not a day that hasn't come yet
    assert history.day_for((2027, 4), "graduation date") == 30


def test_what_counts_as_kept():
    ok = lambda want, got, **kw: runner.kept({**q("x"), **kw}, want, got)
    assert ok("519-555-0100", "+1 (519) 555-0100") and ok("N9A 1A1", "N9A1A1") and ok("28", "$28.00") and ok("https://linkedin.com/in/j", "linkedin.com/in/j")
    assert ok("2027-05-03", "03/05/2027", hint="DD/MM/YYYY") and not ok("2027-05-03", "05/01/2027") and ok("09/2024", "Sep 2024")
    assert not ok("Northwind", "Nort") and not ok("519-555-0100", "519-555-01") and not ok("28", "")


def test_questions_fit_the_person():
    nurse = data(status="Canadian citizen", enrolled="No", education_level="Bachelor's degree", term_lengths="", coop="", returning="")
    assert A.missing(nurse) == [] and A.missing({**nurse, "answers": {**nurse["answers"], "enrolled": "Yes"}})
    none = {**nurse, "answers": {**nurse["answers"], "education_level": A.NO_SCHOOL, "school": "", "degree": "", "graduation": ""}}
    assert A.missing(none) == []
    old = data(status="Canadian citizen", permit_expiry="2027-01-01", reference1="Sam, 519-555-0101")      # left from before
    assert not {"permit_expiry", "reference1"} & set(A.for_claude(old))
    assert A.direct(q("Highest level of education completed", ["Bachelor Degree", "Master Degree"]), nurse) == "Bachelor Degree"
    assert A.direct(q("Middle name"), data(middle_name="Ray")) == "Ray" and A.direct(q("Address Line 2"), data(address2="Unit 4")) == "Unit 4"


@chrome
def test_a_slow_site_is_waited_for(settings, profile, site, tmp_path):
    H, got, url = site
    H.page = "<h1>Data Analyst</h1><a href='/form?slow'>Apply now</a>"
    (state, note), seen = go(task(settings, profile, source="sitemap_jsonld"), url + "/login", tmp_path)
    assert state == "submitted" and len(got) == 1, note


@chrome
def test_nothing_is_sent_without_the_resume(settings, profile, site, tmp_path):
    H, got, url = site
    H.page = "<h1>Data Analyst</h1><form method=post><label for=f>Full name*</label><input id=f name=f><button>Submit</button></form>"
    (state, note), _ = go(task(settings, profile, source="sitemap_jsonld"), url + "/login", tmp_path)
    assert state == "needs_you" and "your resume" in note and got == []


STEPS = """<html><body><h2>Step</h2><div id=r></div><script>
let step=1, d={}; const R=document.getElementById('r');
const sel=(k,l,o)=>`<label for=${k}>${l}*</label><select id=${k} required onchange="d.${k}=this.value;draw()"><option value="">Please Select</option>${o.map(x=>`<option ${d[k]==x?'selected':''}>${x}</option>`).join('')}</select>`;
const inp=(k,l)=>`<label for=${k}>${l}*</label><input id=${k} required value="${d[k]||''}" oninput="d.${k}=this.value">`;
function draw(){ // a brand new form after every choice, like React sites
  R.innerHTML = step==1 ? `<label for=cv>Upload resume</label><input type=file id=cv onchange="d.cv=this.files[0].name"><h3>My information</h3>`+inp('first','First Name')+inp('last','Last Name')+inp('mail','Email address')+sel('src','How did you hear about us?',['Company website','Other'])+sel('w','Have you worked for Acme?',['Yes','No'])+(d.w=='No'?sel('x','Phone Device Type',['Mobile','Landline']):'')+`<label id=lm>Province*</label><button id=mb type=button aria-haspopup=listbox aria-labelledby='lm mb' onclick="ul.hidden=false">${d.prov||'Select One'}</button><div id=ul hidden><div role=option onclick="d.prov='Ontario';draw()">Ontario</div><div role=option>Quebec</div></div><button onclick="go()">Next</button>`
  : step==2 ? `<h3>Application questions</h3>`+inp('fork','Do you own a forklift?')+`<button onclick="go()">Next</button>`
  : `<h3>Review</h3><button onclick="fetch('/send',{method:'POST',body:JSON.stringify(d)}).then(()=>{R.innerHTML='<h1>Thank you for applying</h1>'})">Submit</button>`; }
function go(){ setTimeout(()=>{step++;draw()},600) } draw();
</script></body></html>"""


HISTORY = """<html><body><h1>My experience</h1><label for=cv>Upload resume</label><input type=file id=cv><div id=r></div>
<h3>You</h3><label for=n>Full name*</label><input id=n><label for=e>Email*</label><input id=e><button onclick="send()">Submit</button><script>
let jobs=[['Intern','Beta','',true,'01/2024',''],['Clerk','Gamma','',false],['Cook','Eta','',false,'02/2023','09/2023']], ed=[['','Bachelor Degree','2021'],['','','2026']]; const R=document.getElementById('r');
function draw(){ R.innerHTML='<h3>Work experience</h3><section>'+jobs.map((j,i)=>`<div class=entry><button aria-label="Delete experience" onclick="jobs.splice(${i},1);draw()">x</button><label for=t${i}>Job title*</label><input id=t${i} value="${j[0]}"><label for=c${i}>Company*</label><input id=c${i} value="${j[1]}"><label for=b${i}>Role description</label><textarea id=b${i} oninput="jobs[${i}][6]=this.value">${j[6]||'garbled text'}</textarea><label for=l${i}>Location*</label><input id=l${i} value="${j[2]}" oninput="jobs[${i}][2]=this.value"><label for=f${i}>From*</label><input id=f${i} placeholder="MM/YYYY" value="${j[4]||''}" oninput="jobs[${i}][4]=this.value">${j[3]?'':`<label for=o${i}>To*</label><input id=o${i} name=to placeholder="MM/YYYY" value="${j[5]||''}" onkeydown="this.k=1" onblur="if(!this.k&&!this.dataset.ok)this.value='';else{jobs[${i}][5]=this.value}">`}<label><input type=checkbox id=k${i} ${j[3]?'checked':''} onchange="jobs[${i}][3]=this.checked;draw()"> I currently work here</label></div>`).join('')
 +'</section><h3>Education</h3><section>'+ed.map((x,i)=>`<div class=entry><button aria-label="Delete" onclick="if(confirm('Sure?')){ed.splice(${i},1);draw()}"><i class=trash></i></button><label for=s${i}>School or University*</label><select id=s${i} required onfocus="more(this)" onchange="ed[${i}][0]=this.value"><option value="">Please Select</option></select><label for=d${i}>Degree*</label><select id=d${i} required onchange="ed[${i}][1]=this.value"><option value="">Please Select</option>${['Bachelor Degree','Master Degree','Master of Laws'].map(o=>`<option ${o==x[1]?'selected':''}>${o}</option>`).join('')}</select><label for=y${i}>From*</label><input id=y${i} value="${x[2]}"></div>`).join('')+'</section>'; }
function more(s){ setTimeout(()=>{ if(s.options.length<2) ['1_DECEMBER_UNIVERSITY','UNIVERSITY_OF_WINDSOR','UNIVERSITY_OF_WINCHESTER'].forEach(o=>s.add(new Option(o,o))) },500) }
function send(){ fetch('/send',{method:'POST',body:JSON.stringify({jobs,ed})}).then(()=>{document.body.innerHTML='<h1>Thank you for applying</h1>'}) } draw();
</script></body></html>"""


@chrome
def test_only_the_chosen_school_and_each_jobs_own_place(settings, profile, site, tmp_path, monkeypatch):
    H, got, url = site
    H.page = HISTORY
    t = task(settings, profile, source="sitemap_jsonld")
    t.master = {"education": [{"school": "University of Windsor", "credential": "Master", "start": "May 2026", "end": "Present"},
                              {"school": "Patel University", "credential": "Bachelor", "start": "Aug 2021", "end": "Apr 2025"}],
                "experience": [{"company": "Beta", "date": "Sep 2024"}, {"company": "Gamma", "start": "Jan 2026", "end": "Present"},
                               {"company": "Eta", "start": "Feb 2023", "end": "Jul 2023"}]}
    t.texts = [{"title": "Intern", "company": "Beta", "bullets": "• Built a thing"}]
    t.master["experience"][0]["title"] = "Intern"
    t.master["experience"][1]["bullets"] = ["Sold things"]
    d = data(school="University of Windsor", degree="Master of Applied Computing", form_schools=A.ONE_SCHOOL)
    assert [e["school"] for e in runner.for_forms(t.master, d)["education"]] == ["University of Windsor"]
    assert len(runner.for_forms(t.master, data())["education"]) == 2
    monkeypatch.setattr(runner, "by_claude", lambda _t, qs, _d: {q["id"]: ["Pune" if "Beta" in q["context"] else "Delhi"] for q in qs})
    (state, note), _ = go(t, url + "/login", tmp_path, d)
    assert state == "submitted", note
    sent = json.loads(got[0].encode("latin1").decode("utf-8"))
    assert [j[2] for j in sent["jobs"]] == ["Pune", "Delhi", "Delhi"]                    # not the home city
    assert [j[6] for j in sent["jobs"][:2]] == ["• Built a thing", "• Sold things"]          # the resume built for this job, else the profile
    assert sent["jobs"][0][4:6] == ["09/2024", "09/2024"] and sent["jobs"][1][4] == "01/2026" and sent["jobs"][2][5] == "07/2023"        # the record's dates win
    assert [j[3] for j in sent["jobs"]] == [False, True, False]                         # still working there or not
    assert [e[:2] for e in sent["ed"]] == [["UNIVERSITY_OF_WINDSOR", "Master Degree"]]


def test_form_is_checked_against_the_persons_own_jobs():
    rows = [{"title": "Intern", "company": "Beta Labs", "city": "Pune, India", "start": "Dec 2024", "end": "Mar 2025"},
            {"title": "Clerk", "company": "Gamma", "date": "Sep 2024"}, {"title": "Dev", "company": "Delta", "start": "Jan 2026", "end": "Present"}]

    def ask(i, label, value, about, **kw):
        return {**q(label, **kw), "id": i, "value": value, "history": True, "context": about}
    beta, gamma = "Job title: Intern; Company: Beta Labs", "Company: Gamma"
    fix, settled, notes = history.check(rows, [
        ask("a", "From*", "12/2024", beta), ask("b", "To*", "05/2025", beta), ask("c", "Location", "Windsor, Ontario", beta),
        ask("d", "End date", "2025-01-01", gamma, kind="date"), ask("e", "Job title*", "Intern", "Company: Beta Labs"),
        ask("f", "Company*", "Unknown Inc", "Job title: Cook"), ask("g", "To", "", "Company: Delta")], A._plain)
    assert fix == {"b": ["03/2025"], "c": ["Pune, India"], "d": ["2024-09-30"]} and settled == {"a", "e"}
    assert any("was 05/2025, your profile says 03/2025" in n for n in notes) and any("Unknown Inc" in n for n in notes)
    assert history.month("September 2024") == history.month("2024-09") == (2024, 9) and history.month("13/2024") is None


def test_split_dates_descriptions_and_degree_levels(settings, profile):
    rows = [{"title": "Clerk", "company": "Gamma", "start": "Sep 2024", "end": "Mar 2025"}]

    def ask(i, label, options=(), kind="text", **kw):
        return {**q(label, options, kind), "id": i, "history": True, "context": "Company: Gamma", **kw}
    fix, _, _ = history.check(rows, [
        ask("a", "From (Month)", ["Aug", "Sep"], "select"), ask("b", "From (Year)", ["2023", "2024"], "select"), ask("c", "End Year"), ask("d", "End Month"),
        ask("e", "To", ["February", "March"], "select"), ask("f", "Role description", kind="long", max=20)], A._plain,
        [{"title": "Clerk", "company": "Gamma", "bullets": "• Did one\n• Did two\n• Did three"}])
    assert fix == {"a": ["Sep"], "b": ["2024"], "c": ["2025"], "d": ["03"], "e": ["March"], "f": ["• Did one\n• Did two"]}
    levels = ["Bachelor Degree", "Master Degree", "Master of Laws"]
    assert A.degree_level(levels, "Master of Applied Computing") == "Master Degree" and A.degree_level(levels, "Certificate") is None
    # a detail nobody knows is asked with the job's name, and the answer is used for that job only
    t, one = task(settings, profile), {**ask("q0", "Supervisor*"), "nth": 1, "section": ""}
    assert runner.asked_as(one) == "Supervisor (Gamma)" and runner.decide(t, [one], data())[1]
    d = {**data(), "extra": [{"q": "Supervisor (Gamma)", "a": "Sam"}]}
    assert runner.decide(t, [one], d)[0] == {"q0": ["Sam"]} and runner.decide(t, [{**one, "context": "Company: Beta"}], d)[1]


def test_job_dates_are_saved(local):  # noqa: F811
    c, _ = local
    page = c.get("/p/jordan/profile")
    n = page.text.count('<fieldset class="jobrow">') - 1
    form = {"csrf": csrf_of(page.text), f"title{n}": "Clerk", f"company{n}": "Gamma", f"city{n}": "Windsor", f"start{n}": "09/2024", f"end{n}": "01/2024"}
    assert "Gamma" in c.post("/p/jordan/history", data=form).text and c.get("/p/jordan/profile").text.count('value="Gamma"') == 0
    assert "Saved." in c.post("/p/jordan/history", data={**form, f"end{n}": "12/2024"}).text
    after = c.get("/p/jordan/profile").text
    assert 'value="Gamma"' in after and 'value="12/2024"' in after
    assert c.post("/p/jordan/history", data={**form, "csrf": "x"}).status_code == 403


def test_chat_commands():
    said = {"Stop": "pause", "dont start": "pause", "don't continue": "pause", "please stop it": "pause", "Continue": "continue", "ok go ahead": "continue",
            "submit it": "submit", "End": "end", "No": None, "Windsor": None, "I stopped working there": None, "start in May": None}
    assert {k: command(k) for k in said} == said


@chrome
def test_paused_keeps_what_the_person_changed(settings, profile, site, tmp_path, monkeypatch):
    H, got, url = site
    H.page = STEPS
    monkeypatch.setattr(runner, "ask_person", lambda *a, real=runner.ask_person: real(*a[:5], True))
    t, saw, real = task(settings, profile, source="sitemap_jsonld"), [], runner.fill_again
    t.room = Room("Acme")
    A.save(profile, {**data(phone_type="Mobile"), "extra": [{"q": "Do you own a forklift?", "a": "No"}]})

    def fill(fr, q, v, *task):
        real(fr, q, v, *task)
        if q["label"].startswith("First Name"):
            t.room.order = "pause"
    monkeypatch.setattr(runner, "fill_again", fill)

    def say(state, note):
        saw.append(state)
        if state == "paused":
            t.room.order = None
            wait = runner.order

            def person(task, *kinds):                            # types in Chrome, then presses Continue
                if "continue" in kinds:
                    monkeypatch.setattr(runner, "order", wait)
                    page[0].fill("#last", "Lee-Smith")
                    return "continue"
            monkeypatch.setattr(runner, "order", person)
    page, first = [], runner._run
    monkeypatch.setattr(runner, "_run", lambda p, *a: (page.append(p), first(p, *a))[1])
    state, note = runner.apply(t, url + "/login", say, show=False, profile_dir=tmp_path / "b", wait=5, login_wait=20)
    assert state == "submitted" and "paused" in saw, note
    assert json.loads(got[0])["last"] == "Lee-Smith" and json.loads(got[0])["first"] == "Jordan"


@chrome
def test_help_and_continue(settings, profile, site, tmp_path, monkeypatch):
    """A question ApplyMate can't fill in: the person is asked, presses Continue, and the rest goes on."""
    H, got, url = site
    H.page = HISTORY.replace("<h3>You</h3>", "<h3>You</h3><label for=z>Badge*</label><input id=z>")
    t, saw, real = task(settings, profile, source="sitemap_jsonld"), [], runner.fill_again
    t.room, t.master = Room("Acme"), {"experience": [{"company": "Beta", "date": "Sep 2024"}, {"company": "Gamma", "date": "May 2025"},
                                                          {"company": "Eta", "start": "Feb 2023", "end": "Jul 2023"}]}
    monkeypatch.setattr(runner, "help_with", lambda *a, real=runner.help_with: real(*a[:6], True))

    def fill(fr, q, v, *task):
        if q["label"] == "Badge*":
            raise ValueError("stuck")
        real(fr, q, v, *task)
    monkeypatch.setattr(runner, "fill_again", fill)
    monkeypatch.setattr(runner, "by_claude", lambda _t, qs, _d: {q["id"]: ["Pune"] for q in qs})

    def say(state, note):
        saw.append((state, note))
        if state == "help":
            t.room.order = "continue"
    A.save(profile, data(form_schools=A.ONE_SCHOOL))
    state, note = runner.apply(t, url + "/login", say, show=False, profile_dir=tmp_path / "b", wait=5, login_wait=20)
    asked = [n for st, n in saw if st == "help"]
    assert state == "submitted" and any("Badge" in n for n in asked) and not any("currently" in n for n in asked), (note, asked)
    assert [j[3] for j in json.loads(got[0])["jobs"]] == [False, False, False]


@chrome
def test_question_is_shown_again_after_a_pause(settings, profile, site, tmp_path, monkeypatch):
    H, got, url = site
    H.page = STEPS
    monkeypatch.setattr(runner, "ask_person", lambda *a, real=runner.ask_person: real(*a[:5], True))
    t, saw = task(settings, profile, source="sitemap_jsonld"), []
    t.room = Room("Acme")
    A.save(profile, data(phone_type="Mobile"))

    def say(state, note):
        saw.append(state)
        if state == "paused":
            t.room.order = "continue"
        elif state == "asking" and saw.count("asking") == 1:
            t.room.order = "pause"
        elif state == "asking":
            d = A.load(profile)
            d["extra"], d["pending"] = [{"q": "Do you own a forklift?", "a": "No"}], []
            A.save(profile, d)
    state, note = runner.apply(t, url + "/login", say, show=False, profile_dir=tmp_path / "b", wait=5, login_wait=20)
    assert state == "submitted" and saw[saw.index("paused"):].count("asking") == 1, (note, saw)


def test_chat_window_needs_its_secret_address(local):  # noqa: F811
    c, db = local
    auto = c.app.state.auto
    room = Room("Acme")
    auto.rooms = {room.token: ("jordan", 1, room)}
    assert c.get("/auto/wrong").status_code == 404 and c.post("/auto/wrong/say", data={"text": "stop"}).status_code == 404
    assert c.get(f"/auto/{room.token}").status_code == 200
    assert c.post(f"/auto/{room.token}/say", data={"text": "stop"}, headers={"origin": "https://evil.example"}).status_code == 403
    assert c.post(f"/auto/{room.token}/say", data={"text": "stop"}).json()["ok"] and room.take("pause") == "pause"
    c.post(f"/auto/{room.token}/say", data={"text": "submit"})
    assert ("jordan", 1) not in auto.said and "isn't ready" in room.lines[-1]["text"]       # nothing is on preview


@chrome
def test_nothing_is_sent_until_the_person_presses_submit(settings, profile, site, tmp_path, monkeypatch):
    H, got, url = site
    monkeypatch.setattr(runner, "REVIEW_SECONDS", 3)
    t = task(settings, profile)
    t.approve = lambda: None
    (state, _), seen = go(t, url, tmp_path)
    assert state == "not_sent" and "review" in seen and got == []
    t = task(settings, profile)
    t.approve = lambda: "no"
    assert go(t, url, tmp_path)[0][0] == "cancelled" and got == []


SLOW_LISTS = """<body><div id=hear><label for=q1>How did you hear about us?*</label><input id=q1 role=combobox OWN1 onclick="show('q1')"></div>
<div><label for=q2>Gender*</label><input id=q2 role=combobox OWN2 onclick="show('q2')"></div>
<div><label for=q3>Which group?*</label><input id=q3 role=combobox OWN3 onclick="show('q3')"></div><div id=pop></div><script>
const L = {q1: ['No Selection', 'LinkedIn', 'Other'], q2: ['No Selection', 'Female', 'Other'], q3: ['No Selection', 'Inuit', 'Other']};
let last = 0;
function show(id) { const me = ++last; setTimeout(() => { if (me === last) pop.innerHTML = `<ul id=${id}_list>` + L[id].map(o => `<li role=option onclick="${id}.value='${o}';pop.innerHTML=''">${o}</li>`).join('') + '</ul>'; }, 600); }
document.addEventListener('keydown', e => { if (e.key === 'Escape' && CLOSES) { const me = last; setTimeout(() => { if (me === last) pop.innerHTML = ''; }, 600); } });
</script>"""


@chrome
@pytest.mark.parametrize("own", [True, False])
@pytest.mark.parametrize("closes", ["true", "false"])
def test_a_slow_list_is_never_read_for_the_next_question(own, closes):
    from playwright.sync_api import sync_playwright
    html = SLOW_LISTS.replace("CLOSES", closes)
    for i in "123":
        html = html.replace(f"OWN{i}", f"aria-controls=q{i}_list" if own else "")
    with sync_playwright() as pw:
        b = pw.chromium.launch(channel="chrome", headless=True)
        try:
            page = b.new_page()
            page.set_content(html)
            qs = runner.scan(page.main_frame)
            assert [x["options"][1] for x in qs] == ["LinkedIn", "Female", "Inuit"]
            for x in qs:
                runner.fill(page.main_frame, x, ["Other"])           # in every list: a click in the wrong one would show
            assert [page.input_value(f"#q{i}") for i in "123"] == ["Other"] * 3
        finally:
            b.close()


@chrome
def test_every_page_of_a_form_that_redraws_itself(settings, profile, site, tmp_path, monkeypatch):
    H, got, url = site
    H.page = STEPS
    t, saw = task(settings, profile, source="sitemap_jsonld"), []
    monkeypatch.setattr(runner, "ask_person", lambda *a, real=runner.ask_person: real(*a[:5], True))
    A.save(profile, data(phone_type="Mobile"))

    def say(state, note):
        saw.append(state)
        if state == "asking":                                   # the person answers while the form stays open
            d = A.load(profile)
            assert [x["q"] for x in d["pending"]] == ["Do you own a forklift?"] and got == []
            d["extra"], d["pending"] = [{"q": "Do you own a forklift?", "a": "No"}], []
            A.save(profile, d)
    state, note = runner.apply(t, url + "/login", say, show=False, profile_dir=tmp_path / "b", wait=5, login_wait=20)
    assert state == "submitted" and "asking" in saw, note
    assert json.loads(got[0]) == {"cv": "Resume.pdf", "first": "Jordan", "last": "Lee", "mail": "jordan@example.com",
                                  "src": "Company website", "w": "No", "x": "Mobile", "prov": "Ontario", "fork": "No"} and len(got) == 1


@chrome
def test_nothing_happens_without_a_sign_in(settings, profile, site, tmp_path):
    H, got, url = site
    (state, _), _ = go(task(settings, profile, source="workday"), url + "/login", tmp_path, shot=tmp_path / "s.png")
    assert state == "needs_login" and got == [] and not (tmp_path / "s.png").exists()    # never a picture of a login


def test_queue_rules_and_answers_page(local, db, settings, profile, monkeypatch):  # noqa: F811
    c, jid = local
    monkeypatch.setattr(service, "available", lambda s: None)
    db.x("UPDATE jobs SET apply_url='https://x.example.com/1' WHERE id=?", (jid,))
    tok = csrf_of(c.get("/p/jordan/answers").text)
    send = lambda **kw: c.post(f"/p/jordan/job/{jid}/auto", data={"csrf": tok, **kw}).json()
    assert send()["setup"] and "answers first" in send()["error"]
    assert c.post(f"/p/jordan/job/{jid}/auto", data={}).status_code == 403
    c.post("/p/jordan/answers", data={"csrf": tok, **GOOD, "auto_submit": "1", "gender": "Man", "xq": "Forklift?", "xa": "No"})
    d = A.load(profile)
    assert A.missing(d) == [] and d["extra"] == [{"q": "Forklift?", "a": "No"}]
    assert oct(profile.path("answers.yaml").stat().st_mode)[-3:] == "600"
    calls = []

    def fake(task, url, say, **kw):
        calls.append(task.resume)
        return "submitted", "ok"
    auto = c.app.state.auto
    auto.run, saved, put = fake, [], auto._set
    monkeypatch.setattr(auto, "_set", lambda *a: (saved.append((a[2], next(iter(auto.rooms.values()))[2].closed)), put(*a)))
    decide = lambda send: c.post(f"/p/jordan/job/{jid}/auto/decide", data={"csrf": tok, "send": send}).json()["ok"]
    assert not decide("1")                                                               # nothing is on preview
    db.x("INSERT INTO auto_applications (profile_id, job_id, state, note) VALUES ('jordan',?,'review','')", (jid,))
    auto.shown[("jordan", jid)] = [{"q": "City", "a": ["Windsor"]}]
    assert c.get(f"/p/jordan/job/{jid}/auto").json()["answers"] == [{"q": "City", "a": "Windsor"}]
    assert c.post(f"/p/jordan/job/{jid}/auto/decide", data={"send": "1"}).status_code == 403
    assert decide("1") and auto.said[("jordan", jid)] == "yes"
    db.x("DELETE FROM auto_applications")
    assert send()["ok"]
    auto.q.join()
    assert saved[-1] == ("submitted", False) and all(r.closed for _p, _j, r in auto.rooms.values())     # the chat closes after the result is known
    assert len(calls) == 1 and calls[0].is_file() and "Acme" in calls[0].name            # the resume built for this job
    assert c.get(f"/p/jordan/job/{jid}/auto").json()["state"] == "submitted"
    assert db.one("SELECT status FROM applications WHERE job_id=?", (jid,))["status"] == "applied"
    assert "already applied" in send()["error"] and len(calls) == 1
    db.x("UPDATE applications SET status='saved'")
    db.x("UPDATE auto_applications SET state='unconfirmed'")
    assert "Check your email" in send()["error"]
    db.x("UPDATE auto_applications SET state='submitting'")                               # stopped while sending
    assert service.Service(settings, db).state("jordan", jid)["state"] == "unconfirmed"


@chrome
def test_the_page_is_used_inside_applymate(settings, profile, site, tmp_path, monkeypatch):
    H, got, url = site
    H.extra = "<select id=z name=colour><option>Pick one<option>Red<option>Blue</select>"
    t, step, page = task(settings, profile), [], []
    t.view, first = View(), runner._run
    t.view.watchers = 1
    monkeypatch.setattr(runner, "_run", lambda p, *a: (page.append(p), first(p, *a))[1])
    assert not t.view.push([{"k": "text", "t": "x"}])                                    # ApplyMate is typing: hands off

    def click(sel):
        page[0].eval_on_selector(sel, "e => e.scrollIntoView({block: 'center'})")
        b = page[0].locator(sel).bounding_box()
        at = {"x": (b["x"] + b["width"] / 2) / t.view.width, "y": (b["y"] + b["height"] / 2) / t.view.height}
        assert t.view.push([{"k": "down", **at}, {"k": "up", **at}])

    def person():
        step.append(1)
        if len(step) == 1:
            click("#b")
            t.view.push([{"k": "key", "t": "End"}, *({"k": "text", "t": c} for c in "-Smith"), {"k": "paste", "t": "e"},
                         {"k": "nonsense"}, {"k": "key", "t": "F12"}])
        elif len(step) == 2:
            click("#z")
        elif len(step) == 3:
            assert [o["t"] for o in t.view.menu["options"]] == ["Pick one", "Red", "Blue"]
            t.view.push([{"k": "pick", "i": 2}])
        elif len(step) == 4:
            assert t.view.menu is None
            return "yes"
    t.approve = person
    (state, note), seen = go(t, url, tmp_path)
    assert state == "submitted", note
    assert "Lee-Smithe" in got[0] and "Blue" in got[0]
    assert t.view.n and t.view.image and not t.view.can and "127.0.0.1" in t.view.url
    parts = {(p, q): a for p, q, a in t.parts}
    assert parts[("Your details", "First Name")] == "Jordan" and parts[("Documents", "Resume")]


def test_messages_fit_the_screen():
    assert on_screen("Sign in or create your account on acme.com in the Chrome window. ApplyMate carries on.") == \
        "Sign in or create your account on acme.com. ApplyMate carries on."
    assert on_screen("Check it in the Chrome window, then") == "Check it on the page, then"
    room = Room("Acme", View())
    room.tell("Fix it in Chrome."), room.tell("I fixed it in Chrome", "you")
    assert [x["text"] for x in room.lines] == ["Fix it on the page.", "I fixed it in Chrome"]


def test_the_screen_and_its_live_page(local, db):  # noqa: F811
    c, jid = local
    auto, page = c.app.state.auto, f"/p/jordan/job/{jid}/apply"
    assert c.get(page, follow_redirects=False).status_code == 303                        # nothing is running
    room = Room("Acme", View())
    auto.rooms = {room.token: ("jordan", jid, room)}
    db.x("INSERT INTO auto_applications (profile_id, job_id, state, note) VALUES ('jordan',?,'review','')", (jid,))
    assert room.token in c.get(page).text and c.get(f"/p/jordan/job/{jid}/auto").json()["open"] == page
    do = lambda things, token=room.token, **h: c.post(f"/auto/{token}/do", content=json.dumps(things), headers=h)
    typed = [{"k": "text", "t": "a"}]
    assert do(typed, "wrong").status_code == 404 and c.get("/auto/wrong/live").status_code == 404
    assert do(typed, origin="https://evil.example").status_code == 403
    assert do(typed).json() == {"ok": False} and not room.view.todo                       # not the person's turn
    room.view.can = True
    assert do(typed).json() == {"ok": True} and list(room.view.todo) == typed
    assert do("text").json() == {"ok": False} and do([1, {"k": 2}]).json() == {"ok": False}
    room.parts += [("Your details", "City", "Windsor"), ("Your details", "City", "Toronto")]
    assert c.get(f"/auto/{room.token}/state").json()["parts"] == [{"t": "Your details", "items": [{"q": "City", "a": "Toronto"}]}]
    room.view.picture("QUJD", 800, 600)
    room.closed = True
    live = c.get(f"/auto/{room.token}/live").text
    assert "data: QUJD" in live and "event: end" in live and room.view.watchers == 0
    auto.rooms = {}
    db.x("DELETE FROM auto_applications")
    auto.settings.raw["auto_apply"] = {"screen": "two_windows"}
    assert not auto.one_window()


@chrome
def test_chrome_stays_in_sight_until_the_screen_is_open(settings, tmp_path, monkeypatch):
    from playwright.sync_api import sync_playwright
    windows = []
    monkeypatch.setattr(Screen, "_window", lambda self, state: windows.append(state))
    with sync_playwright() as pw:
        ctx = pw.chromium.launch_persistent_context(str(tmp_path / "c"), channel="chrome", headless=True)
        view = View()
        screen = Screen(ctx, view)
        screen.tick()
        assert view.shown and windows == []                      # no screen: the window is what they see
        view.watchers = 1
        screen.tick()
        assert not view.shown and windows == ["minimized"]
        view.watchers, screen.since = 0, time.monotonic() - 9
        screen.tick()
        assert not view.shown                                    # they looked away while it works: don't jump up
        view.can = True
        screen.tick()
        assert view.shown and windows[-1] == "normal"            # but they are needed now
        ctx.close()

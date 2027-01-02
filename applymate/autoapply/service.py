"""The auto apply queue: one application at a time, in the background, with its state kept in the database."""
from __future__ import annotations

import json
import queue
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

from ..db import DB
from ..logging_setup import get_logger
from ..profiles import Profile, load_profile
from ..store import read_jd, unconfirmed
from ..tracker import record_submission, set_status
from ..util import now_iso
from . import answers, runner
from .room import Room, command
from .view import View

log = get_logger("autoapply")
BUSY = ("queued", "building", "login", "filling", "asking", "help", "paused", "review", "submitting", "captcha")
SENT = ("submitted", "unconfirmed")
APPLIED = ("applied", "assessment", "interview", "offer", "rejected", "withdrawn")


class CantApply(Exception):
    def __init__(self, msg: str, setup: bool = False):
        super().__init__(msg)
        self.setup = setup


def available(settings) -> str | None:
    """Why auto apply can't run here, or None."""
    if settings.get("dashboard", "require_login", default=False) or not settings.get("auto_apply", "enabled", default=True):
        return "Auto apply only runs on your own computer."
    try:
        import playwright  # noqa: F401
    except ImportError:
        return "Auto apply isn't installed. Run: pip install 'applymate[autoapply]'"
    return None


class Service:
    def __init__(self, settings, db: DB, run=runner.apply):
        self.settings, self.db, self.run = settings, db, run
        self.q: queue.Queue = queue.Queue()
        self.thread: threading.Thread | None = None
        self.lock = threading.Lock()
        self.said: dict[tuple[str, int], str] = {}          # Submit / Cancel pressed on the preview
        self.shown: dict[tuple[str, int], list] = {}        # the answers to look over
        self.rooms: dict[str, tuple[str, int, Room]] = {}   # token: the chat of a running application
        self.base = ""                                      # this site's own address
        # stopped mid-way last time: anything that may have been sent must be checked by the person
        db.x("UPDATE auto_applications SET state='unconfirmed', note='ApplyMate stopped while sending. Check your email"
             " before applying again.', updated_at=? WHERE state IN ('submitting','captcha')", (now_iso(),))
        db.x("UPDATE auto_applications SET state='failed', note='ApplyMate was restarted before anything was sent.',"
             " updated_at=? WHERE state IN ('queued','building','login','filling','asking','help','paused','review')", (now_iso(),))

    def state(self, pid: str, job_id: int) -> dict | None:
        return self.db.one("SELECT * FROM auto_applications WHERE profile_id=? AND job_id=?", (pid, job_id))

    def add(self, p: Profile, job_id: int, checked: bool = False) -> None:
        why = available(self.settings)
        if why:
            raise CantApply(why)
        j = self.db.one("SELECT j.id, j.status, j.source, j.last_seen, j.apply_url, a.status AS app FROM jobs j LEFT JOIN applications a"
                        " ON a.job_id=j.id AND a.profile_id=? WHERE j.id=?", (p.id, job_id))
        if j and unconfirmed(j):
            raise CantApply("ApplyMate hasn't seen this job on the employer's own site, so it can't apply for you.")
        if not j or j["status"] != "open" or not str(j["apply_url"] or "").startswith("https://"):
            raise CantApply("This job isn't open for applications.")
        if j["app"] in APPLIED:
            raise CantApply("You already applied to this job.")
        left = answers.missing(answers.load(p))
        if left:
            raise CantApply(f"Finish your application answers first ({len(left)} left).", setup=True)
        limit = int(self.settings.get("auto_apply", "daily_limit", default=25))
        day = (datetime.now(timezone.utc) - timedelta(days=1)).replace(microsecond=0).isoformat()
        with self.lock:
            cur = self.state(p.id, job_id)
            if cur and cur["state"] in BUSY:
                raise CantApply("This application is already running.")
            if cur and cur["state"] == "submitted":
                raise CantApply("You already applied to this job.")
            if cur and cur["state"] == "unconfirmed" and not checked:
                raise CantApply("This may already have been sent. Check your email first.")
            n = self.db.one("SELECT COUNT(*) n FROM auto_applications WHERE profile_id=? AND sent_at >= ?", (p.id, day))["n"]
            if n >= limit:
                raise CantApply(f"You've reached the limit of {limit} automatic applications in 24 hours.")
            self.db.x("INSERT INTO auto_applications (profile_id, job_id, state, note, updated_at) VALUES (?,?,'queued','Waiting to start',?)"
                      " ON CONFLICT(profile_id, job_id) DO UPDATE SET state='queued', note='Waiting to start', updated_at=excluded.updated_at",
                      (p.id, job_id, now_iso()))
            self.q.put((p.id, job_id))
            if not self.thread or not self.thread.is_alive():
                self.thread = threading.Thread(target=self._work, name="autoapply", daemon=True)
                self.thread.start()

    def decide(self, pid: str, job_id: int, send: bool) -> bool:
        if (self.state(pid, job_id) or {}).get("state") != "review":
            return False
        self.said[(pid, job_id)] = "yes" if send else "no"
        return True

    def one_window(self) -> bool:
        """The job page and the chat together in ApplyMate, or (two_windows) a Chrome window with the chat beside it."""
        return self.settings.get("auto_apply", "screen", default="one_window") != "two_windows" \
            and bool(self.settings.get("auto_apply", "show_browser", default=True))

    def token(self, pid: str, job_id: int) -> str | None:
        """The address of this person's running or just finished application."""
        return next((t for t, (p, j, room) in self.rooms.items() if (p, j) == (pid, job_id) and room.view), None)

    def view(self, token: str) -> View | None:
        got = self.rooms.get(token)
        return got[2].view if got else None

    def over(self, token: str) -> bool:
        got = self.rooms.get(token)
        return not got or got[2].closed

    def panel(self, token: str) -> dict | None:
        got = self.rooms.get(token)
        if not got:
            return None
        pid, job_id, room = got
        row = self.state(pid, job_id) or {}
        state, parts = row.get("state"), {}
        for part, q, a in list(room.parts):                 # the last answer to a question counts
            parts.setdefault(part, {})[q] = a
        return {"note": row.get("note") or "", "parts": [{"t": t, "items": [{"q": q, "a": a[:1500]} for q, a in x.items()]} for t, x in parts.items()],
                "title": room.title, "state": state, "lines": room.lines, "closed": room.closed,
                "question": {**room.questions[0], "options": [o for o in room.questions[0]["options"] if len(room.questions[0]["options"]) <= 40]}
                if room.questions and state == "asking" else None,
                "answers": [{"q": x["q"], "a": ", ".join(x["a"])[:1500]} for x in self.shown.get((pid, job_id), [])]
                if state == "review" else []}

    def hear(self, token: str, text: str) -> bool:
        """Something the person typed or pressed in the chat."""
        got = self.rooms.get(token)
        text = " ".join(text.split())[:1500]
        if not got or got[2].closed or not text:
            return False
        pid, job_id, room = got
        room.tell(text, "you")
        state, cmd = (self.state(pid, job_id) or {}).get("state"), command(text)
        if state in ("submitting", "captcha"):
            room.tell("It's being sent right now, so it can't be changed any more.")
        elif cmd == "submit" or cmd == "end" and state == "review":
            if not self.decide(pid, job_id, cmd == "submit"):
                room.tell("It isn't ready to send yet. You'll see a Submit button when everything is filled in.")
        elif cmd in ("pause", "end"):
            room.order = cmd
            if cmd == "pause" and state != "paused":
                room.tell("OK, pausing.")
        elif cmd == "continue" and state in ("paused", "help"):
            room.order = "continue"
        elif state == "asking" and room.questions and not cmd:
            self._answer(pid, job_id, room, text)
        elif cmd == "continue":
            room.tell({"review": "Press Submit when you're happy with it.", "asking": "I need an answer to the question first.",
                       "login": "I carry on as soon as you're signed in."}.get(state, "I'm already working on it."))
        else:
            room.tell("I understand: stop, continue, submit and end. To change an answer, press Pause, change it in Chrome, then press Continue.")
        return True

    def _answer(self, pid: str, job_id: int, room: Room, text: str) -> None:
        q = room.questions[0]
        v = answers.pick(q["options"], text) if q["options"] else text
        if not v:
            words = set(answers._plain(text).split())
            near = sorted((o for o in q["options"] if words & set(answers._plain(o).split())),
                          key=lambda o: -len(words & set(answers._plain(o).split())))[:6]
            room.tell("That isn't one of the choices. " + ("Did you mean: " + "; ".join(near) + "?" if near else "Please pick one shown on the form."))
            return
        p = load_profile(self.settings, pid)
        data = answers.load(p)
        land = (self.db.one("SELECT country FROM jobs WHERE id=?", (job_id,)) or {}).get("country")
        answers.remember(data, q["q"], v, land)
        data["pending"] = [x for x in data["pending"] if x["q"] != q["q"]]
        answers.save(p, data)
        room.questions = room.questions[1:]
        room.tell("Saved. I'll use it on other forms too.")

    def _set(self, pid: str, job_id: int, state: str, note: str) -> None:
        self.db.x("UPDATE auto_applications SET state=?, note=?, updated_at=? WHERE profile_id=? AND job_id=?",
                  (state, note[:600], now_iso(), pid, job_id))
        if state in SENT:
            self.db.x("UPDATE auto_applications SET sent_at=? WHERE profile_id=? AND job_id=?", (now_iso(), pid, job_id))

    def _work(self) -> None:
        while True:
            pid, job_id = self.q.get()
            try:
                self.one(pid, job_id)
            except Exception as e:
                log.error("auto apply crashed", extra={"data": {"job": job_id, "err": f"{type(e).__name__}: {e}"[:300]}})
                cur = self.state(pid, job_id) or {}
                maybe = cur.get("state") in ("submitting", "captcha")
                for _p, _j, room in self.rooms.values():
                    room.closed = True
                self._set(pid, job_id, "unconfirmed" if maybe else "failed",
                          "Something went wrong while sending. Check your email before applying again." if maybe
                          else "Something went wrong before anything was sent.")
            finally:
                self.q.task_done()

    def one(self, pid: str, job_id: int) -> None:
        from ..docs.builder import TailorError, tailor_job
        from ..docs.render import RenderError
        self.said.pop((pid, job_id), None)

        about = self.db.one("SELECT title, company FROM jobs WHERE id=?", (job_id,)) or {}
        room = Room(f"{about.get('company', '')} · {about.get('title', '')}", View() if self.one_window() else None)
        self.rooms = {room.token: (pid, job_id, room)}      # one application runs at a time

        def say(state, note):
            if state == "review":
                self.said.pop((pid, job_id), None)
                self.shown[(pid, job_id)] = list(task.filled)
            room.tell(note)
            self._set(pid, job_id, state, room.words(note))
        p = load_profile(self.settings, pid)
        j = self.db.one("SELECT * FROM jobs WHERE id=?", (job_id,))
        src = self.db.one("SELECT external_id FROM job_sources WHERE job_id=? AND source=? AND is_employer_ats=1"
                          " ORDER BY active DESC LIMIT 1", (job_id, j["source"])) or {}
        say("building", "Building your resume and cover letter for this job")
        try:
            doc = tailor_job(self.settings, self.db, p, job_id)
        except (TailorError, RenderError) as e:
            say("failed", f"Couldn't build the resume: {e}")
            room.closed = True
            return
        folder = Path(doc["folder"])
        resume = Path(doc["resume_path"])                 # the one-page resume built for this job
        cover = Path(doc["cover_path"]) if doc.get("cover_path") else None
        task = runner.Task(self.settings, p, j, (read_jd(j) or "").split("\n---\n", 1)[-1], p.master_resume(),
                           resume, cover if cover and cover.is_file() else None)
        form = folder / "application_form.json"
        if form.is_file():
            task.texts = json.loads(form.read_text(encoding="utf-8")).get("jobs") or []
        task.room, task.panel_url = room, f"{self.base}/auto/{room.token}" if self.base else ""
        task.view, task.parts = room.view, room.parts
        task.approve = lambda: self.said.get((pid, job_id))
        url = runner.form_url(j["source"], j["board"] or "", str(src.get("external_id") or ""), j["apply_url"])
        state, note = self.run(task, url, say, show=bool(self.settings.get("auto_apply", "show_browser", default=True)),
                               profile_dir=self.settings.db_path.parent / "browser" / p.id,
                               shot=folder / "application_screenshot.png")
        (folder / "application_sent.json").write_text(json.dumps(
            {"state": state, "note": note, "at": now_iso(), "answers": task.filled}, ensure_ascii=False, indent=1), encoding="utf-8")
        note = room.words(note)
        self._set(pid, job_id, state, note)
        room.closed = True
        if state in SENT:
            record_submission(self.db, pid, job_id, "tailored", str(resume), str(task.cover) if task.cover else None)
        if state == "submitted":
            set_status(self.db, pid, job_id, "applied", "sent by auto apply")
        log.info("auto apply", extra={"data": {"job": job_id, "state": state}})

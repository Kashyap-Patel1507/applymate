"""The employer's page shown live inside ApplyMate, and the person's clicks and typing passed on to it.

`View` is shared with the web server. `Screen` runs where Chrome runs: it sends pictures of the page to the view and
does what the person does in it. What they type goes to the employer's page only: it is never logged or stored.
"""
from __future__ import annotations

import re
import threading
import time
from collections import deque

from ..logging_setup import get_logger

log = get_logger("autoapply")
HANDS = ("login", "asking", "help", "paused", "review", "captcha")       # when the page is the person's to use
ALWAYS = ("size", "chrome", "back")
KEYS = re.compile(r"((Shift|Meta|Control|Alt)\+){0,3}([A-Za-z]|Enter|Tab|Backspace|Delete|Escape|Home|End|PageUp|PageDown|Arrow(Up|Down|Left|Right))")
MIN, MAX = (480, 360), (1600, 1400)
AT = """([x, y]) => { let e = document.elementFromPoint(x, y);
  while (e && e.shadowRoot) { const i = e.shadowRoot.elementFromPoint(x, y); if (!i || i === e) break; e = i; } return e; }"""
WHAT = """e => { const r = e.getBoundingClientRect(); return { tag: e.localName, x: r.left + e.clientLeft, y: r.top + e.clientTop, w: r.width, h: r.height,
  list: e.localName === 'select' && !e.multiple && e.size < 2 && !e.disabled }; }"""
OPTIONS = "e => [...e.options].slice(0, 400).map(o => ({ t: o.text.trim().slice(0, 200), off: o.disabled, on: o.selected }))"


class View:
    """The latest picture and what the person did. Used from two threads."""
    def __init__(self):
        self.lock = threading.Lock()
        self.n, self.image, self.width, self.height = 0, "", 0, 0
        self.url, self.hint = "", ""
        self.can = False                        # the person may use the page now
        self.shown = False                      # the real Chrome window is open instead
        self.watchers = 0                       # how many screens show it now
        self.menu: dict | None = None           # an open drop-down list, drawn by ApplyMate
        self.todo: deque = deque()

    def picture(self, image: str, width: float, height: float) -> None:
        with self.lock:
            self.image, self.width, self.height, self.n = image, width, height, self.n + 1

    def info(self) -> dict:
        return {"url": self.url, "can": self.can, "shown": self.shown, "menu": self.menu, "hint": self.hint}

    def push(self, things) -> bool:
        """False when nothing was taken: it isn't the person's turn, or the request makes no sense."""
        ok = False
        for o in things[:200] if isinstance(things, list) else []:
            if isinstance(o, dict) and isinstance(o.get("k"), str) and (self.can or o["k"] in ALWAYS) and len(self.todo) < 1000:
                self.todo.append(o)
                ok = True
        return ok


def _part(v) -> float:
    return min(max(float(v), 0.0), 1.0)


class Screen:
    def __init__(self, ctx, view: View):
        self.ctx, self.view = ctx, view
        self.page = self.cdp = self.select = None
        self.size = (1000, 760)
        self.skip_up = False
        self.last = 0.0                         # when the person last did something: answer quickly for a while
        self.alone = not view.watchers          # nobody has ApplyMate's screen open: Chrome stays in sight
        self.since = time.monotonic()
        view.shown = self.alone
        self.follow(ctx.pages[-1])
        if not self.alone:
            self._window("minimized")

    # ---- the picture
    def follow(self, page) -> None:
        """Show this tab. Sign-in pop-ups are tabs of their own."""
        if self.cdp:
            try:
                self.cdp.detach()
            except Exception:
                pass                            # that tab is gone
        self.page, self.view.menu, self.select = page, None, None
        cdp = self.cdp = self.ctx.new_cdp_session(page)

        def frame(e):
            if cdp is not self.cdp:
                return
            m = e["metadata"]
            self.view.picture(e["data"], m["deviceWidth"], m["deviceHeight"])
            try:
                cdp.send("Page.screencastFrameAck", {"sessionId": e["sessionId"]})
            except Exception:
                pass                            # closed meanwhile
        cdp.on("Page.screencastFrame", frame)
        page.on("filechooser", self._file)
        self._fit()
        cdp.send("Page.startScreencast", {"format": "jpeg", "quality": 78, "maxWidth": 2400, "maxHeight": 2000})

    def _file(self, _chooser) -> None:
        self.view.hint = "To choose a file yourself, press Open in Chrome."

    def _fit(self) -> None:
        if self.view.shown:
            self.cdp.send("Emulation.clearDeviceMetricsOverride")
        else:
            self.cdp.send("Emulation.setDeviceMetricsOverride", {"width": self.size[0], "height": self.size[1], "deviceScaleFactor": 0, "mobile": False})

    def _window(self, state: str) -> None:
        try:
            w = self.cdp.send("Browser.getWindowForTarget")["windowId"]
            self.cdp.send("Browser.setWindowBounds", {"windowId": w, "bounds": {"windowState": state}})
        except Exception as e:
            log.warning("auto apply: window", extra={"data": {"state": state, "err": type(e).__name__}})

    def open_chrome(self, on: bool) -> None:
        self.view.shown, self.view.menu, self.view.hint = on, None, ""
        self.page.remove_listener("filechooser", self._file)      # in Chrome its own file window opens
        self._fit()
        self._window("normal" if on else "minimized")
        if on:
            self.page.bring_to_front()
        else:
            self.page.on("filechooser", self._file)

    # ---- the person
    def tick(self) -> None:
        """Show the newest tab and do what the person did since the last time."""
        pages = self.ctx.pages
        if pages and (pages[-1] is not self.page):
            self.follow(pages[-1])
        if not pages:
            return
        self.view.url = self.page.url if self.page.url.startswith("http") else ""      # not "about:blank"
        self._seen()
        while self.view.todo:
            o = self.view.todo.popleft()
            if not self.view.can and o["k"] not in ALWAYS:
                continue                        # ApplyMate is typing: hands off
            self.last = time.monotonic()
            try:
                self.do(o)
            except Exception as e:              # never the message: it can hold what was typed
                log.warning("auto apply: hand", extra={"data": {"kind": str(o["k"])[:12], "err": type(e).__name__}})

    def _seen(self) -> None:
        """Never leave the person with nothing to look at: Chrome hides only behind an open ApplyMate screen."""
        if self.view.watchers:
            self.since = time.monotonic()
            if self.alone:
                self.alone = False
                self.open_chrome(False)
        elif self.view.can and not self.view.shown and time.monotonic() - self.since > 5:
            self.alone = True                   # they left the screen and are needed now
            self.open_chrome(True)

    def nap(self, page, ms: float) -> None:
        """Like page.wait_for_timeout, but the page stays usable meanwhile."""
        end = time.monotonic() + ms / 1000
        while True:
            self.tick()
            left = (end - time.monotonic()) * 1000
            if left <= 0:
                return
            page.wait_for_timeout(min(left, 10 if time.monotonic() - self.last < 5 else 40))

    def do(self, o: dict) -> None:
        k, page = o["k"], self.page
        if k == "size":
            self.size = tuple(int(min(max(float(o[a]), lo), hi)) for a, lo, hi in zip("wh", MIN, MAX))
            return self._fit()
        if k in ("chrome", "back"):
            self.alone = False
            return self.open_chrome(k == "chrome")
        if k == "text":
            return page.keyboard.type(str(o["t"])[:4])
        if k == "paste":
            return page.keyboard.insert_text(str(o["t"])[:5000])
        if k == "key":
            if KEYS.fullmatch(str(o["t"])):
                page.keyboard.press(str(o["t"]))
            return
        if k == "pick":
            menu, select = self.view.menu, self.select
            self.view.menu = self.select = None
            if menu and select and o.get("i") is not None:
                select.select_option(index=int(o["i"]))
            return
        x, y = _part(o["x"]) * self.view.width, _part(o["y"]) * self.view.height
        if k == "move":
            page.mouse.move(x, y)
        elif k == "wheel":
            page.mouse.move(x, y)
            page.mouse.wheel(max(-2000, min(2000, float(o.get("dx") or 0))), max(-2000, min(2000, float(o.get("dy") or 0))))
        elif k == "down":
            self.view.hint = ""
            self.view.menu = self.select = None
            self.skip_up = self._list(x, y)
            if not self.skip_up:
                page.mouse.move(x, y)
                page.mouse.down(click_count=max(1, min(3, int(o.get("c") or 1))))
        elif k == "up" and not self.skip_up:
            page.mouse.move(x, y)
            page.mouse.up(click_count=max(1, min(3, int(o.get("c") or 1))))

    def _list(self, x: float, y: float) -> bool:
        """Chrome draws the choices of a drop-down list outside the page, where the picture can't show them: ApplyMate draws them."""
        fr, left, top = self.page.main_frame, 0.0, 0.0
        for _ in range(5):
            try:
                e = fr.evaluate_handle(AT, [x - left, y - top]).as_element()
                r = e and e.evaluate(WHAT)
            except Exception:
                return False                    # the page is changing
            if not r:
                return False
            if r["tag"] in ("iframe", "frame"):
                fr, left, top = e.content_frame(), left + r["x"], top + r["y"]
                if not fr:
                    return False
                continue
            if not r["list"]:
                return False
            e.focus()                           # can scroll the page: measure after it
            r = e.evaluate(WHAT)
            w, h = self.view.width or 1, self.view.height or 1
            self.select = e
            self.view.menu = {"x": (left + r["x"]) / w, "y": (top + r["y"]) / h, "w": r["w"] / w, "h": r["h"] / h, "options": e.evaluate(OPTIONS)}
            return True
        return False

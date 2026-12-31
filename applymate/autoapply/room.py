"""The chat beside the Chrome window: what ApplyMate says, and what the person tells it to do."""
from __future__ import annotations

import re
import secrets

TAIL = r"( (it|now|here|please|there|auto ?apply|applying|the application|filling))*"
PAUSE = re.compile(rf"(please )?(stop|pause|wait|hold( on)?|don ?t (start|continue|submit|send)|not yet){TAIL}")
GO = re.compile(rf"(ok |okay |please |yes )?(continue|resume|go( on| ahead)?|start|carry on|done|ready|proceed|next){TAIL}")
END = re.compile(rf"(please )?(end|cancel|quit|close){TAIL}")
SEND = re.compile(rf"(ok |okay |please |yes )?(submit|send){TAIL}")


def on_screen(text: str) -> str:
    """The same message for a person who sees the page inside ApplyMate and not in a Chrome window."""
    text = re.sub(r"\b(on \S+) in the Chrome window\b", r"\1", text)
    text = re.sub(r"\bin the Chrome window\b", "on the page", text)
    return re.sub(r"\bin Chrome\b", "on the page", text)


class Room:
    def __init__(self, title: str, view=None):
        self.token, self.title, self.view = secrets.token_urlsafe(24), title, view
        self.parts: list = []                   # filled in so far: (group, question, answer)
        self.lines: list[dict] = []
        self.questions: list[dict] = []         # waiting for an answer: {q, options}
        self.order: str | None = None           # pause, continue or end, until the runner picks it up
        self.closed = False

    def words(self, text: str) -> str:
        return on_screen(text) if self.view else text

    def tell(self, text: str, who: str = "applymate") -> None:
        text = self.words(text) if who == "applymate" else text
        if text and not (self.lines and self.lines[-1] == {"who": who, "text": text}):
            self.lines.append({"who": who, "text": text})
            self.lines = self.lines[-200:]

    def take(self, *kinds: str) -> str | None:
        if self.order in kinds:
            got, self.order = self.order, None
            return got
        return None


def command(text: str) -> str | None:
    t = re.sub(r"[^a-z ]+", " ", text.lower().replace("'", " ").replace("’", " "))
    t = re.sub(r"\bdont\b", "don t", " ".join(t.split()))
    for name, rx in (("pause", PAUSE), ("continue", GO), ("end", END), ("submit", SEND)):
        if rx.fullmatch(t):
            return name
    return None

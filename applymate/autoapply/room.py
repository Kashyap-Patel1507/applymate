"""The chat beside the Chrome window: what ApplyMate says, and what the person tells it to do."""
from __future__ import annotations

import re
import secrets

TAIL = r"( (it|now|here|please|there|auto ?apply|applying|the application|filling))*"
PAUSE = re.compile(rf"(please )?(stop|pause|wait|hold( on)?|don ?t (start|continue|submit|send)|not yet){TAIL}")
GO = re.compile(rf"(ok |okay |please |yes )?(continue|resume|go( on| ahead)?|start|carry on|done|ready|proceed|next){TAIL}")
END = re.compile(rf"(please )?(end|cancel|quit|close){TAIL}")
SEND = re.compile(rf"(ok |okay |please |yes )?(submit|send){TAIL}")


class Room:
    def __init__(self, title: str):
        self.token, self.title = secrets.token_urlsafe(24), title
        self.lines: list[dict] = []
        self.questions: list[dict] = []         # waiting for an answer: {q, options}
        self.order: str | None = None           # pause, continue or end, until the runner picks it up
        self.closed = False

    def tell(self, text: str, who: str = "applymate") -> None:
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

"""Past jobs and schools: the person's own record is right, and whatever a form's resume reader wrote is checked against it."""
from __future__ import annotations

import re
from calendar import monthrange
from datetime import date

from ..util import norm

MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
FULL = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December")
PART = r"( (month|year|mm|yyyy|and|date))*"
START = re.compile(rf"(from|start|start(ing)? date|date started|from date|date from){PART}|(month|year) (started|from)")
END = re.compile(rf"(to|until|end|end(ing)? date|date ended|to date|date to){PART}|(month|year) (ended|to)")
ABOUT = re.compile(r"((role|job|work|position) )?(description|responsibilities|duties|summary|details|achievements|accomplishments)"
                   r"( (and|of) .{3,40})?|describe your (role|work|duties|responsibilities).{0,40}")
TITLE = re.compile(r"(job |position |role )?title|position|role")
COMPANY = re.compile(r"(company|employer|organi[sz]ation)( name)?")
PLACE = re.compile(r"(job |work |company )?location")


def month(text) -> tuple[int, int] | None:
    """(year, month) from "Sep 2024", "09/2024", "2024-09", "2024-09-01" or "09/01/2024"."""
    t = str(text or "").strip().lower()
    m = re.fullmatch(r"([a-z]{3})[a-z]*\.?,? (\d{4})", t)
    if m and m[1] in MONTHS:
        return int(m[2]), MONTHS.index(m[1]) + 1
    m = re.fullmatch(r"(\d{4})[-/](\d{1,2})(?:[-/]\d{1,2})?", t)
    y, n = (m[1], m[2]) if m else (None, None)
    if not m:
        m = re.fullmatch(r"(\d{1,2})[-/](?:\d{1,2}[-/])?(\d{4})", t)
        y, n = (m[2], m[1]) if m else (None, None)
    return (int(y), int(n)) if m and 1 <= int(n) <= 12 else None


def whole(text, hint: str = "") -> tuple[int, int, int | None] | None:
    """(year, month, day or None). `hint` is how the box wants it, which tells 03/05 (May 3) from 03/05 (March 5)."""
    t = re.sub(r"(\d)(st|nd|rd|th)\b", r"\1", str(text or "").strip().lower())
    m = re.fullmatch(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})(t.*)?", t)
    if m:
        y, n, d = int(m[1]), int(m[2]), int(m[3])
    elif m := re.fullmatch(r"(\d{1,2})[-/. ](\d{1,2})[-/. ](\d{4})", t):
        y, n, d = int(m[3]), int(m[1]), int(m[2])
        if re.match(r"\s*d", hint.lower()) or n > 12:
            n, d = d, n
    elif (m := re.fullmatch(r"(?:[a-z]{3,9},? )?([a-z]{3})[a-z]*\.? (\d{1,2}),? (\d{4})", t)) and m[1] in MONTHS:
        y, n, d = int(m[3]), MONTHS.index(m[1]) + 1, int(m[2])
    elif (m := re.fullmatch(r"(\d{1,2})[ -]([a-z]{3})[a-z]*\.?,?[ -](\d{4})", t)) and m[2] in MONTHS:
        y, n, d = int(m[3]), MONTHS.index(m[2]) + 1, int(m[1])
    else:
        got = month(t)
        return (*got, None) if got else None
    return (y, n, d) if 1 <= n <= 12 and 1 <= d <= 31 else None


def typed(when: tuple[int, int, int | None], hint: str) -> str | None:
    """The date in the format the box shows, such as DD/MM/YYYY; None when it shows none."""
    y, n, d = when
    m = re.search(r"(?i)\b(?:y{4}|m{1,4}|d{1,2})(?:[-/., ]+(?:y{4}|m{1,4}|d{1,2}))+\b", hint or "")
    if not m or "y" not in m[0].lower() or d is None and "d" in m[0].lower():
        return None
    words = {"yyyy": str(y), "mmmm": FULL[n - 1], "mmm": FULL[n - 1][:3], "mm": f"{n:02}", "m": str(n), "dd": f"{d or 1:02}", "d": str(d or 1)}
    return re.sub(r"(?i)y{4}|m{1,4}|d{1,2}", lambda x: words[x[0].lower()], m[0])


FINISH = re.compile(r"(expected |anticipated )?(graduation|completion)( date)?")


def day_for(when: tuple[int, int], label: str) -> int:
    """The profile knows only the month: something starts on its first day and ends on its last, but never after today
    when that month is this one."""
    y, n = when
    if not END.fullmatch(label) and not FINISH.fullmatch(label):
        return 1
    now = date.today()
    return now.day if (y, n) == (now.year, now.month) else monthrange(y, n)[1]


def like(when: tuple[int, int], sample: str, day: int = 1) -> str:
    """The date written the way the form writes it; `sample` is its current value or its placeholder."""
    y, n = when
    s = sample.strip().lower()
    if re.fullmatch(r"(\d{4}|yyyy)-(\d\d|mm)-(\d\d|dd)", s):
        return f"{y}-{n:02}-{day:02}"
    if re.fullmatch(r"(\d{4}|yyyy)-(\d\d|mm)", s):
        return f"{y}-{n:02}"
    if re.fullmatch(r"(\d{1,2}|mm)/(\d{1,2}|dd)/(\d{4}|yyyy)", s):
        return f"{n:02}/{day:02}/{y}"
    if re.match(r"[a-z]{3,9}\.? \d{4}$", s):
        return f"{MONTHS[n - 1].capitalize()} {y}"
    return f"{n:02}/{y}"


def span(e: dict) -> tuple[tuple | None, tuple | None, bool]:
    """(start, end, still there)."""
    end = str(e.get("end") or e.get("date") or "")
    now = bool(re.search(r"present|current|now", end, re.I))
    return month(e.get("start") or e.get("date")), None if now else month(end), now


def row_for(rows: list[dict], q: dict) -> dict | None:
    """The job on the record that this block of the form is about."""
    text = f" {norm(q.get('context', '') + ' ' + q['value'])} "
    has = lambda e, k: bool(norm(str(e.get(k) or ""))) and f" {norm(str(e[k]))} " in text
    same = [e for e in rows if has(e, "company")]
    if len(same) > 1:
        same = [e for e in same if has(e, "title")] or same
    if not same:
        same = [e for e in rows if has(e, "title")]
    return same[0] if len(same) == 1 else None


def part_of(q: dict, label: str, when: tuple[int, int], pick) -> str | None:
    """The date as this box wants it: the whole date, only the month or only the year, typed or from a menu."""
    y, n = when
    if q["options"] or q["kind"] in ("select", "menu", "combo"):
        for v in (str(y), MONTHS[n - 1], FULL[n - 1], f"{n:02}", str(n), like(when, "Sep 2024"), f"{FULL[n - 1]} {y}", like(when, "")):
            hit = next((o for o in q["options"] if o.strip().lower() == v.lower()), None)
            if hit:
                return hit
        return None
    if "year" in label and "month" not in label:
        return str(y)
    if "month" in label and "year" not in label or q.get("hint", "").strip().lower() == "mm":
        return f"{n:02}"
    if q.get("hint", "").strip().lower() == "yyyy":
        return str(y)
    sample = q["value"] or q.get("hint") or ("yyyy-mm-dd" if q["kind"] == "date" else "")          # a browser's own date box
    return typed((*when, day_for(when, label)), q.get("hint") or "") or like(when, sample, day_for(when, label))


def shorten(text: str, most: int) -> str:
    """Whole lines only."""
    if not most or len(text) <= most:
        return text
    out = ""
    for line in text.split("\n"):
        if len(out) + len(line) + 1 > most:
            break
        out += ("\n" if out else "") + line
    return out or text[:most].rsplit(" ", 1)[0]


def check(rows: list[dict], qs: list[dict], plain, texts: list[dict] | None = None, pick=None) -> tuple[dict[str, list[str]], set[str], list[str]]:
    """({question id: right value}, ids that need nothing more, what to tell the person).
    `texts`: the descriptions in the resume built for this job: {title, company, bullets}."""
    fix, settled, notes, seen = {}, set(), [], []
    jobs = [q for q in qs if q.get("history") and re.search(r"company|employer|title", f"{q['label']} {q.get('context', '')}", re.I)]
    for q in jobs:
        label, e = plain(q["label"]), row_for(rows, q)
        if COMPANY.fullmatch(label) and q["value"] and not e:
            notes.append(f"The form lists a job at {q['value']} that isn't in your profile. Please check it.")
        if not e:
            continue
        if e not in seen:
            seen.append(e)
        start, end, _now = span(e)
        name, old = e.get("company") or e.get("title"), q.get("text") or q["value"]
        if START.fullmatch(label) or END.fullmatch(label):
            when = start if START.fullmatch(label) else end
            if not when or q["kind"] not in ("text", "date", "number", "select", "menu", "combo"):
                continue
            want = part_of(q, label, when, pick)
            if not want:
                continue
            got = whole(old, q.get("hint") or "")
            early = got and got[:2] == when and got[2] and END.fullmatch(label) and got[2] != day_for(when, label)      # the 1st, for an end date
            if old and not early and (got and got[:2] == when or month(old) == when or norm(old) == norm(want) or old.isdigit() and want.isdigit() and int(old) == int(want)):
                settled.add(q["id"])
                continue
        elif ABOUT.fullmatch(label) and q["kind"] in ("long", "text"):
            mine = next((t for t in texts or [] if norm(t["company"]) == norm(str(e.get("company") or "")) and norm(t["title"]) == norm(str(e.get("title") or ""))), None)
            want = mine["bullets"] if mine else "\n".join(f"• {b}" for b in e.get("bullets") or [])
            want = shorten(want.strip(), q.get("max") or 0)
            if not want:
                continue
            if norm(want) == norm(old):
                settled.add(q["id"])
                continue
            fix[q["id"]] = [want]
            notes.append(f"Wrote the description for {name} from the resume built for this job.")
            continue
        elif q["kind"] == "text":
            key = "title" if TITLE.fullmatch(label) else "company" if COMPANY.fullmatch(label) else "city" if PLACE.fullmatch(label) else None
            want = str(e.get(key) or "").strip() if key else ""
            if not want:
                continue
            a, b = set(norm(old).split()), set(norm(want).split())
            if a and (a <= b or b <= a):
                settled.add(q["id"])
                continue
        else:
            continue
        fix[q["id"]] = [want]
        if old:
            notes.append(f"Fixed {name}: {plain(q['label'])} was {old}, your profile says {want}.")
    if seen:
        notes += [f"The form doesn't list your job at {e['company']}. Press Pause if you want to add it."
                  for e in rows if e not in seen and e.get("company")]
    return fix, settled, notes

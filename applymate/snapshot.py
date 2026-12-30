"""Daily static HTML snapshot per profile: data/snapshots/<profile>/<YYYY-MM-DD>.html (+ latest.html).

Self-contained (inline CSS, no scripts), so it can be opened from disk or attached somewhere
private. It contains the person's matches and tracker, so it lives under data/ (git-ignored).
"""
from __future__ import annotations

import json
from datetime import date
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape

from .config import Settings, load_fields
from .db import DB
from .notify import _run_state, _set_state
from .profiles import list_profiles, load_profile
from .search import default_list, SearchParams
from .store import format_pay
from .tracker import STATUSES, closing_soon, stats

WEB = Path(__file__).parent / "web"


def export_snapshots(settings: Settings, db: DB, profile_ids: list[str] | None = None,
                     force: bool = False) -> list[Path]:
    env = Environment(loader=FileSystemLoader(str(WEB / "templates")), autoescape=select_autoescape(["html"]))
    env.filters["money"] = lambda j: j.get("pay_text") or format_pay(j.get("pay_min"), j.get("pay_max"), j.get("pay_period"), j.get("pay_currency"))
    env.filters["fromjson"] = lambda v: json.loads(v) if isinstance(v, str) and v else (v or [])
    tpl = env.get_template("snapshot.html")
    css = (WEB / "static" / "app.css").read_text(encoding="utf-8")
    fields = load_fields(settings)
    profiles = [load_profile(settings, p) for p in profile_ids] if profile_ids else list_profiles(settings)
    out = []
    today = date.today().isoformat()
    for p in profiles:
        state = _run_state(db, p.id)
        if not force and (state.get("last_snapshot_at") or "")[:10] == today:
            continue
        rows = default_list(db, p, SearchParams(limit=150))
        flagged = default_list(db, p, SearchParams(limit=50), flagged=True)
        html = tpl.render(p=p, rows=rows, flagged=flagged, closing=closing_soon(db, p.id, 7),
                          by_status=stats(db, p.id)["by_status"], STATUSES=STATUSES, FIELDS=fields,
                          css=css, today=today)
        d = settings.data_dir / "snapshots" / p.id
        d.mkdir(parents=True, exist_ok=True)
        f = d / f"{today}.html"
        f.write_text(html, encoding="utf-8")
        (d / "latest.html").write_text(html, encoding="utf-8")
        _set_state(db, p.id, "last_snapshot_at")
        out.append(f)
    return out

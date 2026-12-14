"""Build companies.yaml from scripts/seed_companies.txt.

For every seed company: run auto-discovery on its careers page (follows a few same-site career
links), add any recalled boards from scripts/recalled_boards.yaml, and verify EVERY board with
one live request. Unverifiable boards are kept with verified: false; nothing is invented.

Usage:  python scripts/build_companies.py [--only NAME] [--workers 12] [--no-cache]
"""
from __future__ import annotations

import argparse
import json
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from applymate.adapters import FetchContext  # noqa: E402
from applymate.config import dump_yaml, load_settings, load_yaml  # noqa: E402
from applymate.discovery import discover, verify_board  # noqa: E402
from applymate.http import HttpClient  # noqa: E402
from applymate.logging_setup import setup_logging  # noqa: E402
from applymate.util import now_iso, slugify  # noqa: E402


def parse_seed(path: Path) -> list[dict]:
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        name, sectors, regions, prio, url = [p.strip() for p in line.split("|")]
        out.append({"name": name, "key": slugify(name), "sectors": sectors.split(","),
                    "regions": regions.split(","), "priority": int(prio), "careers_url": url})
    return out


def build_one(seed: dict, recalled: list[dict], http: HttpClient, settings) -> dict:
    found = discover(seed["careers_url"], http, settings, follow=5, verify=True, name=seed["name"])
    boards = []
    for b in found["boards"]:
        b["source"] = "discovered"
        boards.append(b)
    ctx = FetchContext(http=http, settings=settings)
    company = {"name": seed["name"], "key": seed["key"]}
    for rb in recalled:
        same = [b for b in boards if b.get("ats") == rb["ats"] and
                all(str(b.get(k, "")).lower() == str(v).lower() for k, v in rb.items() if k != "kind")]
        if same:
            continue
        rb = dict(rb)
        ok, note = verify_board(ctx, company, rb)
        rb.update({"source": "recalled", "verified": ok, "verified_note": note,
                   "verified_at": now_iso() if ok else None})
        boards.append(rb)
    entry = {**seed, "boards": boards, "verified": any(b.get("verified") for b in boards)}
    if found.get("notes"):
        entry["discovery_notes"] = found["notes"][:3]
    return entry


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only")
    ap.add_argument("--workers", type=int, default=12)
    ap.add_argument("--no-cache", action="store_true")
    ap.add_argument("--reverify", action="store_true",
                    help="only re-check boards in companies.yaml that are verified: false")
    a = ap.parse_args()
    if a.reverify:
        return reverify(a.workers)
    settings = load_settings(ROOT)
    setup_logging(settings.logs_dir, console=False)
    http = HttpClient.from_settings(settings)
    seeds = parse_seed(ROOT / "scripts" / "seed_companies.txt")
    recalled = load_yaml(ROOT / "scripts" / "recalled_boards.yaml") or {}
    cache_path = settings.data_dir / "build_companies_cache.json"
    cache = {} if a.no_cache or not cache_path.exists() else json.loads(cache_path.read_text())
    todo = [s for s in seeds if (not a.only or s["name"] == a.only) and s["name"] not in cache]
    print(f"{len(seeds)} seeds, {len(todo)} to process", flush=True)
    with ThreadPoolExecutor(max_workers=a.workers) as ex:
        futs = {ex.submit(build_one, s, recalled.get(s["name"], []), http, settings): s for s in todo}
        for i, f in enumerate(as_completed(futs), 1):
            s = futs[f]
            try:
                cache[s["name"]] = f.result()
            except Exception as e:  # keep going; record the failure
                cache[s["name"]] = {**s, "boards": [], "verified": False,
                                    "discovery_notes": [f"{type(e).__name__}: {e}"[:200]]}
            e = cache[s["name"]]
            print(f"[{i}/{len(todo)}] {s['name']}: " + ", ".join(
                f"{b['ats']}{'✓' if b.get('verified') else '✗'}" for b in e["boards"]) or "-", flush=True)
            if i % 10 == 0:
                cache_path.write_text(json.dumps(cache))
    cache_path.write_text(json.dumps(cache))
    companies = [cache[s["name"]] for s in seeds if s["name"] in cache]
    companies.sort(key=lambda c: (c["priority"], c["name"].lower()))
    nb = sum(len(c["boards"]) for c in companies)
    nv = sum(1 for c in companies for b in c["boards"] if b.get("verified"))
    header = {
        "generated_at": now_iso(),
        "summary": {"companies": len(companies), "boards": nb, "verified_boards": nv,
                    "companies_verified": sum(1 for c in companies if c["verified"])},
        "companies": companies,
    }
    dump_yaml(header, ROOT / "companies.yaml")
    print(json.dumps(header["summary"]))


def reverify(workers: int) -> None:
    settings = load_settings(ROOT)
    setup_logging(settings.logs_dir, console=False)
    http = HttpClient.from_settings(settings)
    data = load_yaml(ROOT / "companies.yaml")
    ctx = FetchContext(http=http, settings=settings)
    todo = [(c, b) for c in data["companies"] for b in c["boards"] if not b.get("verified")]
    print(f"re-verifying {len(todo)} boards", flush=True)

    def one(cb):
        c, b = cb
        ok, note = verify_board(ctx, c, b)
        b.update({"verified": ok, "verified_note": note, "verified_at": now_iso() if ok else None})
        return c["name"], b["ats"], ok, note

    with ThreadPoolExecutor(max_workers=workers) as ex:
        for name, ats, ok, note in ex.map(one, todo):
            print(f"{name} {ats} {'OK' if ok else 'FAIL'} {note[:90]}", flush=True)
    for c in data["companies"]:
        c["verified"] = any(b.get("verified") for b in c["boards"])
    cs = data["companies"]
    data["summary"] = {"companies": len(cs), "boards": sum(len(c["boards"]) for c in cs),
                       "verified_boards": sum(1 for c in cs for b in c["boards"] if b.get("verified")),
                       "companies_verified": sum(1 for c in cs if c["verified"])}
    data["generated_at"] = now_iso()
    dump_yaml(data, ROOT / "companies.yaml")
    print(data["summary"])


if __name__ == "__main__":
    main()

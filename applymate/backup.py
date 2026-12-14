"""Backups: a consistent copy of the SQLite database (sqlite3 online-backup API, safe while the
server and fetcher are running) plus users.yaml and profiles/, packed into one .tar.gz."""
from __future__ import annotations

import sqlite3
import tarfile
import tempfile
import time
from pathlib import Path

from .config import Settings


def make_backup(settings: Settings, dest: Path | None = None, keep: int = 14) -> Path:
    dest = dest or settings.data_dir / "backups"
    dest.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    out = dest / f"applymate-{stamp}.tar.gz"
    with tempfile.TemporaryDirectory() as tmp:
        snap = Path(tmp) / "applymate.db"
        src = sqlite3.connect(settings.db_path)
        dst = sqlite3.connect(snap)
        with dst:
            src.backup(dst)
        src.close(); dst.close()
        with tarfile.open(out, "w:gz") as tar:
            tar.add(snap, arcname="data/applymate.db")
            users = settings.state_root / "users.yaml"
            if users.exists():
                tar.add(users, arcname="users.yaml")
            if settings.profiles_dir.exists():
                tar.add(settings.profiles_dir, arcname="profiles")
            uploads = settings.data_dir / "uploads"
            if uploads.exists():
                tar.add(uploads, arcname="data/uploads")
            secret = settings.data_dir / "session_secret"
            if secret.exists():
                tar.add(secret, arcname="data/session_secret")
    out.chmod(0o600)
    old = sorted(dest.glob("applymate-*.tar.gz"))
    for p in old[:-keep] if keep > 0 else []:
        p.unlink(missing_ok=True)
    return out

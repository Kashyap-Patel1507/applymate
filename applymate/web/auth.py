"""Dashboard accounts. Anyone can browse the public job board; a login is needed for a profile.

Each account opens only its own profile(s). users.yaml (git-ignored) stores, per username, a salted PBKDF2-SHA256 hash and the profile ids
that login may open. A login can never open another person's profile, tracker or documents:
every /p/<profile_id>/... route checks `can_access` before touching data.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets

from ..config import Settings, dump_yaml, load_yaml
from ..profiles import validate_profile_id

ITERATIONS = 600_000


def users_path(settings: Settings):
    return settings.state_root / "users.yaml"


def hash_password(password: str, salt: bytes | None = None, iterations: int = ITERATIONS) -> str:
    salt = salt or os.urandom(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return f"pbkdf2_sha256${iterations}${base64.b64encode(salt).decode()}${base64.b64encode(dk).decode()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, it, salt_b64, dk_b64 = stored.split("$")
        if algo != "pbkdf2_sha256":
            return False
        dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), base64.b64decode(salt_b64), int(it))
        return hmac.compare_digest(dk, base64.b64decode(dk_b64))
    except (ValueError, TypeError):
        return False


def load_users(settings: Settings) -> dict:
    return load_yaml(users_path(settings)) or {}


def add_user(settings: Settings, username: str, password: str, profile_ids: list[str]) -> None:
    if not username or not username.replace("-", "").replace("_", "").isalnum():
        raise ValueError("username may contain letters, digits, - and _ only")
    if len(password) < 10:
        raise ValueError("password must be at least 10 characters")
    users = load_users(settings)
    users[username] = {"password": hash_password(password),
                       "profiles": [validate_profile_id(p) for p in profile_ids]}
    dump_yaml(users, users_path(settings))
    try:
        os.chmod(users_path(settings), 0o600)
    except OSError:
        pass


_DUMMY = hash_password("not-a-real-password", b"0" * 16, 1000)


def authenticate(settings: Settings, username: str, password: str) -> dict | None:
    u = load_users(settings).get(username or "")
    if not u:
        verify_password(password or "", _DUMMY)  # similar timing for unknown users
        return None
    return u if verify_password(password or "", u.get("password", "")) else None


def allowed_profiles(settings: Settings, username: str | None) -> list[str]:
    """Profile ids this login may open. No login: none."""
    if not username:
        return []
    return list((load_users(settings).get(username) or {}).get("profiles") or [])


def user_exists(settings: Settings, username: str) -> bool:
    return username in load_users(settings)


def can_access(settings: Settings, username: str | None, profile_id: str) -> bool:
    return profile_id in allowed_profiles(settings, username)


def secret_key(settings: Settings) -> str:
    """Session-signing key: APPLYMATE_SECRET_KEY, else (local mode) a random key kept in data/ so
    logins survive a server restart."""
    key = os.environ.get("APPLYMATE_SECRET_KEY")
    if key:
        return key
    if settings.get("dashboard", "require_login", default=False):
        raise RuntimeError("APPLYMATE_SECRET_KEY must be set when dashboard.require_login is true")
    path = settings.data_dir / "session_secret"
    try:
        if path.exists():
            saved = path.read_text(encoding="utf-8").strip()
            if len(saved) >= 32:
                return saved
        path.parent.mkdir(parents=True, exist_ok=True)
        key = secrets.token_urlsafe(48)
        path.write_text(key, encoding="utf-8")
        os.chmod(path, 0o600)
        return key
    except OSError:
        return secrets.token_urlsafe(48)  # read-only disk: sessions last until restart

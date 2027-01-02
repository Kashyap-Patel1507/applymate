"""Configuration loading (config.yaml, fields.yaml, companies.yaml) and project paths."""
from __future__ import annotations

import copy
import os
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

try:  # optional .env support; secrets are only ever read from the environment
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover
    load_dotenv = None


def find_root(start: Path | None = None) -> Path:
    """Project root = APPLYMATE_HOME, else nearest parent containing config.yaml, else cwd."""
    env = os.environ.get("APPLYMATE_HOME")
    if env:
        return Path(env).expanduser().resolve()
    p = (start or Path.cwd()).resolve()
    for cand in [p, *p.parents]:
        if (cand / "config.yaml").exists():
            return cand
    pkg_root = Path(__file__).resolve().parent.parent
    if (pkg_root / "config.yaml").exists():
        return pkg_root
    return p


DEFAULTS: dict[str, Any] = {
    "paths": {"data_dir": "data", "profiles_dir": "profiles", "logs_dir": "logs",
              "templates_dir": "templates", "prompts_dir": "prompts"},
    "http": {"user_agent": "Mozilla/5.0 (compatible; ApplyMate/0.1; job-search tool)",
             "min_interval_seconds": 1.0, "timeout_seconds": 30, "max_retries": 4,
             "backoff_base_seconds": 2.0, "max_retry_after_seconds": 120,
             "respect_robots": True, "robots_cache_hours": 24, "max_workers": 6},
    "fetch": {"countries": "profiles", "fetch_details_for_new_only": True,
              "workday": {"page_size": 20, "max_full_board": 2500, "max_keyword_results": 400},
              "oracle": {"page_size": 25, "max_pages": 60},
              "html": {"max_detail_pages": 200},
              "needs_fixing_after_failures": 3},
    "aggregators": {"jobbank": {"enabled": False}, "indeed": {"enabled": False},
                    "linkedin": {"enabled": False}},
    "sources": {},
    "scoring": {"weights": {"title": 25, "skills": 25, "field": 12, "job_type": 10,
                            "seniority": 10, "licences": 8, "location": 6, "pay": 4},
                "flag_penalty": 15, "instant_alert_score": 80},
    "tailoring": {"model": "claude-opus-5-5", "effort": "medium", "min_coverage": 70,
                  "use_llm": True},
    "dashboard": {"host": "127.0.0.1", "port": 8000, "require_login": False,
                  "snapshot_daily": True, "allow_signup": None, "https_cookies": False},
    "notifications": {"enabled": True, "default_channels": ["email"],
                      "deadline_reminder_days": [3, 1]},
    "logging": {"level": "INFO", "max_bytes": 5_000_000, "backups": 5},
}


def _deep_merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


class _Loader(yaml.SafeLoader):
    """SafeLoader where only true/false are booleans. YAML 1.1 would turn `province: ON`
    (Ontario), `NO`, `yes`, `off` into booleans."""


_Loader.yaml_implicit_resolvers = {k: [(tag, rx) for tag, rx in v if tag != "tag:yaml.org,2002:bool"]
                                   for k, v in yaml.SafeLoader.yaml_implicit_resolvers.items()}
_Loader.add_implicit_resolver("tag:yaml.org,2002:bool", re.compile(r"^(?:true|True|TRUE|false|False|FALSE)$"),
                              list("tTfF"))


def yaml_loads(text: str) -> Any:
    return yaml.load(text, Loader=_Loader)


def load_yaml(path: Path) -> Any:
    if not path.exists():
        return None
    with open(path, "r", encoding="utf-8") as fh:
        return yaml.load(fh, Loader=_Loader)


def dump_yaml(data: Any, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        yaml.safe_dump(data, fh, sort_keys=False, allow_unicode=True, width=120)
    tmp.replace(path)


@dataclass
class Settings:
    root: Path
    raw: dict = field(default_factory=dict)

    def __getitem__(self, key: str) -> Any:
        return self.raw[key]

    def get(self, *keys: str, default: Any = None) -> Any:
        cur: Any = self.raw
        for k in keys:
            if not isinstance(cur, dict) or k not in cur:
                return default
            cur = cur[k]
        return cur

    @property
    def state_root(self) -> Path:
        """Where users.yaml lives: APPLYMATE_STATE_DIR on a server, else the project folder."""
        st = (self.raw.get("paths") or {}).get("state_dir")
        return Path(st) if st else self.root

    def path(self, key: str) -> Path:
        p = Path(self.raw["paths"][key])
        return p if p.is_absolute() else self.root / p

    @property
    def data_dir(self) -> Path:
        return self.path("data_dir")

    @property
    def profiles_dir(self) -> Path:
        return self.path("profiles_dir")

    @property
    def logs_dir(self) -> Path:
        return self.path("logs_dir")

    @property
    def templates_dir(self) -> Path:
        return self.path("templates_dir")

    @property
    def prompts_dir(self) -> Path:
        return self.path("prompts_dir")

    @property
    def db_path(self) -> Path:
        return self.data_dir / "applymate.db"

    @property
    def jd_dir(self) -> Path:
        return self.data_dir / "jd"

    @property
    def companies_path(self) -> Path:
        return self.root / "companies.yaml"

    @property
    def fields_path(self) -> Path:
        return self.root / "fields.yaml"

    def source_enabled(self, ats: str) -> bool:
        return bool(self.raw.get("sources", {}).get(ats, True))


def load_settings(root: Path | None = None) -> Settings:
    root = root or find_root()
    if load_dotenv is not None and (root / ".env").exists():
        load_dotenv(root / ".env", override=False)
    user = load_yaml(root / "config.yaml") or {}
    return Settings(root=root, raw=apply_env_overrides(_deep_merge(DEFAULTS, user)))


def _truthy(v: str | None) -> bool | None:
    return None if v is None or v == "" else v.strip().lower() in ("1", "true", "yes", "on")


def apply_env_overrides(raw: dict) -> dict:
    """Server settings that come from the environment (a container sets these; local use doesn't):
      APPLYMATE_STATE_DIR     where data/, profiles/, logs/ and users.yaml live (a persistent volume)
      APPLYMATE_HOSTED=1      public server: login required, listen on all interfaces, HTTPS-only cookies
      APPLYMATE_ALLOW_SIGNUP  open (1) or close (0) self sign-up
      APPLYMATE_PORT          port to listen on"""
    state = os.environ.get("APPLYMATE_STATE_DIR")
    if state:
        st = Path(state).expanduser()
        raw["paths"] = {**raw.get("paths", {}), "state_dir": str(st), "data_dir": str(st / "data"),
                        "profiles_dir": str(st / "profiles"), "logs_dir": str(st / "logs")}
    d = raw.setdefault("dashboard", {})
    if _truthy(os.environ.get("APPLYMATE_HOSTED")):
        d.update(require_login=True, host="0.0.0.0", https_cookies=True)
    signup = _truthy(os.environ.get("APPLYMATE_ALLOW_SIGNUP"))
    if signup is not None:
        d["allow_signup"] = signup
    if os.environ.get("APPLYMATE_PORT", "").isdigit():
        d["port"] = int(os.environ["APPLYMATE_PORT"])
    return raw


@lru_cache(maxsize=8)
def _fields_cached(path_str: str, mtime: float) -> dict:
    data = load_yaml(Path(path_str)) or {}
    return data.get("fields", {})


def load_fields(settings: Settings) -> dict[str, dict]:
    p = settings.fields_path
    if not p.exists():
        return {"other": {"label": "Other", "layout": "professional", "title": [], "body": []}}
    return _fields_cached(str(p), p.stat().st_mtime)


# Fields that were split up later. Profiles and saved searches from before still name them.
SPLIT_FIELDS = {
    "engineering": ("mechanical-engineering", "electrical-engineering", "civil-engineering", "chemical-engineering",
                    "aerospace-aviation", "general-engineering"),
    "banking-insurance": ("banking", "investments-capital-markets", "insurance"),
}


def current_fields(ids) -> list[str]:
    return list(dict.fromkeys(x for f in ids or [] for x in SPLIT_FIELDS.get(f, (f,))))


def load_companies(settings: Settings) -> list[dict]:
    data = load_yaml(settings.companies_path) or {}
    return data.get("companies", []) if isinstance(data, dict) else []


def save_companies(settings: Settings, companies: list[dict]) -> None:
    existing = load_yaml(settings.companies_path) or {}
    header = {k: v for k, v in existing.items() if k != "companies"} if isinstance(existing, dict) else {}
    header["companies"] = companies
    dump_yaml(header, settings.companies_path)

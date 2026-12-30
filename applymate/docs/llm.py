"""Claude writes the tailored content (optional). Prompts live in prompts/*.md so they can be edited.

Two ways to reach Claude, tried in this order:
* ANTHROPIC_API_KEY: the Claude API.
* Claude Code signed in on this computer (`tailoring.claude_code` in config.yaml). Only on a private,
  local install: a shared server must not spend its owner's plan. It runs with no tools, no
  connectors and no settings, in an empty folder, because job postings are untrusted text.

Claude only proposes. docs/kit.py checks every line against the candidate's record before use.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

import yaml

from ..logging_setup import get_logger

log = get_logger("llm")

_LINES = {"type": "array", "items": {"type": "string"}}


def _entries(*keys: str) -> dict:
    """Rows of texts; the last key holds a list of lines."""
    return {"type": "array", "items": {
        "type": "object", "properties": {**{k: {"type": "string"} for k in keys[:-1]}, keys[-1]: _LINES},
        "required": list(keys), "additionalProperties": False}}


SCHEMA = {
    "type": "object",
    "properties": {"summary": {"type": "string"}, "skills": _entries("group", "items"),
                   "experience": _entries("id", "focus", "bullets"),
                   "projects": _entries("id", "bullets"), "cover_letter": _LINES, "gaps": _LINES, "keywords": _LINES},
    "required": ["summary", "skills", "experience", "projects", "cover_letter", "gaps", "keywords"],
    "additionalProperties": False,
}


class LLMUnavailable(Exception):
    pass


def backend(settings=None) -> str | None:
    """'api', 'claude-code' or None."""
    if os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"):
        return "api"
    if settings is None or os.environ.get("APPLYMATE_NO_CLAUDE_CODE") or os.environ.get("APPLYMATE_HOSTED"):
        return None
    if settings.get("dashboard", "require_login", default=False) or \
            not settings.get("tailoring", "claude_code", default=False):
        return None
    return "claude-code" if shutil.which("claude") else None


def master_with_ids(master: dict) -> str:
    """Render the master resume as YAML with stable ids on items and bullets."""
    m = json.loads(json.dumps(master, default=str))
    for key, letter in (("experience", "e"), ("projects", "p"), ("volunteer", "v")):
        for i, e in enumerate(m.get(key) or []):
            e["id"] = f"{letter}{i}"
            e["bullets"] = [f"[{letter}{i}.{j}] {b}" for j, b in enumerate(e.get("bullets") or [])]
            for k in ("source", "added_from", "rank"):
                e.pop(k, None)
    for k in ("contact", "imported_text"):      # contact details are not needed by the model
        m.pop(k, None)
    return yaml.safe_dump(m, sort_keys=False, allow_unicode=True)


def build_prompt(prompts_dir: Path, **kw) -> tuple[str, str]:
    system = (prompts_dir / "system.md").read_text(encoding="utf-8")
    template = (prompts_dir / "tailor.md").read_text(encoding="utf-8")
    safe = {k: (v if v not in (None, "") else "(none)") for k, v in kw.items()}
    return system, template.format(**safe)


def call_claude(system: str, user: str, model: str = "claude-opus-5-5", effort: str = "medium",
                settings=None, schema: dict | None = None) -> dict:
    schema = schema or SCHEMA
    way = backend(settings)
    if way == "api":
        return _call_api(system, user, model, effort, schema)
    if way == "claude-code":
        return _call_claude_code(system, user, model, effort, schema)
    raise LLMUnavailable("Claude is not set up")


def _call_claude_code(system: str, user: str, model: str, effort: str, schema: dict, timeout: int = 300) -> dict:
    # variables of an enclosing Claude Code session must not leak into this one
    env = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE", "ANTHROPIC"))}
    cmd = [shutil.which("claude") or "claude", "-p", "--output-format", "json", "--model", model, "--effort", effort,
           "--tools", "", "--strict-mcp-config", "--setting-sources", "", "--no-session-persistence",
           "--system-prompt", system, "--json-schema", json.dumps(schema)]
    with tempfile.TemporaryDirectory(prefix="applymate-") as empty:
        try:
            r = subprocess.run(cmd, input=user, capture_output=True, text=True, timeout=timeout, cwd=empty, env=env)
        except subprocess.TimeoutExpired as e:
            raise LLMUnavailable("Claude took too long to answer") from e
        except OSError as e:
            raise LLMUnavailable(f"Claude Code could not start: {e}") from e
    try:
        out = json.loads(r.stdout)
    except ValueError as e:
        raise LLMUnavailable(f"Claude Code failed: {(r.stderr or r.stdout).strip()[:200]}") from e
    if out.get("is_error") or r.returncode:
        raise LLMUnavailable(f"Claude Code: {str(out.get('result') or out.get('subtype'))[:200]}")
    plan = out.get("structured_output")
    if not isinstance(plan, dict):
        plan = _parse(str(out.get("result") or ""))
    return plan


def _parse(text: str) -> dict:
    try:
        plan = json.loads(text)
    except ValueError as e:
        raise LLMUnavailable(f"Claude returned invalid JSON: {e}") from e
    if not isinstance(plan, dict):
        raise LLMUnavailable("Claude returned an unexpected answer")
    return plan


def _call_api(system: str, user: str, model: str, effort: str, schema: dict) -> dict:
    try:
        import anthropic
    except ImportError as e:  # pragma: no cover
        raise LLMUnavailable("anthropic package not installed") from e
    client = anthropic.Anthropic()
    try:
        # Streaming (long job description + resume input, large max_tokens) avoids request
        # timeouts; get_final_message() returns the complete response. Server-side refusal fallback:
        # if a safety classifier declines, the API retries on a fallback model inside the same call.
        with client.beta.messages.stream(
            model=model,
            max_tokens=16000,
            system=system,
            messages=[{"role": "user", "content": user}],
            thinking={"type": "adaptive"},
            output_config={"effort": effort, "format": {"type": "json_schema", "schema": schema}},
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
        ) as stream:
            resp = stream.get_final_message()
    except anthropic.AuthenticationError as e:
        raise LLMUnavailable(f"Claude API authentication failed: {e}") from e
    except anthropic.RateLimitError as e:
        raise LLMUnavailable(f"Claude API rate limited: {e}") from e
    except anthropic.APIStatusError as e:
        raise LLMUnavailable(f"Claude API error {e.status_code}: {e}") from e
    except anthropic.APIConnectionError as e:
        raise LLMUnavailable(f"Claude API unreachable: {e}") from e
    if resp.stop_reason == "refusal":
        raise LLMUnavailable("Claude declined this request")
    if resp.stop_reason == "max_tokens":
        raise LLMUnavailable("Claude response was cut off (max_tokens)")
    return _parse(next((b.text for b in resp.content if getattr(b, "type", "") == "text"), ""))

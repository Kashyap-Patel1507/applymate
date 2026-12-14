"""Claude API tailoring (optional). Prompts live in prompts/*.md so they can be edited.

The model only proposes: a headline, a summary, bullet choices/rewrites (by id), project order,
skill order and a cover letter. Every proposal is validated against the master resume by
docs/honesty.py before use; anything unsupported is discarded.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import yaml

from ..logging_setup import get_logger

log = get_logger("llm")

SCHEMA = {
    "type": "object",
    "properties": {
        "headline": {"type": "string"},
        "summary": {"type": "string"},
        "skills_order": {"type": "array", "items": {"type": "string"}},
        "bullets": {"type": "array", "items": {
            "type": "object",
            "properties": {"id": {"type": "string"}, "text": {"type": "string"}},
            "required": ["id", "text"], "additionalProperties": False}},
        "projects": {"type": "array", "items": {"type": "string"}},
        "cover_letter": {"type": "array", "items": {"type": "string"}},
        "gaps": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["headline", "summary", "skills_order", "bullets", "projects", "cover_letter", "gaps"],
    "additionalProperties": False,
}


class LLMUnavailable(Exception):
    pass


def available() -> bool:
    return bool(os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"))


def master_with_ids(master: dict) -> str:
    """Render the master resume as YAML with stable ids on items and bullets."""
    m = json.loads(json.dumps(master, default=str))
    for i, e in enumerate(m.get("experience") or []):
        e["id"] = f"e{i}"
        e["bullets"] = [f"[e{i}.{j}] {b}" for j, b in enumerate(e.get("bullets") or [])]
    for i, p in enumerate(m.get("projects") or []):
        p["id"] = f"p{i}"
        p["bullets"] = [f"[p{i}.{j}] {b}" for j, b in enumerate(p.get("bullets") or [])]
    for i, v in enumerate(m.get("volunteer") or []):
        v["bullets"] = [f"[v{i}.{j}] {b}" for j, b in enumerate(v.get("bullets") or [])]
    m.pop("contact", None)  # contact details are not needed by the model
    return yaml.safe_dump(m, sort_keys=False, allow_unicode=True)


def build_prompt(prompts_dir: Path, **kw) -> tuple[str, str]:
    system = (prompts_dir / "system.md").read_text(encoding="utf-8")
    template = (prompts_dir / "tailor.md").read_text(encoding="utf-8")
    safe = {k: (v if v not in (None, "") else "(none)") for k, v in kw.items()}
    return system, template.format(**safe)


def call_claude(system: str, user: str, model: str = "claude-opus-5-5", effort: str = "medium") -> dict:
    if not available():
        raise LLMUnavailable("ANTHROPIC_API_KEY is not set")
    try:
        import anthropic
    except ImportError as e:  # pragma: no cover
        raise LLMUnavailable("anthropic package not installed") from e
    client = anthropic.Anthropic()
    try:
        # Streaming (long job description + resume input, large max_tokens) avoids request
        # timeouts; get_final_message() returns the complete response. Adaptive thinking lets the
        # model reason about which real bullets fit the posting. Server-side refusal fallback is
        # enabled by default: if a safety classifier declines, the API retries on a fallback
        # model inside the same call.
        with client.beta.messages.stream(
            model=model,
            max_tokens=16000,
            system=system,
            messages=[{"role": "user", "content": user}],
            thinking={"type": "adaptive"},
            output_config={"effort": effort, "format": {"type": "json_schema", "schema": SCHEMA}},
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
    text = next((b.text for b in resp.content if getattr(b, "type", "") == "text"), "")
    try:
        return json.loads(text)
    except ValueError as e:
        raise LLMUnavailable(f"Claude returned invalid JSON: {e}") from e

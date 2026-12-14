"""Job copilot: short, grounded answers about one posting for one profile, via the Claude API.

The model sees the posting, the candidate's master resume (contact details removed) and the
match result. It is told to use only those facts, so it can't invent experience.
"""
from __future__ import annotations

import json

import yaml

from .logging_setup import get_logger

log = get_logger("copilot")

MAX_TURNS = 12          # earlier turns kept from the browser-side history
MAX_CHARS = 4000        # per message, from the browser

SYSTEM = """You are ApplyMate's job copilot. You help one job seeker decide on and apply to one specific job posting.

You are given the posting, the candidate's master resume and the app's match analysis. Use only those facts.
Never invent experience, skills, employers, numbers or credentials the resume doesn't show; if something is
missing, say so plainly and suggest how the candidate could address it honestly.

Answer in plain text (short paragraphs or "- " bullet lines, no markdown headings or tables). Keep it under
about 180 words unless the person asks for something longer, like a full message or letter. When you write a
message for them to send (to a recruiter, referral, follow-up), write it ready to paste and sign it with the
candidate's first name."""


NO_CREDS = ("The copilot needs Claude credentials. Run `ant auth login` (or set ANTHROPIC_API_KEY) "
            "in your terminal, then restart `applymate serve`.")


class CopilotError(Exception):
    pass


def _context(job: dict, jd_text: str, master: dict, match: dict) -> str:
    m = json.loads(json.dumps(master, default=str))
    m.pop("contact", None)
    m.pop("imported_text", None)
    resume = yaml.safe_dump(m, sort_keys=False, allow_unicode=True)
    facts = {k: job.get(k) for k in ("title", "company", "city", "province", "work_mode", "job_type",
                                      "seniority", "pay_text", "deadline", "posted_at")}
    return (f"<posting>\n{json.dumps(facts, ensure_ascii=False)}\n\n{jd_text}\n</posting>\n\n"
            f"<candidate_resume>\n{resume}\n</candidate_resume>\n\n"
            f"<match_analysis>\n{json.dumps(match, ensure_ascii=False)}\n</match_analysis>")


def clean_history(history) -> list[dict]:
    """Browser-supplied turns: keep only well-formed, alternating user/assistant text."""
    out: list[dict] = []
    for t in history if isinstance(history, list) else []:
        if not isinstance(t, dict) or t.get("role") not in ("user", "assistant"):
            continue
        text = str(t.get("content") or "").strip()[:MAX_CHARS]
        if not text or (out and out[-1]["role"] == t["role"]):
            continue
        out.append({"role": t["role"], "content": text})
    while out and out[0]["role"] != "user":
        out.pop(0)
    out = out[-MAX_TURNS:]
    while out and out[0]["role"] != "user":
        out.pop(0)
    if out and out[-1]["role"] == "user":      # the new question is appended by ask()
        out.pop()
    return out


def ask(question: str, history, job: dict, jd_text: str, master: dict, match: dict,
        model: str = "claude-opus-5-5") -> str:
    question = (question or "").strip()[:MAX_CHARS]
    if not question:
        raise CopilotError("Type a question first.")
    try:
        import anthropic
    except ImportError as e:  # pragma: no cover
        raise CopilotError("The anthropic package is not installed.") from e
    try:
        client = anthropic.Anthropic()
    except anthropic.AnthropicError as e:
        raise CopilotError(NO_CREDS) from e

    turns = clean_history(history)
    context = _context(job, jd_text, master, match)
    if turns:
        turns[0] = {"role": "user", "content": f"{context}\n\n{turns[0]['content']}"}
        messages = turns + [{"role": "user", "content": question}]
    else:
        messages = [{"role": "user", "content": f"{context}\n\n{question}"}]
    try:
        with client.beta.messages.stream(
            model=model,
            max_tokens=16000,
            system=SYSTEM,
            messages=messages,
            thinking={"type": "adaptive"},
            output_config={"effort": "low"},
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
        ) as stream:
            resp = stream.get_final_message()
    except anthropic.AuthenticationError as e:
        raise CopilotError("Claude rejected the credentials. Run `ant auth login` or check ANTHROPIC_API_KEY.") from e
    except anthropic.RateLimitError as e:
        raise CopilotError("Claude is rate limited right now. Try again in a minute.") from e
    except anthropic.APIStatusError as e:
        raise CopilotError(f"Claude API error {e.status_code}.") from e
    except anthropic.APIConnectionError as e:
        raise CopilotError("Couldn't reach the Claude API. Check your connection.") from e
    except TypeError as e:  # raised at send time when no credential is configured at all
        if "authentication" not in str(e).lower():
            raise
        raise CopilotError(NO_CREDS) from e
    if resp.stop_reason == "refusal":
        raise CopilotError("Claude declined to answer that one.")
    text = "".join(b.text for b in resp.content if getattr(b, "type", "") == "text").strip()
    if not text:
        raise CopilotError("Claude returned an empty answer.")
    if resp.stop_reason == "max_tokens":
        text += "\n\n(cut off)"
    log.info("copilot answer job=%s request_id=%s", job.get("id"), getattr(resp, "_request_id", None))
    return text

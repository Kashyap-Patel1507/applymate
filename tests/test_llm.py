"""Claude request shape and failure handling (mocked: no network, no API key needed)."""
import json
from types import SimpleNamespace

import pytest

from applymate.docs import llm


class FakeStream:
    def __init__(self, resp):
        self.resp = resp

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def get_final_message(self):
        return self.resp


class FakeMessages:
    def __init__(self, resp):
        self.resp, self.kwargs = resp, None

    def stream(self, **kw):
        self.kwargs = kw
        return FakeStream(self.resp)


def install(monkeypatch, resp):
    import anthropic
    fm = FakeMessages(resp)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    monkeypatch.setattr(anthropic, "Anthropic", lambda: SimpleNamespace(beta=SimpleNamespace(messages=fm)))
    return fm


def test_request_shape(monkeypatch):
    plan = {"headline": "h", "summary": "s", "skills_order": [], "bullets": [], "projects": [],
            "cover_letter": [], "gaps": []}
    fm = install(monkeypatch, SimpleNamespace(stop_reason="end_turn",
                                              content=[SimpleNamespace(type="text", text=json.dumps(plan))]))
    assert llm.call_claude("sys", "user", "claude-opus-5-5", "medium") == plan
    kw = fm.kwargs
    assert kw["model"] == "claude-opus-5-5" and kw["max_tokens"] == 16000
    assert kw["betas"] == ["server-side-fallback-2026-07-01"] and kw["fallbacks"] == "default"
    assert kw["output_config"]["effort"] == "medium"
    assert kw["output_config"]["format"]["type"] == "json_schema"
    assert kw["thinking"] == {"type": "adaptive"}
    assert "temperature" not in kw and "budget_tokens" not in str(kw)


@pytest.mark.parametrize("stop", ["refusal", "max_tokens"])
def test_bad_stop_reasons_fall_back(monkeypatch, stop):
    install(monkeypatch, SimpleNamespace(stop_reason=stop, content=[]))
    with pytest.raises(llm.LLMUnavailable):
        llm.call_claude("s", "u")


def test_no_key_means_rule_based(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)
    with pytest.raises(llm.LLMUnavailable):
        llm.call_claude("s", "u")


def test_prompts_render(settings, profile):
    sys_, user = llm.build_prompt(settings.prompts_dir, company="Acme", title="Analyst", job_type="co-op",
                                  term=" — term: 2027-05", term_hint=" and term", location="Windsor",
                                  hiring_manager=None, layout="student", page_limit="1 page", keywords="- SQL",
                                  have="SQL", missing="dbt", jd="SQL", master=llm.master_with_ids(profile.master_resume()),
                                  voice="", extra="")
    assert "STRICT HONESTY RULE" in sys_ and "[e0.0]" in user and "(none)" in user
    assert "jordan@example.com" not in user          # contact details are not sent to the model

"""Analyse IA par niveaux : Haiku d'abord, Sonnet si c'est complexe, Opus si c'est très complexe."""
import asyncio
import json
from types import SimpleNamespace

import pytest

from app import diagnosis
from test_flow import client  # noqa: F401

CFG = {"model_first": "claude-haiku-5-5", "model_complex": "claude-sonnet-5-6", "model_expert": "claude-opus-5-6"}


def reply(model, complexity="simple", stop="end_turn", text=None):
    out = {"summary": model, "cause": "c", "urgency": "low", "scam_suspected": False, "steps": ["s"], "actions": [],
           "complexity": complexity}
    return SimpleNamespace(stop_reason=stop, model=model, content=[SimpleNamespace(type="text", text=text or json.dumps(out))],
                           usage=SimpleNamespace(input_tokens=1000, output_tokens=100, cache_read_input_tokens=0,
                                                 cache_creation_input_tokens=0))


def analyse(monkeypatch, answers, cfg=CFG):
    asked, calls = [], []

    class Messages:
        async def create(self, **kw):
            asked.append(kw)
            a = answers[kw["model"]]
            if isinstance(a, Exception):
                raise a
            return a
    monkeypatch.setattr(diagnosis, "_client", SimpleNamespace(beta=SimpleNamespace(messages=Messages())))
    try:
        result = asyncio.run(diagnosis.analyse_claude(cfg, "s", [{"type": "text", "text": "x"}], calls)).summary
    except diagnosis.DiagnosisError as e:
        result = e
    return result, asked, calls


HAIKU, SONNET, OPUS = CFG.values()


@pytest.mark.parametrize("complexity,used", [("simple", [HAIKU]), ("complex", [HAIKU, SONNET]), ("very_complex", [HAIKU, OPUS])])
def test_the_model_follows_the_difficulty(monkeypatch, complexity, used):
    result, asked, calls = analyse(monkeypatch, {HAIKU: reply(HAIKU, complexity), SONNET: reply(SONNET, "complex"),
                                                 OPUS: reply(OPUS, "very_complex")})
    assert [k["model"] for k in asked] == used and result == used[-1] and len(calls) == len(used)
    assert "fallbacks" not in asked[0]                                   # Haiku n'a pas de repli côté API
    assert all(k["fallbacks"] == "default" for k in asked[1:])


@pytest.mark.parametrize("bad", [reply(HAIKU, stop="refusal"), reply(HAIKU, stop="max_tokens"), reply(HAIKU, text="pas du JSON"),
                                 reply(HAIKU, stop="schema_enforcement_failed")])
def test_sonnet_takes_over_when_haiku_gives_nothing(monkeypatch, bad):
    result, asked, calls = analyse(monkeypatch, {HAIKU: bad, SONNET: reply(SONNET)})
    assert result == SONNET and [k["model"] for k in asked] == [HAIKU, SONNET]
    assert len(calls) == 2                                               # les deux appels sont facturés, donc comptés


def test_first_answer_is_kept_when_the_second_model_fails(monkeypatch):
    result, _, calls = analyse(monkeypatch, {HAIKU: reply(HAIKU, "very_complex"), OPUS: reply(OPUS, stop="refusal")})
    assert result == HAIKU and len(calls) == 2


def test_no_second_call_when_the_api_is_down_or_the_models_are_the_same(monkeypatch):
    import anthropic
    import httpx2
    down = anthropic.APIConnectionError(request=httpx2.Request("POST", "http://x"))
    result, asked, _ = analyse(monkeypatch, {HAIKU: down})
    assert isinstance(result, diagnosis.ApiUnavailable) and len(asked) == 1
    result, asked, _ = analyse(monkeypatch, {HAIKU: reply(HAIKU, "complex")}, {**CFG, "model_complex": HAIKU})
    assert result == HAIKU and len(asked) == 1


def test_one_analysis_counts_once_at_the_cost_of_both_calls(client):  # noqa: F811
    from app import ai_usage
    from app import db as dbm
    from app.models import AIUsage
    s = next(dbm.get_db())
    call = {"input_tokens": 1_000_000, "output_tokens": 0, "cache_read": 0, "cache_write": 0}
    ai_usage.record_analysis(s, None, "snap", "claude", [{"model": HAIKU, **call}, {"model": OPUS, **call}])
    u = s.query(AIUsage).one()
    assert u.model == "haiku-5-5+opus-5-6" and abs(u.cost_usd - 4.10) < 1e-9 and u.input_tokens == 2_000_000
    s.close()


def test_a_model_saved_before_the_levels_no_longer_applies(client):  # noqa: F811
    from app import db as dbm
    from app.app_settings import diagnosis_config
    from app.models import AppSetting
    s = next(dbm.get_db())
    s.add(AppSetting(key="diagnosis", value={"enabled": True, "provider": "claude", "claude_model": "claude-opus-5-5"}))
    s.commit()
    cfg = diagnosis_config(s)
    assert cfg["enabled"] is True and cfg["model_first"] == HAIKU and "claude_model" not in cfg
    s.close()

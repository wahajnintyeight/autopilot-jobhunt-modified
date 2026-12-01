"""LLM dispatch + fallback — every provider path mocked; no network, no subprocess."""
import subprocess
import sys
import types

import pytest
from openai import RateLimitError

from job_hunt import llm_utils

# --- OpenRouter fallback chain -------------------------------------------------

class _Choice:
    def __init__(self, content):
        self.message = types.SimpleNamespace(content=content)


class _Usage:
    prompt_tokens = 10
    completion_tokens = 5


class _Resp:
    def __init__(self, content, usage=True):
        self.choices = [_Choice(content)]
        self.usage = _Usage() if usage else None


def _client(create):
    return types.SimpleNamespace(chat=types.SimpleNamespace(completions=types.SimpleNamespace(create=create)))


def test_fallback_first_model_succeeds():
    llm = _client(lambda **k: _Resp("answer"))
    out = llm_utils.chat_with_fallback(llm, {}, [{"role": "user", "content": "hi"}])
    assert out == "answer"


def test_fallback_no_usage_branch():
    llm = _client(lambda **k: _Resp("answer", usage=False))
    assert llm_utils.chat_with_fallback(llm, {}, [{"role": "user", "content": "hi"}]) == "answer"


def _rate_limit_error():
    # Build without __init__ (which needs a real httpx.Response) — we only need isinstance.
    return RateLimitError.__new__(RateLimitError)


def test_fallback_switches_model_on_quota(monkeypatch):
    monkeypatch.setattr(llm_utils.time, "sleep", lambda *_: None)
    calls = {"n": 0}

    def create(model, **k):
        calls["n"] += 1
        if model == "primary":
            raise _rate_limit_error()
        return _Resp("from fallback")

    cfg = {"openrouter_model": "primary", "openrouter_fallback_models": ["backup"]}
    out = llm_utils.chat_with_fallback(_client(create), cfg, [{"role": "user", "content": "x"}])
    assert out == "from fallback"
    # primary retried twice (2 rate-limit hits) then backup succeeds
    assert calls["n"] == 3


def test_fallback_all_models_fail(monkeypatch):
    monkeypatch.setattr(llm_utils.time, "sleep", lambda *_: None)

    def create(**k):
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError, match="All openrouter models failed"):
        llm_utils.chat_with_fallback(_client(create), {}, [{"role": "user", "content": "x"}])


def test_provider_api_keys_split_and_dedupes():
    cfg = {"mistral_api_key": "k1, k2 ,k1"}
    keys = llm_utils._provider_api_keys(cfg, ("mistral_api_key",), ("MISTRAL_API_KEY",))
    assert keys == ["k1", "k2"]


def test_mistral_tries_multiple_keys(monkeypatch):
    seen = []

    monkeypatch.setattr(llm_utils, "_make_openai_client", lambda key, base_url: key)

    def fake_chat(llm, *args, **kwargs):
        seen.append(llm)
        if llm == "bad1":
            raise RuntimeError("boom")
        return "ok"

    monkeypatch.setattr(llm_utils, "_chat_openai_compatible", fake_chat)

    out = llm_utils._chat_with_mistral({"mistral_api_key": "bad1,good2"}, [{"role": "user", "content": "x"}], 0.1, 10)
    assert out == "ok"
    assert seen == ["bad1", "good2"]


# --- provider dispatch ---------------------------------------------------------

def test_chat_with_llm_routes_openrouter(monkeypatch):
    monkeypatch.setattr(llm_utils, "chat_with_fallback", lambda *a, **k: "OR")
    monkeypatch.setattr(llm_utils, "_make_openrouter_client", lambda cfg: object())
    assert llm_utils.chat_with_llm({"llm_provider": "openrouter"}, []) == "OR"


def test_chat_with_llm_routes_anthropic(monkeypatch):
    monkeypatch.setattr(llm_utils, "_chat_with_anthropic", lambda *a, **k: "ANT")
    assert llm_utils.chat_with_llm({"llm_provider": "anthropic"}, []) == "ANT"


def test_chat_with_llm_routes_claude_cli(monkeypatch):
    monkeypatch.setattr(llm_utils, "_chat_with_claude_cli", lambda *a, **k: "CLI")
    assert llm_utils.chat_with_llm({"llm_provider": "claude_cli"}, []) == "CLI"


def test_chat_with_llm_routes_deepseek(monkeypatch):
    monkeypatch.setattr(llm_utils, "_chat_with_deepseek", lambda *a, **k: "DS")
    assert llm_utils.chat_with_llm({"llm_provider": "deepseek"}, []) == "DS"


def test_configured_provider_order_preserves_fallback(monkeypatch):
    calls = []
    def google(*args):
        calls.append('google')
        raise RuntimeError('unavailable')
    def deepseek(*args):
        calls.append('deepseek')
        return 'ok'
    monkeypatch.setattr(llm_utils, '_chat_with_google', google)
    monkeypatch.setattr(llm_utils, '_chat_with_deepseek', deepseek)
    assert llm_utils.chat_with_llm({'llm_provider': 'deepseek', 'llm_provider_order': ['google', 'deepseek']}, []) == 'ok'
    assert calls == ['google', 'deepseek']


def test_chat_with_llm_falls_back_deepseek_to_mistral(monkeypatch):
    order = []

    def deepseek(*a, **k):
        order.append("deepseek")
        raise RuntimeError("deepseek down")

    def mistral(*a, **k):
        order.append("mistral")
        return "MISTRAL"

    monkeypatch.setattr(llm_utils, "_chat_with_deepseek", deepseek)
    monkeypatch.setattr(llm_utils, "_chat_with_mistral", mistral)
    monkeypatch.setattr(llm_utils, "_chat_with_google", lambda *a, **k: "GOOGLE")

    assert llm_utils.chat_with_llm({"llm_provider": "deepseek"}, []) == "MISTRAL"
    assert order == ["deepseek", "mistral"]


def test_chat_with_llm_falls_back_deepseek_to_google(monkeypatch):
    order = []

    def deepseek(*a, **k):
        order.append("deepseek")
        raise RuntimeError("deepseek down")

    def mistral(*a, **k):
        order.append("mistral")
        raise RuntimeError("mistral down")

    monkeypatch.setattr(llm_utils, "_chat_with_deepseek", deepseek)
    monkeypatch.setattr(llm_utils, "_chat_with_mistral", mistral)
    monkeypatch.setattr(llm_utils, "_chat_with_google", lambda *a, **k: "GOOGLE")

    assert llm_utils.chat_with_llm({"llm_provider": "deepseek"}, []) == "GOOGLE"
    assert order == ["deepseek", "mistral"]


def test_chat_with_llm_routes_huggingface(monkeypatch):
    monkeypatch.setattr(llm_utils, "_chat_with_huggingface", lambda *a, **k: "HF")
    assert llm_utils.chat_with_llm({"llm_provider": "huggingface"}, []) == "HF"


# --- Anthropic ----------------------------------------------------------------

def test_chat_with_anthropic(monkeypatch):
    created = {}

    class FakeMessages:
        def create(self, **kwargs):
            created.update(kwargs)
            return types.SimpleNamespace(
                content=[types.SimpleNamespace(text="hello from claude")],
                usage=types.SimpleNamespace(input_tokens=3, output_tokens=4),
            )

    class FakeAnthropic:
        def __init__(self, **kwargs):
            self.messages = FakeMessages()

    fake_mod = types.ModuleType("anthropic")
    fake_mod.Anthropic = FakeAnthropic
    monkeypatch.setitem(sys.modules, "anthropic", fake_mod)

    msgs = [{"role": "system", "content": "sys"}, {"role": "user", "content": "u"}]
    out = llm_utils._chat_with_anthropic({"anthropic_api_key": "k"}, msgs, 0.1, 100)
    assert out == "hello from claude"
    assert created["system"] == "sys"
    assert created["messages"] == [{"role": "user", "content": "u"}]


# --- Claude CLI ---------------------------------------------------------------

def _run_ok(stdout):
    return lambda *a, **k: types.SimpleNamespace(returncode=0, stdout=stdout, stderr="")


def test_claude_cli_dict_output(monkeypatch):
    monkeypatch.setattr(subprocess, "run", _run_ok('{"result": "dict answer"}'))
    out = llm_utils._chat_with_claude_cli({"claude_cli_model": "sonnet"},
                                          [{"role": "user", "content": "hi"}], 0.1, 100)
    assert out == "dict answer"


def test_claude_cli_list_output(monkeypatch):
    monkeypatch.setattr(subprocess, "run",
                        _run_ok('[{"type": "other"}, {"type": "result", "result": "list answer"}]'))
    out = llm_utils._chat_with_claude_cli({}, [{"role": "system", "content": "s"},
                                               {"role": "user", "content": "hi"}], 0.1, 100)
    assert out == "list answer"


def test_claude_cli_nonzero_exit(monkeypatch):
    monkeypatch.setattr(subprocess, "run",
                        lambda *a, **k: types.SimpleNamespace(returncode=2, stdout="", stderr="nope"))
    with pytest.raises(RuntimeError, match="exited 2"):
        llm_utils._chat_with_claude_cli({}, [{"role": "user", "content": "x"}], 0.1, 100)


def test_claude_cli_bad_json(monkeypatch):
    monkeypatch.setattr(subprocess, "run", _run_ok("not json"))
    with pytest.raises(RuntimeError, match="unexpected output"):
        llm_utils._chat_with_claude_cli({}, [{"role": "user", "content": "x"}], 0.1, 100)


def test_claude_cli_binary_missing(monkeypatch):
    def boom(*a, **k):
        raise FileNotFoundError()

    monkeypatch.setattr(subprocess, "run", boom)
    with pytest.raises(RuntimeError, match="claude binary not found"):
        llm_utils._chat_with_claude_cli({}, [{"role": "user", "content": "x"}], 0.1, 100)


def test_claude_cli_timeout(monkeypatch):
    def boom(*a, **k):
        raise subprocess.TimeoutExpired(cmd="claude", timeout=300)

    monkeypatch.setattr(subprocess, "run", boom)
    with pytest.raises(RuntimeError, match="timed out"):
        llm_utils._chat_with_claude_cli({}, [{"role": "user", "content": "x"}], 0.1, 100)

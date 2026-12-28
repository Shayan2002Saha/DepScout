"""Test connection: the one-tool probe (DS-60)."""

import json
import os
from dataclasses import dataclass

import pytest
from langchain_core.language_models import BaseChatModel

from depscout_llm.probe import ADD_TOOL, main, run_probe
from depscout_llm.profiles import profile_for
from depscout_llm.provider import OllamaProvider
from depscout_llm.testing import ScriptedChatModel, calls, say


@dataclass
class Scripted:
    """A provider handing out a scripted model."""

    chat: BaseChatModel
    name: str = "scripted"
    model: str = "fake:1b"
    profile = profile_for("fake:1b")
    judge_logprobs: bool = True

    def chat_model(self) -> BaseChatModel:
        return self.chat

    def judge_model(self) -> BaseChatModel:
        return self.chat


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("answer", "passed", "detail"),
    [
        (calls(("add", {"a": 2, "b": 3})), True, "a valid call"),
        (say("2 + 3 = 5"), False, "without calling the tool"),
        (calls(("add", {"a": "2", "b": 3})), False, "invalid"),
        (calls(("add", {"a": 3, "b": 4})), False, "wrong arguments"),
        (calls(("subtract", {"a": 2, "b": 3})), False, "no tool 'subtract'"),
    ],
)
async def test_the_probe_passes_only_on_a_valid_call_with_the_right_arguments(
    answer: object, passed: bool, detail: str
) -> None:
    model = ScriptedChatModel(answers=[answer])  # type: ignore[list-item]
    result = await run_probe(Scripted(model))
    assert result.passed is passed and detail in result.detail
    assert model.bound_tools == [ADD_TOOL]


@pytest.mark.anyio
async def test_an_unreachable_model_fails_the_probe_without_crashing() -> None:
    result = await run_probe(Scripted(ScriptedChatModel(answers=[])))
    assert not result.passed and "couldn't be asked" in result.detail


def test_the_probe_command_refuses_bad_settings(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("DEPSCOUT_LLM_PROVIDER", "anthropic")
    with pytest.raises(SystemExit) as exit_:
        main()
    assert exit_.value.code == 2 and "DEPSCOUT_LLM_PROVIDER" in capsys.readouterr().err


@pytest.mark.ollama
@pytest.mark.anyio
async def test_the_configured_model_passes_the_probe_live() -> None:
    """Against a real Ollama (DEPSCOUT_TEST_OLLAMA_URL); never in CI."""
    url = os.environ.get("DEPSCOUT_TEST_OLLAMA_URL", "").strip()
    if not url:
        pytest.skip("no test Ollama (set DEPSCOUT_TEST_OLLAMA_URL)")
    model = os.environ.get("DEPSCOUT_LLM_MODEL", "qwen3.5:4b")
    result = await run_probe(OllamaProvider(model, url, profile_for(model)))
    print(json.dumps(result.__dict__))
    assert result.passed, result.detail

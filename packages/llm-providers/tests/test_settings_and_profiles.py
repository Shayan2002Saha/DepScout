"""Model settings from the environment, and capability profiles (DS-60)."""

import pytest

from depscout_llm.profiles import CAUTIOUS, PROFILES, profile_for
from depscout_llm.provider import OllamaProvider, ProviderUnavailable, provider_from_settings
from depscout_llm.settings import LlmSettings, SettingsError


def test_the_defaults_are_ds54s_choice() -> None:
    s = LlmSettings.from_env({})
    assert (s.provider, s.model, s.base_url) == ("ollama", "qwen3.5:4b", "http://ollama:11434")
    assert s.allowed_providers == ("ollama",) and s.context is None


def test_settings_come_from_depscout_llm_variables() -> None:
    s = LlmSettings.from_env(
        {
            "DEPSCOUT_LLM_MODEL": "qwen3:8b",
            "DEPSCOUT_LLM_BASE_URL": "http://localhost:11434/",
            "DEPSCOUT_LLM_CONTEXT": "8192",
            "DEPSCOUT_LLM_ALLOWED_PROVIDERS": "ollama, openai",
        }
    )
    assert s.model == "qwen3:8b" and s.base_url == "http://localhost:11434"
    assert s.context == 8192 and s.allowed_providers == ("ollama", "openai")


@pytest.mark.parametrize(
    ("env", "message"),
    [
        ({"DEPSCOUT_LLM_PROVIDER": "openai"}, "isn't in DEPSCOUT_LLM_ALLOWED_PROVIDERS"),
        ({"DEPSCOUT_LLM_ALLOWED_PROVIDERS": "litellm"}, "unknown provider"),
        ({"DEPSCOUT_LLM_CONTEXT": "lots"}, "whole number"),
        ({"DEPSCOUT_LLM_CONTEXT": "512"}, "at least 1024"),
    ],
)
def test_bad_settings_are_refused(env: dict[str, str], message: str) -> None:
    with pytest.raises(SettingsError, match=message):
        LlmSettings.from_env(env)


@pytest.mark.parametrize("variable", ["LANGSMITH_TRACING", "LANGCHAIN_TRACING_V2"])
def test_langsmith_tracing_is_refused(variable: str) -> None:
    # On, it would send prompts and package text to an outside service.
    with pytest.raises(SettingsError, match="outside service"):
        LlmSettings.from_env({variable: "true"})


def test_measured_models_get_their_profile_and_others_a_cautious_one() -> None:
    assert profile_for("qwen3.5:4b") == PROFILES["qwen3.5:4b"]
    qwen = profile_for("qwen3.5:4b")
    assert qwen.context_window == 16384 and qwen.max_steps == 8 and not qwen.thinking
    assert qwen.native_tool_calls and qwen.parallel_tool_calls and qwen.measured
    unknown = profile_for("some-new-model:3b")
    assert unknown == CAUTIOUS and not unknown.measured
    assert not unknown.parallel_tool_calls and unknown.max_steps < qwen.max_steps


def test_the_context_setting_overrides_the_profiles() -> None:
    assert profile_for("qwen3.5:4b", 32768).context_window == 32768


def test_ollama_is_set_up_within_the_profile() -> None:
    provider = provider_from_settings(LlmSettings(model="qwen3.5:4b", base_url="http://o:11434"))
    assert isinstance(provider, OllamaProvider)
    chat = provider.chat_model()  # built, not called: no network
    assert chat.model == "qwen3.5:4b" and chat.base_url == "http://o:11434"  # type: ignore[attr-defined]
    assert chat.temperature == 0 and chat.num_ctx == 16384  # type: ignore[attr-defined]
    assert chat.reasoning is False  # type: ignore[attr-defined]
    assert chat.client_kwargs == {"timeout": 300}  # type: ignore[attr-defined]


def test_ollamas_judge_answers_in_a_word_with_log_probabilities() -> None:
    provider = provider_from_settings(LlmSettings(model="qwen3.5:4b", base_url="http://o:11434"))
    judge = provider.judge_model()  # built, not called: no network
    assert provider.judge_logprobs
    assert judge.model == "qwen3.5:4b" and judge.temperature == 0  # type: ignore[attr-defined]
    assert judge.reasoning is False and judge.num_predict == 48  # type: ignore[attr-defined]
    assert judge.logprobs is True and judge.top_logprobs == 10  # type: ignore[attr-defined]
    assert judge.client_kwargs == {"timeout": 60}  # type: ignore[attr-defined]


@pytest.mark.parametrize("name", ["openai", "anthropic"])
def test_other_providers_are_known_but_not_available_yet(name: str) -> None:
    settings = LlmSettings(provider=name, allowed_providers=("ollama", name))
    with pytest.raises(ProviderUnavailable, match="Phase 4"):
        provider_from_settings(settings)

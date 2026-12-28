"""Model settings from the environment, and capability profiles (DS-60)."""

import pytest

from depscout_llm.profiles import CAUTIOUS, PROFILES, profile_for
from depscout_llm.provider import (
    OllamaProvider,
    OpenAICompatibleProvider,
    ProviderUnavailable,
    provider_from_config,
    provider_from_settings,
)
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
    with pytest.raises(ProviderUnavailable, match="can't be the instance's default"):
        provider_from_settings(settings)


# --- Users' own configs (DS-83) ----------------------------------------------------------------


def test_users_configs_are_off_unless_the_instance_allows_them() -> None:
    assert LlmSettings.from_env({}).allow_user_keys is False
    settings = LlmSettings.from_env({"DEPSCOUT_LLM_ALLOW_USER_KEYS": "true"})
    assert settings.allow_user_keys
    with pytest.raises(SettingsError, match="DEPSCOUT_LLM_ALLOW_USER_KEYS"):
        LlmSettings.from_env({"DEPSCOUT_LLM_ALLOW_USER_KEYS": "yes"})
    assert "doesn't allow" in str(LlmSettings().user_config_problem("ollama", None))


def test_a_users_config_may_only_point_at_an_allowed_address() -> None:
    settings = LlmSettings(allow_user_keys=True, base_url="http://ollama:11434")
    assert settings.user_config_problem("ollama", "http://ollama:11434/") is None
    for address in ("http://keycloak:8080", "http://mcp-server:8000", "http://169.254.169.254"):
        assert settings.user_config_problem("ollama", address) == (
            "that address isn't one this instance allows"
        )
    allowing = LlmSettings.from_env({
        "DEPSCOUT_LLM_ALLOW_USER_KEYS": "true",
        "DEPSCOUT_LLM_ALLOWED_BASE_URLS": "http://gpu-box:11434/, https://llm.example",
    })  # fmt: skip
    assert allowing.base_urls() == ("http://gpu-box:11434", "https://llm.example")
    assert allowing.user_config_problem("ollama", "http://ollama:11434") is not None
    with pytest.raises(SettingsError, match="ALLOWED_BASE_URLS"):
        LlmSettings.from_env({"DEPSCOUT_LLM_ALLOWED_BASE_URLS": "file:///etc"})


def test_a_users_config_needs_a_built_and_allowed_provider() -> None:
    settings = LlmSettings(allow_user_keys=True, allowed_providers=("ollama", "anthropic"))
    assert "isn't available" in str(settings.user_config_problem("anthropic", None))  # not built
    assert "isn't available" in str(settings.user_config_problem("openai", None))  # not allowed
    assert "isn't available" in str(settings.user_config_problem("vllm", settings.base_url))


def test_a_users_config_builds_its_provider_with_the_key_kept_out_of_sight() -> None:
    settings = LlmSettings(allow_user_keys=True)
    provider = provider_from_config(settings, "ollama", "qwen3:8b", None, "sk-secret-1234")
    assert isinstance(provider, OllamaProvider) and provider.base_url == settings.base_url
    assert "sk-secret" not in repr(provider)
    chat = provider.chat_model()  # built, not called
    assert chat.client_kwargs["headers"] == {"Authorization": "Bearer sk-secret-1234"}  # type: ignore[attr-defined]
    with pytest.raises(ProviderUnavailable, match="address"):
        provider_from_config(settings, "ollama", "qwen3:8b", "http://keycloak:8080", None)


# --- The OpenAI-compatible provider (DS-84) ---------------------------------------------------

OPENAI = LlmSettings(
    allow_user_keys=True,
    allowed_providers=("ollama", "openai"),
    allowed_base_urls=("http://ollama:11434", "http://ollama:11434/v1"),
)


def test_openai_without_an_address_means_its_public_one_and_is_always_allowed() -> None:
    assert OPENAI.address("openai", None) == "https://api.openai.com/v1"
    assert OPENAI.user_config_problem("openai", None) is None
    assert OPENAI.user_config_problem("openai", "http://ollama:11434/v1") is None
    assert OPENAI.user_config_problem("openai", "http://keycloak:8080/v1") is not None
    # Ollama's own provider has no public address: without one, it's the instance's server.
    assert OPENAI.address("ollama", None) == "http://ollama:11434"


def test_an_openai_compatible_setting_reaches_its_address_with_the_users_key() -> None:
    provider = provider_from_config(
        OPENAI, "openai", "qwen3.5:4b", "http://ollama:11434/v1", "sk-dummy-5678"
    )
    assert isinstance(provider, OpenAICompatibleProvider) and provider.name == "openai"
    assert "sk-dummy" not in repr(provider)
    chat = provider.chat_model()  # built, not called
    assert chat.openai_api_base == "http://ollama:11434/v1"  # type: ignore[attr-defined]
    assert chat.openai_api_key.get_secret_value() == "sk-dummy-5678"  # type: ignore[attr-defined]
    assert chat.temperature == 0 and chat.max_tokens == 2048  # type: ignore[attr-defined]


def test_a_measured_model_runs_without_thinking_an_unmeasured_one_gets_no_switch() -> None:
    measured = provider_from_config(OPENAI, "openai", "qwen3.5:4b", None, "k").chat_model()
    assert measured.reasoning_effort == "none"  # type: ignore[attr-defined]
    unknown = provider_from_config(OPENAI, "openai", "gpt-4o-mini", None, "k").chat_model()
    # Older models refuse the switch, so an unmeasured one gets none.
    assert unknown.reasoning_effort is None  # type: ignore[attr-defined]


def test_the_openai_compatible_judge_asks_for_log_probabilities() -> None:
    provider = provider_from_config(OPENAI, "openai", "qwen3.5:4b", None, "k")
    judge = provider.judge_model()
    assert provider.judge_logprobs
    assert judge.logprobs is True and judge.top_logprobs == 10  # type: ignore[attr-defined]
    assert judge.max_tokens == 48 and judge.request_timeout == 60  # type: ignore[attr-defined]

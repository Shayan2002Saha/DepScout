"""DepScout's model layer (DS-60; PLAN.md, "Bring-your-own-LLM model layer").

- ``settings``: which provider and model, from the environment (instance default only, Phase 3).
- ``profiles``: what each model may be trusted with (context, tool calls, steps).
- ``provider``: ``ModelProvider``, one small interface over LangChain chat models. Ollama only in
  Phase 3; never LiteLLM.
- ``toolcalls``: every tool call checked against the tool's JSON Schema, one repair attempt.
- ``probe``: Test connection, a one-tool probe (``depscout-llm-probe``).
- ``testing``: a fake chat model with tool calls, for tests with no network.
"""

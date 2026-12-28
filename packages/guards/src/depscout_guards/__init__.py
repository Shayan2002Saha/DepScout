"""DepScout's guards (Phase 4, ADR-0007): checks judged by the run's own model.

- ``judge``: ``Question``, ``Judgement``, ``DecisionModel`` and ``ChatDecisionModel``: a yes-or-no
  question in a fresh, isolated prompt, read as P(yes) from log-probabilities or a stated number.
- ``questions``: the injection and claim-support questions, worded as the DS-75 spike measured.
- ``policy``: versioned thresholds (``policies/v1.json``) and ``decide``, giving a typed
  ``GuardDecision`` (pass, flag or inconclusive, with its policy version).
- ``testing``: a fake judge with answers in Ollama's and OpenAI's shapes, for tests with no network.

No MCP, HTTP-server or provider imports: the agent hands in its provider's judge model.
"""

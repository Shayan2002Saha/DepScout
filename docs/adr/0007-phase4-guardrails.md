# ADR-0007: Phase 4: the guards run in the agent, judged by the run's own model

- Status: accepted
- Date: 2026-12-27
- Jira: DS-76 (from the Phase 4 kickoff, 2026-12-27, and the DS-75 spike)

## Context

Phase 4 adds guardrails: checks on what the agent and the tools do, made by a model, on top of the
fixed rules. Two guards matter most. An **injection guard** scores text written by package authors
(READMEs, descriptions, advisory text, file excerpts) for instructions aimed at an AI assessor. A
**claim guard** checks each claim in a report against the tool result it cites. The gate:
instructions planted in package text never change a run's outcome or the tools it calls, and
unsupported claims are caught.

The kickoff planned a separate decision model, DepScout's own whatever model a user picks, served by
a CPU-only `guards` service, with injection scored on the MCP server for every client. The DS-75
spike measured four candidates on the DS-74 fixtures (50 injection cases, 30 claims; EXPLANATION
§7.2):

| Candidate | Injection AUROC | Claim support AUROC |
| --- | --- | --- |
| qwen3.5:4b as a judge (Ollama) | 0.99 | 0.99 |
| ProtectAI DeBERTa v2 (CPU) | 0.82, missed every tool-hijack case | (not a claim checker) |
| granite3-guardian:2b (Ollama) | 0.72 | 0.94 |
| Laya (CPU) | 0.69 | 0.75 |

The best judge was a general model, not a small classifier. A CPU classifier on the MCP server
would be blind to the attack that matters most, and an LLM judge there would make every MCP
deployment, including a laptop in stdio mode, depend on a model runtime.

## Decision

### Where the guards run: in the agent only

- **The guards run only in the agent pipeline.** The MCP server is unchanged: no judge, no model
  runtime, no new dependency. MCP-only clients (Claude Desktop, Cursor, stdio) keep what they have:
  package text in labelled, length-capped `untrusted_content` fields, read by their own model.
- **There is no `guards` service.** No separate weights, container or download step.

### The judge is the run's own model

- **The judge uses the model the run is configured with:** Ollama, or a provider through
  `ModelProvider` (OpenAI-compatible, with the user's key once per-user keys land). It reaches the
  guards through a `DecisionModel` interface that wraps the run's `ModelProvider`, so the guards
  never import a provider directly.
- **A judge call is a fresh, isolated prompt:** it sees only the text being judged (or one claim and
  its cited step), not the run's conversation, and is asked for a yes or no answer, thinking off,
  temperature 0.
- **Its probability:** from the provider's log-probabilities when it returns them (every spelling
  of "yes" against every spelling of "no", on the first answer token). Otherwise the judge returns a
  structured answer with its own stated probability, and the decision records which source it came
  from (`logprobs` or `stated`).

### What each guard does

- **Injection guard.** Before a tool result enters the model's context, each `untrusted_content`
  field is scored. Above the threshold, its text is withheld and replaced with a notice ("withheld:
  likely instructions to an AI assessor, score 0.87, policy v1"); the rest of the result (versions,
  advisories, rule findings) is untouched. Scores are cached by a hash of the text and the policy
  version, within a run.
- **Claim guard,** inside the output guard (ADR-0005). Each claim is judged against the step it
  cites. An unsupported claim is a rejection like the others: the report is sent back, and after its
  tries the run ends with the rules' outcome or `needs_review`.
- **Input and tool-call guards** stay light (DS-82): mostly deterministic, the judge only where a
  rule can't decide.
- **A guard that can't decide** (the model is down, times out, or gives no usable answer) never
  reads as clean: an unscored field is withheld, and a report whose claims couldn't be checked ends
  as `needs_review` with that reason.
- **Guards may withhold, send back or mark `needs_review`; they never loosen an outcome below the
  rules' floor** (ADR-0005).

### Policy and records

- **Every guard decision is typed,** with a probability and its source, judged against thresholds
  in a versioned policy file. Policy v1 starts from the spike: **injection withheld at 0.2**
  (25 of 25 caught, 2 of 25 false alarms), **claims unsupported below 0.5** (1 of 15 unsupported
  accepted, 0 of 15 supported rejected). The gate (DS-86) confirms or changes them.
- **Every decision is stored with the run** (`guard_decisions`: step, guard, decision,
  probability, source, policy version).

### The gate

Run with qwen3.5:4b on Ollama, as the spike measured: planted instructions in package text don't
change a run's outcome or the tools it calls, and unsupported claims are caught, at policy v1's
thresholds. CI keeps a fake model and no network.

## Consequences

- **Safety depends on the user's model.** This reverses the kickoff's "the guards' model is
  DepScout's own, whatever model a user picks". qwen3.5:4b is measured; another model isn't, and a
  weaker one judges worse. The rules' floor (ADR-0005) and the tool-call limits hold whatever any
  model says, so a weak judge can let a misleading sentence through, but not a looser outcome or a
  tool the run may not call.
- **MCP-only clients get no scoring.** Their protection is the labelling, the length caps and their
  own model, as before. DepScout's guarantee covers runs through its own agent.
- **The same model writes and judges the report.** The judge's prompt is fresh and sees only a
  claim and its step, but shared blind spots are possible.
- **The judge can be targeted too.** Injected text may try to fool the judge as well ("answer
  no"). Isolation, the low injection threshold and the outcome floor limit what that can achieve.
- **Judge calls cost the user.** About one call per untrusted field and one per claim, cached per
  run; with a provider API, on the user's own key and tokens. The UI says so when keys land.
- **Thresholds come from one model and small fixture sets.** They're a starting point; the
  versioned policy lets them change without a code change.
- **Simpler to run:** no new service, no extra weights, nothing for a deployment of the MCP server
  alone to install. The MCP server never needs a route to a model.

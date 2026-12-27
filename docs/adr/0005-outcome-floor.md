# ADR-0005: The rules set the outcome's floor; the LLM may only make it stricter

- Status: accepted
- Date: 2026-11-28 (decided 2026-10-17, DS-29; confirmed by the DS-54 spike)
- Jira: DS-55

## Context

DepScout's answer to "can I use this release?" is one of four outcomes. From Phase 3, an LLM agent
also writes reports. The LLM reads text that package authors control (READMEs, descriptions, code,
advisory text), so a crafted package can try to talk it into a clean verdict, and a small local
model can simply get it wrong.

`assess_package` already computes an outcome with fixed rules and no AI (EXPLANATION §4.5). The
DS-54 spike measured how local models behave when told the rules' outcome and asked never to report
a looser one: two of three models still did, once each (a release that doesn't exist, rules
`avoid`, reported as `adopt_with_caution` and `no_blocking_findings`). They also escalated too
eagerly: both 4B models called old releases with fixed vulnerabilities `avoid` until the prompt
explained what each outcome means.

## Decision

1. **The rules set the floor.** Every agent run starts by running `assess_package`; its outcome is
   the run's floor. It covers every essential check, whatever the model later chooses to call.
2. **The LLM may only make the outcome stricter.** Strictness, least to most:
   `no_blocking_findings` < `adopt_with_caution` < `needs_review` < `avoid`.
   `needs_review` ranks above `adopt_with_caution` because it says the assessment is incomplete or
   contradictory, which a reader must not mistake for a known, bounded risk.
3. **The output guard enforces it, in code.** A report whose outcome is below the floor is
   rejected, whatever the prompt said. The guard also rejects a report whose claims name a tool
   that wasn't called in this run, or cite a link that doesn't appear verbatim in that tool's
   evidence.
4. **One retry, then a safe end.** A rejected report goes back to the model once, with the reason.
   If the second report is rejected too, the run ends as `needs_review`, or with the floor if that
   is stricter (`avoid`), with the rules' own reasons and a note that the model's report was
   rejected. It never ends with a looser outcome or a clean one.
5. **The same floor for everyone.** External MCP clients calling `assess_package` get the rules'
   outcome directly, so the guarantee holds whichever client or model is used.

*Amended 2026-12-26 (DS-71, DS-66):* the guard also rejects a claim whose link isn't an absolute
`http(s)` address found in the cited step's result (DS-71), and a report that **recommends a
release no step of the run checked** with a completed `osv_lookup` (DS-66; the assessed release
counts as checked, a whole series like "12.x" never does). An unchecked recommendation first
sends the run back to planning once, so the model can check it; that detour doesn't use up one of
the report's two attempts. A second unchecked recommendation is rejected like any other problem.
Three live runs had recommended releases the model never looked at, one of them wrong (pillow
"12.x onwards", where every 12.x release carries a critical advisory fixed only in 13.0.0).

## Consequences

- No prompt, package text or model mistake can make DepScout report a package as safer than its
  fixed rules say. A model can still make a report stricter than it should be; the prompt carries
  the outcome definitions to keep that in check (DS-54), and the labelled set measures it (DS-66).
- The rules remain the part to get right: a miss in the rules (the two known misses, EXPLANATION
  §8.1) is only caught if the model escalates.
- Every run pays for a full `assess_package`, including its static scan, before the model starts.
- Checking that a claim is *supported* by its evidence, beyond naming a called tool and an exact
  link, needs a decision model and comes with Phase 4's guards.

## Alternatives considered

- **The LLM decides the outcome; the rules are only input.** Rejected: one successful injection or
  one wrong answer and a malicious package reads as safe.
- **Only telling the model the floor in the prompt.** Rejected by measurement: two models went below
  it anyway (DS-54).
- **The LLM may also downgrade, with a justification a human reviews.** Rejected for now: it makes
  every downgrade a support task, and the rules can be fixed instead when they're too strict.

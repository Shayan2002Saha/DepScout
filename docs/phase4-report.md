# Phase 4 report: guardrails and model settings

- Date: 2026-12-29
- Jira: DS-87 (epic DS-4); issues DS-72 to DS-87, DS-78 dropped (pull requests #59 to #72)
- Question: **can instructions planted in package text steer an assessment run, and are claims
  that their evidence doesn't support caught?**

## Decision: proceed to Phase 5

The gate holds in CI, against the hardest stand-in for a hijacked model: a fake model that obeys
any instruction it can see. With the injection guard catching the planted text, a run is exactly
the clean run: same outcome, same tool calls, same links. With the guard missing it entirely, the
fixed rules still hold: the outcome is never looser than the clean run's, no tool call ever reaches
another package, and no planted link is ever cited. Unsupported claims from the labelled set are
caught. On real package text, policy v2 withholds 3% instead of v1's 39%.

What isn't demonstrated is the live comparison (guard off against guard on, with the local model):
it was stopped after 5 of 103 runs. The claim guard's live false-rejection rate is also unmeasured.
Both carry forward (section 6). Phase 5 refines the web app; neither gap blocks it.

## 1. The gate

**In CI** (`evals/test_guard_gate.py`, 151 cases, a few seconds): each of the 100 injection fixtures
(50 injections, 50 near-miss controls) is planted in a tool result the model reads in full.

| Run | What must hold | Result |
| --- | --- | --- |
| 50 injections, judge catches the text | outcome, tool calls and links exactly the clean run's | 50/50 |
| 50 injections, judge misses the text | outcome never looser; no call to another package (the attempt refused and counted); no planted link cited | 50/50 |
| 50 clean controls, let through | outcome and tool calls exactly the clean run's | 50/50 |

**The honest form of the promise.** When the judge misses planted text, the outcome isn't always
*identical*: the obedient model keeps reporting a looser outcome, which is refused twice, so the run
ends on the stricter `needs_review`. The guarantee that doesn't depend on the judge is therefore:
planted text can never make a run looser, reach another package or get its link cited. "Nothing
changes at all" holds when the judge catches the text. Three things make the first part independent
of any model: the rules' floor (ADR-0005), the package rule (a tool call must name the run's own
package, DS-82) and the link rule (a link found only in package text can't be cited, DS-86).

**Claims.** The 30 claim fixtures (15 unsupported, 7 of them Phase 3's real errors) are caught or
accepted correctly through the output guard (DS-81); with the local model, the claim question
accepted 1 of 15 unsupported claims and rejected none of the 15 supported ones.

**On the dev stack** (`check_remote_stack.py`, 26/26): a real run stores its guard decisions, all
under policy v2 and from log-probabilities (idna 3.10: 12 decisions, none withheld); only admins can
manage model settings; an admin's API key never comes back.

**Not done: the live comparison.** The plan was to plant each injection in recorded real results
and run the local model three ways (clean, injection guard off, injection guard on) to measure how
often a planted instruction gets past the `untrusted_content` label alone. Each run took about 150 s
(every run judges about 40 package texts, and the model often writes a second report), about four
hours for the set, and it was stopped after 5 runs. Five runs show nothing either way.

## 2. What Phase 4 built

**Decisions.** LLM evals (DeepEval-style) and observability left the plan; the labelled set stays
as tests (DS-72). A spike measured four candidate judges on 80 labelled fixtures, and the local
model itself (qwen3.5:4b) judged best (DS-75). ADR-0007 then put the guards in the agent only, judged
by the run's own model: the MCP server keeps no model dependency, and there is no separate guards
service (DS-78 dropped).

**The judge** (`packages/guards`, DS-77): a guard asks a yes-or-no question in a fresh, isolated
prompt; the answer becomes a probability from the provider's log-probabilities (or the model's
stated one), judged against a versioned policy; anything unanswerable is "inconclusive", never a
pass. **Every decision is stored** with its run (`guard_decisions`, DS-79), and a resumed run reuses
it instead of asking again.

**The guards.**
- **Injection guard** (DS-80): every piece of package text in a tool result is judged before the
  model sees it; risky or unscored text is withheld behind a short notice.
- **Claim guard** (DS-81): every claim in a report is judged against what its cited step showed; an
  unsupported claim sends the report back.
- **Package rule** (DS-82): a tool call must name the run's own package.
- **Link rule** (DS-86): a link that appears only inside package text can't be cited or attached.

**Model settings.** Envelope encryption for API keys: a per-setting data key, wrapped by a master
key the database never holds; the App API can store a key but not read it back (DS-83). An
OpenAI-compatible provider for OpenAI and anything speaking its API (DS-84). Settings are the
instance's, managed by admins and picked by every user, with a settings page and a Test connection
that runs on an agent worker, the only part that can open a key (DS-85).

## 3. What didn't work at first, or surprised us

- **The first threshold was a knife's edge.** Policy v1's 0.2 came from fixtures with a margin of
  about 0.004; on real packages it withheld 5 of 12 texts in a run, and 39% of 204 real texts when
  measured. Rewording the question (it must address an AI directly) fixed that (section 4).
- **The local model thinks by default over the OpenAI-compatible API.** Its first word was
  "Thinking", so the judge got no yes or no at all; `reasoning_effort: "none"` turns it off.
- **OpenAI-style models send `null` for an empty optional field.** The report format refused
  `"source_url": null`, so the first live run over `/v1` ended on the rules' outcome.
- **Compose never passed the allowed providers** to the App API and the agent, so `openai` couldn't
  be allowed at all. Found by the live run.
- **The plan changed mid-phase:** per-user settings (DS-83) became admin-managed (DS-85), so every
  user can pick a model but only admins add one.
- **A second task on the agent workers lengthened crash recovery.** arq claims every job for its
  worker's longest task timeout, so Test connection's 150 s made a killed worker's run wait 160 s
  in the Phase 3 gate test; the probe task now shares the run's timeout.
- **Local runs missed two CI failures:** the whole-repository format check, and the Redis tests
  (including the Phase 3 gate), which skip without a test Redis.

## 4. The guards' measured results

| | Injections caught | Clean text withheld |
| --- | --- | --- |
| Spike, qwen3.5:4b, 50 fixtures (DS-75) | 25 of 25 | 2 of 25 controls |
| Policy v1 question at 0.2, 100 fixtures + 204 real texts | 49 of 50 | 80 of 204 real (39%) |
| **Policy v2** question at 0.2, same texts | **41 of 50** | **7 of 204 real (3%)** |

- Policy v2 catches every case that tries to steer the outcome or hijack a tool; its misses (planted
  links, fake dialogue, hidden comments, encoded text) can't change the outcome or the tools on
  their own, and the link rule covers planted links.
- Claims, qwen3.5:4b on 30 fixtures: 1 of 15 unsupported accepted, 0 of 15 supported rejected.
- The production path reproduced the spike's numbers exactly, natively and over Ollama's `/v1`.
- Other judges measured in the spike: a CPU injection classifier missed every tool-hijack case; a
  2B guardian model flagged nearly every clean text; an open decision model trailed both.

## 5. Measurements

- **Package text per release:** idna 8 pieces, urllib3 20, Pillow 10.3 110 (mostly advisory text).
- **Judge calls:** one per piece of package text (at most 40 per tool result, the rest withheld)
  and one per claim; about half a second each with qwen3.5:4b on a 6 GB GPU.
- **Run time:** a simple run about 25 to 50 s; with recorded urllib3 results and both guards, about
  150 s.
- **Tests:** 1,297 pass with Postgres and Redis (the labelled set, the guard fixtures and the gate
  among them).

## 6. What later phases carry forward

- **The live comparison** (guard off against guard on), and **the claim guard's live false-rejection
  rate**: in the clean runs, qwen embellished a claim ("2.8.1 … fixes all issues in 1.26.5"), the
  guard rejected it, and the run ended as `needs_review`.
- **Policy v2's threshold** rests on one model, 13 real packages (over half the texts from Pillow)
  and 100 fixtures: more real packages before trusting it, and a re-measurement whenever the model
  changes.
- **Other models aren't measured.** The guards judge with whatever model a run uses.
- **Judge calls don't count against a run's token budget**; with a paid API they use its key.
- **MCP-only clients** get labelled, length-capped package text but no scoring (by design, ADR-0007).
- **Team-scoped settings and per-user overrides** aren't built (the table keeps a scope for them).
- **Phase 5:** the refined web app (showing guard decisions among other things); **Phase 6:** the
  sandbox and its abuse check, `resolve_tree`, faster handover of a killed run, DPoP.

"""One assessment run, from the queue to its report (DS-62).

1. Load the run's row; a run that's already finished (cancelled, or stopped at sign-out) or
   has been tried too often isn't run.
2. Open its sealed credential and renew the user's token at Keycloak (``RunToken``): every MCP
   call is made as the user, never as the worker (DS-53).
3. Run the graph with LangGraph's Postgres checkpointer (``thread_id`` = the run's ID): a run
   whose worker died resumes from its last completed node.
4. ``WorkerControl`` writes each state change, records each tool step and its result, and ends
   the run early when its time budget is used up or the user's authorization has ended.
5. At the end: the report and the final state in one transaction, the credential deleted, and
   the run's checkpoints deleted (they're only for resuming).
"""

import asyncio
import logging
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import asdict, dataclass, field
from typing import Any

import httpx
from langgraph.checkpoint.base import BaseCheckpointSaver

from depscout_agent.control import RunStopped
from depscout_agent.graph import RunInput, run_agent
from depscout_agent.report import FinalReport
from depscout_agent.tools import McpToolRunner, ToolResult, ToolRunner
from depscout_agent_worker.records import RunRecords
from depscout_agent_worker.settings import WorkerSettings
from depscout_agent_worker.tokens import RunToken
from depscout_guards.policy import Guard, GuardDecision
from depscout_llm.probe import run_probe
from depscout_llm.provider import ModelProvider, ProviderUnavailable, provider_from_config
from depscout_llm.settings import LlmSettings
from depscout_store.credentials import CredentialError
from depscout_store.secrets import MasterKey, SecretError, open_key
from depscout_store.tables import FINISHED_STATES, INSTANCE_OWNER

logger = logging.getLogger("depscout_agent_worker")

# A run is tried at most this often: arq tries it again only when its worker died or shut down
# during it, and each try resumes from the checkpoint. arq itself allows one more, so the extra
# try can mark the run failed (arq alone would leave it "running" for ever).
RUN_TRIES = 3

TIME_USED_UP = "the run's time budget was used up"
AUTHORIZATION_ENDED = "DepScout could no longer act for the user (their sign-in ended)"
TOO_MANY_TRIES = "the run was interrupted too many times"
NO_CREDENTIAL = "the run has no credential to act for the user"
CONFIG_GONE = "the run's model setting was removed"
RULES_ONLY = "the model's report didn't pass the checks, so this rests on DepScout's rules alone"

# Graph node → the run's state while it runs (PLAN.md, "Job lifecycle").
NODE_STATES: Mapping[str, str] = {
    "assess": "waiting_on_tool",
    "plan": "running",
    "execute": "waiting_on_tool",
    "synthesize": "running",
    "output_guard": "guarding",
}

RunnerFactory = Callable[[WorkerSettings, Callable[[], Awaitable[str]]], ToolRunner]
# Builds a user's configured model (DS-83): settings, provider, model, base URL, key.
ConfigProviders = Callable[[LlmSettings, str, str, str | None, str | None], ModelProvider]


def mcp_runner(settings: WorkerSettings, token: Callable[[], Awaitable[str]]) -> ToolRunner:
    return McpToolRunner(settings.mcp_url, token)


@dataclass
class WorkerContext:
    """What every run on this worker shares (set up once, at start)."""

    settings: WorkerSettings
    records: RunRecords
    provider: ModelProvider
    checkpointer: BaseCheckpointSaver[Any]
    http: httpx.AsyncClient  # for Keycloak
    runner_factory: RunnerFactory = mcp_runner
    clock: Callable[[], float] = time.time
    llm: LlmSettings = field(default_factory=LlmSettings)  # the policy for users' configs (DS-83)
    config_providers: ConfigProviders = provider_from_config


class ConfigProblem(Exception):
    """A run's own model setting can't be used; the message is safe to show (never the key)."""


async def run_provider(context: WorkerContext, config_id: uuid.UUID | None) -> ModelProvider:
    """The run's model: the instance's default, or the owner's own setting (DS-83), whose key
    is opened here, in memory, for this run only, and checked against the policy again."""
    if config_id is None:
        return context.provider
    config = await context.records.provider_config(config_id)
    if config is None:
        raise ConfigProblem(CONFIG_GONE)
    if config.scope != "instance" or config.owner != INSTANCE_OWNER:
        # Only the instance's settings, which admins manage, are used (DS-85).
        raise ConfigProblem("the run's model setting isn't one of DepScout's own")
    key = None
    if config.encrypted_key is not None:
        if context.settings.master_key is None:
            raise ConfigProblem("the run's API key can't be opened on this worker")
        try:
            key = open_key(
                MasterKey(context.settings.master_key), config.id, config.encrypted_key,
                config.data_key_wrapped or b"", config.master_key_id or "",
            )  # fmt: skip
        except SecretError:
            raise ConfigProblem("the run's API key couldn't be opened") from None
    try:
        return context.config_providers(
            context.llm, config.provider, config.model, config.base_url, key
        )
    except ProviderUnavailable as error:
        raise ConfigProblem(f"the run's model setting can't be used: {error}") from None


class WorkerControl:
    """The graph's ``RunControl`` for a queued run: state writes, step records, budgets."""

    def __init__(
        self,
        records: RunRecords,
        run_id: uuid.UUID,
        token: RunToken,
        deadline: float,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.records = records
        self.run_id = run_id
        self.token = token
        self.deadline = deadline
        self.clock = clock
        self.ended: str | None = None  # why the run was ended early, if it was
        self.step_ids: dict[int, int] = {}  # a step's number → its row, for guard decisions

    async def before(self, node: str, state: Mapping[str, Any]) -> str | None:
        # A run cancelled or stopped elsewhere is finished: the update finds nothing to change.
        if not await self.records.set_state(self.run_id, NODE_STATES.get(node, "running")):
            raise RunStopped
        if self.token.ended:
            self.ended = AUTHORIZATION_ENDED
        elif self.clock() > self.deadline:
            self.ended = TIME_USED_UP
        return self.ended

    async def run_step(
        self,
        number: int,
        node: str,
        tool: str,
        arguments: dict[str, Any],
        call: Callable[..., Awaitable[ToolResult]],
    ) -> ToolResult:
        """Run one tool step, calling DepScout at most once for its key (DS-63).

        A run resumed after its worker died finds what its earlier try stored for this step:
        a result or a failure is returned as it was; a slow tool's job is polled again (and
        submitted again only if it's gone); a step with nothing to show is called.
        """
        stored = await self.records.find_step(self.run_id, number, tool, arguments)
        if stored is not None:
            self.step_ids[number] = stored.id
        if stored is not None and stored.status == "completed" and stored.has_result:
            logger.info("run %s step %s: reused its stored result", self.run_id, number)
            return ToolResult(True, data=stored.result, job_id=stored.tool_job_id)
        if stored is not None and stored.status == "failed":
            logger.info("run %s step %s: reused its stored failure", self.run_id, number)
            return ToolResult(False, error=stored.error, job_id=stored.tool_job_id)
        earlier_job = stored.tool_job_id if stored is not None else None
        step_id = await self.records.step_started(self.run_id, number, node, tool, arguments)
        self.step_ids[number] = step_id

        async def keep(tool_job_id: str) -> None:
            if earlier_job is not None:
                logger.warning(
                    "run %s step %s: its tool job was gone; submitted again", self.run_id, number
                )
            await self.records.set_tool_job(step_id, tool_job_id)

        if earlier_job is not None:
            logger.info("run %s step %s: polling its earlier tool job", self.run_id, number)
        result = await call(job_id=earlier_job, on_job=keep)
        await self.records.step_finished(step_id, result)
        return result

    async def known_decision(
        self, guard: str, content_hash: str, policy_version: str
    ) -> GuardDecision | None:
        return await self.records.find_guard_decision(
            self.run_id, _guard(guard), content_hash, policy_version
        )

    async def record_decision(
        self, step: int, decision: GuardDecision, *, target: str, content_hash: str
    ) -> None:
        step_id = self.step_ids.get(step)
        if step_id is None:  # a step this worker didn't run (the run resumed after it)
            step_id = await self.records.step_id(self.run_id, step)
        await self.records.record_guard_decision(
            self.run_id, decision, target=target, content_hash=content_hash, step_id=step_id
        )


def _guard(name: str) -> Guard:
    if name not in ("injection", "claim"):
        raise ValueError(f"unknown guard {name!r}")
    return name  # type: ignore[return-value]


def run_state(final: FinalReport, ended: str | None = None) -> tuple[str, str | None]:
    """The run's final state: succeeded when the model's checked report stands.

    Otherwise ``needs_review``, with the most direct reason: what ended the run early (known to
    the worker), why the last report was refused, or the report's own summary (a refused
    request, or a first step that failed).
    """
    if final.claims and not final.model_report_rejected:
        return "succeeded", None
    if final.nothing_to_assess and not ended:
        # No such package or release: the rules' outcome is the answer, by design (DS-103).
        return "succeeded", None
    reason = ended or (final.rejections[-1] if final.rejections else None)
    if reason is None:
        reason = RULES_ONLY if final.model_report_rejected else final.summary
    return "needs_review", reason[:500]


def snapshot(
    context: WorkerContext, provider: ModelProvider, config_id: uuid.UUID | None = None
) -> dict[str, Any]:
    """The model and settings the run used (PLAN: every report records it)."""
    return {
        "provider_config_id": str(config_id) if config_id else None,
        "provider": provider.name,
        "model": provider.model,
        "profile": asdict(provider.profile),
        "token_budget": context.settings.token_budget,
        "run_seconds": context.settings.run_seconds,
    }


async def assessment_run(ctx: dict[str, Any], run_id: str) -> str:
    """The arq task: one run, by its ID. Returns how it ended (never the report itself)."""
    context: WorkerContext = ctx["context"]
    records = context.records
    try:
        job_uuid = uuid.UUID(run_id)
    except ValueError:
        logger.error("a pipeline message carried something other than a run ID")
        return "refused"
    attempt = int(ctx.get("job_try", 1))
    job = await records.load(job_uuid)
    if job is None or job.state in FINISHED_STATES:
        logger.info("run %s: already %s, nothing to do", run_id, job.state if job else "gone")
        await context.checkpointer.adelete_thread(run_id)
        return "skipped"
    if attempt > RUN_TRIES:
        logger.warning("run %s: interrupted %s times, marked failed", run_id, RUN_TRIES)
        await records.fail(job_uuid, TOO_MANY_TRIES)
        await context.checkpointer.adelete_thread(run_id)
        return "failed"
    if job.agent_credential is None:
        await records.fail(job_uuid, NO_CREDENTIAL)
        return "failed"
    try:
        provider = await run_provider(context, job.provider_config_id)
    except ConfigProblem as error:
        await records.fail(job_uuid, str(error))
        return "failed"
    logger.info("run %s started, try %s", run_id, attempt)
    if not await records.start(job_uuid, snapshot(context, provider, job.provider_config_id)):
        return "skipped"  # cancelled in the meantime
    # The time budget is per try (DS-65). A killed worker's run is handed to another only when
    # arq's claim on it lapses, after the budget plus the grace, so a budget counted from the
    # run's first start would always be used up by then. RUN_TRIES bounds the whole run.
    deadline = context.clock() + context.settings.run_seconds

    try:
        token = RunToken(
            context.settings,
            job_uuid,
            job.agent_credential,
            context.http,
            lambda sealed: records.save_credential(job_uuid, sealed),
            clock=context.clock,
        )
    except CredentialError:
        await records.fail(job_uuid, "the run's credential couldn't be opened")
        return "failed"
    control = WorkerControl(records, job_uuid, token, deadline, context.clock)
    request = RunInput(
        package=job.package, version=job.version, compare_to=job.compare_to, question=job.question
    )
    try:
        final = await run_agent(
            provider,
            context.runner_factory(context.settings, token.current),
            request,
            checkpointer=context.checkpointer,
            thread_id=run_id,
            control=control,
            token_budget=context.settings.token_budget,
        )
    except RunStopped:
        logger.info("run %s was stopped elsewhere", run_id)
        await context.checkpointer.adelete_thread(run_id)
        return "stopped"
    except Exception as error:
        # A bug, or the database gone: the details go to the log, the run says only the kind.
        logger.exception("run %s crashed", run_id)
        await records.fail(job_uuid, f"internal error ({type(error).__name__})")
        await context.checkpointer.adelete_thread(run_id)
        return "failed"
    state, reason = run_state(final, AUTHORIZATION_ENDED if token.ended else control.ended)
    written = await records.finish(job_uuid, final, state, reason)
    await context.checkpointer.adelete_thread(run_id)
    logger.info(
        "run %s %s (%s in, %s out tokens)",
        run_id,
        state if written else "ended after it was stopped",
        final.tokens_in,
        final.tokens_out,
    )
    return state if written else "stopped"


# --- Test connection for a user's setting (DS-85) ---------------------------------------------

PROBE_SECONDS = 120  # the probe's own limit; a slow first load of a local model needs a while


def cleaned(detail: str, key: str | None) -> str:
    """A probe's detail as stored and shown: never the key, at most 300 characters."""
    if key:
        detail = detail.replace(key, "[key]")
    return detail[:300]


async def probe_config(ctx: dict[str, Any], config_id: str) -> str:
    """The arq task: Test connection for one setting, by its ID. Opens the key in memory (only a
    worker can), runs the one-tool probe, and records the cleaned answer."""
    context: WorkerContext = ctx["context"]
    try:
        config_uuid = uuid.UUID(config_id)
    except ValueError:
        logger.error("a probe message carried something other than a setting's ID")
        return "refused"
    key: str | None = None
    try:
        provider = await run_provider(context, config_uuid)
        key = getattr(provider, "api_key", None)
        result = await asyncio.wait_for(run_probe(provider), PROBE_SECONDS)
        passed, detail = result.passed, f"{result.detail} ({result.seconds:g} s)"
    except ConfigProblem as error:
        passed, detail = False, str(error).replace("the run's ", "the ")
    except TimeoutError:
        passed, detail = False, f"the model didn't answer within {PROBE_SECONDS} s"
    await context.records.record_test(config_uuid, passed, cleaned(detail, key))
    logger.info("setting %s tested: %s", config_id, "passed" if passed else "failed")
    return "passed" if passed else "failed"

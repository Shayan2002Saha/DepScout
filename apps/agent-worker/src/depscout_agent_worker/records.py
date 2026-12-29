"""What an agent worker writes to Postgres, as the restricted ``depscout_agent`` role (DS-62).

Every state change is a row update, so the App API (and the user) can follow a run as it goes.
Each update is made only while the run is unfinished: once the App API has cancelled it or
stopped it at sign-out, nothing here can bring it back, and the worker learns it was stopped.
"""

import json
import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine

from depscout_agent.report import FinalReport
from depscout_agent.tools import ToolResult
from depscout_core.models import arguments_hash
from depscout_guards.policy import Guard, GuardDecision
from depscout_store.migrate import engine_url
from depscout_store.tables import FINISHED_STATES, MAX_RESULT_BYTES, Job, ProviderConfig

MAX_ERROR = 500
MAX_TARGET = 200


def args_hash(arguments: dict[str, Any]) -> str:
    """The step's idempotency key part, the same hash the MCP server logs for each call."""
    return arguments_hash(arguments)


def untrusted_paths(value: Any, path: str = "$") -> list[str]:
    """Where a result carries text written by package authors (``untrusted_content`` fields)."""
    found: list[str] = []
    if isinstance(value, dict):
        for key, item in value.items():
            here = f"{path}.{key}"
            if key == "untrusted_content":
                found.append(here)
            else:
                found.extend(untrusted_paths(item, here))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            found.extend(untrusted_paths(item, f"{path}[{index}]"))
    return found


def result_json(data: Any) -> str:
    """The result as JSON for a ``jsonb`` column: within the size cap, with no NUL characters."""
    # Postgres's jsonb refuses \u0000; a NUL in a tool result carries no meaning for the agent.
    encoded = json.dumps(data, ensure_ascii=False).replace("\\u0000", "")
    # Postgres re-renders jsonb with a few more spaces than this, so keep a margin under the cap.
    if len(encoded.encode()) > MAX_RESULT_BYTES * 0.9:
        size = len(encoded.encode())
        return json.dumps({"omitted": "the result was too large to keep", "size_bytes": size})
    return encoded


@dataclass(frozen=True)
class StoredStep:
    """A step's row from an earlier try: how it stood, and its result if it had one."""

    id: int
    status: str  # running | completed | failed
    error: str | None
    tool_job_id: str | None
    has_result: bool
    result: Any


def unfinished() -> Any:
    return Job.state.not_in(FINISHED_STATES)


class RunRecords:
    def __init__(self, engine: AsyncEngine) -> None:
        self.engine = engine
        self.session = async_sessionmaker(engine, expire_on_commit=False)

    @classmethod
    def connect(cls, url: str, pool_size: int = 5) -> "RunRecords":
        return cls(create_async_engine(engine_url(url), pool_pre_ping=True, pool_size=pool_size))

    async def close(self) -> None:
        await self.engine.dispose()

    async def load(self, run_id: uuid.UUID) -> Job | None:
        async with self.session() as session:
            return await session.get(Job, run_id)

    async def provider_config(self, config_id: uuid.UUID) -> ProviderConfig | None:
        """A run's model settings, with the sealed key (only the agent's role may read it)."""
        async with self.session() as session:
            return await session.get(ProviderConfig, config_id)

    async def record_test(self, config_id: uuid.UUID, passed: bool, detail: str) -> None:
        """A Test connection's answer for a user's setting (DS-85); ``detail`` already cleaned."""
        async with self.session.begin() as session:
            await session.execute(
                text(
                    "UPDATE provider_configs SET tested_at = now(), test_passed = :passed,"
                    " test_detail = :detail WHERE id = :id"
                ),
                {"id": config_id, "passed": passed, "detail": detail[:300]},
            )

    async def _update(self, run_id: uuid.UUID, **values: Any) -> bool:
        """Change an unfinished run; False if it's finished (cancelled, stopped) or gone."""
        async with self.session.begin() as session:
            result = await session.execute(
                update(Job)
                .where(Job.id == run_id, unfinished())
                .values(updated_at=func.now(), **values)
            )
            return int(getattr(result, "rowcount", 0) or 0) == 1

    async def start(self, run_id: uuid.UUID, snapshot: dict[str, Any]) -> bool:
        """Mark the run running. A resumed run keeps its first start time (its time budget)."""
        return await self._update(
            run_id,
            state="running",
            state_reason=None,
            started_at=func.coalesce(Job.started_at, func.now()),
            model_config_snapshot=snapshot,
        )

    async def set_state(self, run_id: uuid.UUID, state: str) -> bool:
        return await self._update(run_id, state=state)

    async def save_credential(self, run_id: uuid.UUID, sealed: bytes) -> None:
        """Keep the newest refresh token, sealed (Keycloak rotates it at each renewal)."""
        await self._update(run_id, agent_credential=sealed)

    async def is_finished(self, run_id: uuid.UUID) -> bool:
        async with self.session() as session:
            state = await session.scalar(select(Job.state).where(Job.id == run_id))
            return state is None or state in FINISHED_STATES

    async def find_step(
        self, run_id: uuid.UUID, number: int, tool: str, arguments: dict[str, Any]
    ) -> StoredStep | None:
        """What's stored for this step's key, from an earlier try of the run (DS-63)."""
        async with self.session() as session:
            row = (
                await session.execute(
                    text(
                        "SELECT s.id, s.status, s.error, s.tool_job_id,"
                        " r.step_id IS NOT NULL AS has_result, r.result"
                        " FROM job_steps s LEFT JOIN tool_results r ON r.step_id = s.id"
                        " WHERE s.job_id = :job AND s.step = :step AND s.tool = :tool"
                        " AND s.args_hash = :hash"
                    ),
                    {"job": run_id, "step": number, "tool": tool, "hash": args_hash(arguments)},
                )
            ).one_or_none()
        if row is None:
            return None
        return StoredStep(
            int(row.id), str(row.status), row.error, row.tool_job_id, bool(row.has_result),
            row.result,
        )  # fmt: skip

    async def step_started(
        self, run_id: uuid.UUID, number: int, node: str, tool: str, arguments: dict[str, Any]
    ) -> int:
        """Record a tool step as running; a step tried again (after a crash) reuses its row, and
        keeps its tool job."""
        async with self.session.begin() as session:
            step_id = await session.scalar(
                text(
                    "INSERT INTO job_steps (job_id, step, node, tool, args_hash)"
                    " VALUES (:job, :step, :node, :tool, :hash)"
                    " ON CONFLICT ON CONSTRAINT uq_job_steps_idempotency DO UPDATE"
                    " SET status = 'running', error = NULL, finished_at = NULL"
                    " RETURNING id"
                ),
                {
                    "job": run_id,
                    "step": number,
                    "node": node,
                    "tool": tool,
                    "hash": args_hash(arguments),
                },
            )
            return int(step_id)

    async def set_tool_job(self, step_id: int, tool_job_id: str) -> None:
        """Keep the step's tool job, as soon as the server hands it out (DS-63)."""
        async with self.session.begin() as session:
            await session.execute(
                text("UPDATE job_steps SET tool_job_id = :job WHERE id = :id"),
                {"id": step_id, "job": tool_job_id[:64]},
            )

    async def step_finished(self, step_id: int, result: ToolResult) -> None:
        """Record how the step ended, and what the tool returned."""
        async with self.session.begin() as session:
            await session.execute(
                text(
                    "UPDATE job_steps SET status = :status, error = :error, finished_at = now()"
                    " WHERE id = :id"
                ),
                {
                    "id": step_id,
                    "status": "completed" if result.ok else "failed",
                    "error": None if result.ok else (result.error or "failed")[:MAX_ERROR],
                },
            )
            if result.ok:
                # A resumed run reuses a kept result instead of calling again (DS-63), so a
                # step's result is written once.
                await session.execute(
                    text(
                        "INSERT INTO tool_results (step_id, result, untrusted_flags, size_bytes)"
                        " VALUES (:id, CAST(:result AS jsonb), CAST(:flags AS jsonb),"
                        " octet_length(CAST(:result AS jsonb)::text))"
                        " ON CONFLICT (step_id) DO NOTHING"
                    ),
                    {
                        "id": step_id,
                        "result": result_json(result.data),
                        "flags": json.dumps(untrusted_paths(result.data)),
                    },
                )

    async def step_id(self, run_id: uuid.UUID, number: int) -> int | None:
        """The row of a run's step by its number (a resumed run that didn't run the step)."""
        async with self.session() as session:
            found = await session.scalar(
                text("SELECT min(id) FROM job_steps WHERE job_id = :job AND step = :step"),
                {"job": run_id, "step": number},
            )
        return int(found) if found is not None else None

    async def find_guard_decision(
        self, run_id: uuid.UUID, guard: Guard, content_hash: str, policy_version: str
    ) -> GuardDecision | None:
        """A decision already made in this run for the same content and policy (DS-79): a resumed
        run uses it instead of asking the judge again."""
        async with self.session() as session:
            row = (
                await session.execute(
                    text(
                        "SELECT guard, verdict, probability, source, threshold, policy_version,"
                        " reason FROM guard_decisions WHERE job_id = :job AND guard = :guard"
                        " AND content_hash = :hash AND policy_version = :policy"
                    ),
                    {"job": run_id, "guard": guard, "hash": content_hash, "policy": policy_version},
                )
            ).one_or_none()
        return None if row is None else GuardDecision.model_validate(row._asdict())

    async def record_guard_decision(
        self,
        run_id: uuid.UUID,
        decision: GuardDecision,
        *,
        target: str,
        content_hash: str,
        step_id: int | None = None,
    ) -> None:
        """Store a guard decision with the run. The same content judged again under the same
        policy (a resumed run that judged before finding the row) keeps the first decision."""
        async with self.session.begin() as session:
            await session.execute(
                text(
                    "INSERT INTO guard_decisions (job_id, step_id, guard, target, content_hash,"
                    " verdict, probability, source, threshold, policy_version, reason) VALUES"
                    " (:job, :step, :guard, :target, :hash, :verdict, :probability, :source,"
                    " :threshold, :policy, :reason)"
                    " ON CONFLICT ON CONSTRAINT uq_guard_decisions_judged_once DO NOTHING"
                ),
                {
                    "job": run_id,
                    "step": step_id,
                    "guard": decision.guard,
                    "target": target[:MAX_TARGET],
                    "hash": content_hash,
                    "verdict": decision.verdict,
                    "probability": decision.probability,
                    "source": decision.source,
                    "threshold": decision.threshold,
                    "policy": decision.policy_version,
                    "reason": decision.reason[:MAX_ERROR] if decision.reason else None,
                },
            )

    async def finish(
        self, run_id: uuid.UUID, final: FinalReport, state: str, reason: str | None
    ) -> bool:
        """Write the report and end the run, together; False if the run had already ended."""
        async with self.session.begin() as session:
            result = await session.execute(
                update(Job)
                .where(Job.id == run_id, unfinished())
                .values(
                    state=state,
                    state_reason=reason,
                    input_tokens=final.tokens_in,
                    output_tokens=final.tokens_out,
                    finished_at=func.now(),
                    updated_at=func.now(),
                    agent_credential=None,  # a finished run keeps no credential
                )
            )
            if int(getattr(result, "rowcount", 0) or 0) != 1:
                await session.rollback()
                return False
            await session.execute(
                text(
                    "INSERT INTO reports (job_id, outcome, floor, rules_version, summary, claims,"
                    " model_report_rejected) VALUES (:job, :outcome, :floor, :rules, :summary,"
                    " CAST(:claims AS jsonb), :rejected)"
                ),
                {
                    "job": run_id,
                    "outcome": str(final.outcome),
                    "floor": str(final.floor),
                    "rules": final.rules_version[:20],
                    "summary": final.summary,
                    "claims": json.dumps([c.model_dump(mode="json") for c in final.claims]),
                    "rejected": final.model_report_rejected,
                },
            )
            return True

    async def fail(self, run_id: uuid.UUID, reason: str) -> bool:
        return await self._update(
            run_id,
            state="failed",
            state_reason=reason[:MAX_ERROR],
            finished_at=func.now(),
            agent_credential=None,
        )

"""The tables for assessment runs (DS-57; PLAN.md, "Data model").

Four tables for Phase 3: a run (``jobs``), the steps it took (``job_steps``), what each tool step
returned (``tool_results``) and the final report (``reports``); and from Phase 4, every guard
decision made during the run (``guard_decisions``, DS-79) and users' model settings with their
encrypted API keys (``provider_configs``, DS-83). The rules that must always hold are
checks in the database itself, so no caller can break them by mistake:

- a job's state is one of PLAN's lifecycle states, and a finished job holds no credential;
- a tool step is recorded at most once per ``(job_id, step, tool, args_hash)``, the idempotency
  key: a resumed run finds the earlier result instead of calling the tool again;
- a tool result is at most ``MAX_RESULT_BYTES``;
- a report's outcome is never looser than the rules' floor (ADR-0005);
- a guard decision is judged at most once per run for the same content and policy, and an
  inconclusive one has a reason and no probability.

States and outcomes are text with a check, not Postgres enum types, which are awkward to change.
"""

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    MetaData,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from depscout_core.models import OUTCOME_ORDER

# PLAN.md, "Job lifecycle": queued → running → (waiting_on_tool ↔ running) → guarding →
# succeeded | failed | needs_review | cancelled. A test checks this list against PLAN.md.
JOB_STATES = (
    "queued",
    "running",
    "waiting_on_tool",
    "guarding",
    "succeeded",
    "failed",
    "needs_review",
    "cancelled",
)
FINISHED_STATES = ("succeeded", "failed", "needs_review", "cancelled")
STEP_STATUSES = ("running", "completed", "failed")
MAX_RESULT_BYTES = 1024 * 1024
MAX_QUESTION_LENGTH = 2000
# The guards' vocabulary (depscout_guards.policy and .judge; a test in the agent worker checks
# they match, since the store doesn't depend on the guards).
GUARDS = ("injection", "claim")
GUARD_VERDICTS = ("pass", "flag", "inconclusive")
GUARD_SOURCES = ("logprobs", "stated")
# Settings are the instance's, managed by admins and picked by every user (DS-85); team and user
# scopes are kept for later.
CONFIG_SCOPES = ("instance", "team", "user")
INSTANCE_OWNER = "instance"  # an instance setting's owner
SCHEMA_LANGGRAPH = "langgraph"  # LangGraph's checkpointer keeps its own tables there (DS-62)


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(str(v)) for v in values)})"


def _rank(column: str) -> str:
    whens = " ".join(f"WHEN '{o}' THEN {i}" for i, o in enumerate(OUTCOME_ORDER))
    return f"(CASE {column} {whens} END)"


class Base(DeclarativeBase):
    # Named constraints, so migrations can refer to them and the names never depend on luck.
    metadata = MetaData(
        naming_convention={
            "ix": "ix_%(table_name)s_%(column_0_N_name)s",
            "uq": "uq_%(table_name)s_%(constraint_name)s",
            "ck": "ck_%(table_name)s_%(constraint_name)s",
            "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
            "pk": "pk_%(table_name)s",
        }
    )


class Job(Base):
    """One assessment run: who asked, what, where it stands, and what it cost."""

    __tablename__ = "jobs"

    # Also LangGraph's thread_id, so a resumed run finds its checkpoints (ADR-0006).
    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()
    )
    owner_sub: Mapped[str] = mapped_column(String(255))  # the Keycloak user's `sub`
    # The owner's username when they submitted (`preferred_username`), so a team admin can find a
    # member's runs by name (DS-93). Runs from before DS-93 have none.
    owner_username: Mapped[str | None] = mapped_column(String(255))
    # The owner's teams when they submitted: an admin of any of them may see the run (§5.9).
    owner_teams: Mapped[list[str]] = mapped_column(
        ARRAY(String(255)), server_default=text("'{}'::varchar[]")
    )
    # A fingerprint (SHA-256) of the Keycloak sign-in the run came from: signing out of the web
    # app stops that sign-in's runs (DS-59).
    session_ref: Mapped[str | None] = mapped_column(String(64))
    package: Mapped[str] = mapped_column(String(255))
    version: Mapped[str | None] = mapped_column(String(100))
    compare_to: Mapped[str | None] = mapped_column(String(100))
    question: Mapped[str | None] = mapped_column(Text)
    state: Mapped[str] = mapped_column(String(32), server_default="queued")
    state_reason: Mapped[str | None] = mapped_column(Text)
    # The model and settings the run used, copied at creation (PLAN: every report records it).
    model_config_snapshot: Mapped[dict[str, Any]] = mapped_column(
        JSONB, server_default=text("'{}'::jsonb")
    )
    input_tokens: Mapped[int] = mapped_column(Integer, server_default="0")
    output_tokens: Mapped[int] = mapped_column(Integer, server_default="0")
    cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(12, 6))  # none for a local model
    # The user's own model settings for this run (DS-83); none means the instance's default.
    provider_config_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("provider_configs.id")
    )
    # The agent's refresh token, encrypted with a key the database doesn't hold (DS-53). Kept
    # only while the run is unfinished: a check makes sure a finished run holds none.
    agent_credential: Mapped[bytes | None] = mapped_column(LargeBinary)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint(_in("state", JOB_STATES), name="state"),
        CheckConstraint(
            f"NOT ({_in('state', FINISHED_STATES)}) OR "
            "(finished_at IS NOT NULL AND agent_credential IS NULL)",
            name="finished",
        ),
        CheckConstraint(
            f"question IS NULL OR char_length(question) <= {MAX_QUESTION_LENGTH}", name="question"
        ),
        CheckConstraint("input_tokens >= 0 AND output_tokens >= 0", name="tokens"),
        Index(None, "owner_sub", "created_at"),
        Index(None, "owner_teams", postgresql_using="gin"),
        Index(None, "session_ref"),
        Index(None, "state"),
        Index(None, "provider_config_id"),
    )


class JobStep(Base):
    """One step of a run: a graph node, and for a tool call, which tool with which arguments."""

    __tablename__ = "job_steps"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    job_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("jobs.id", ondelete="CASCADE")
    )
    step: Mapped[int] = mapped_column(Integer)
    node: Mapped[str] = mapped_column(String(64))
    tool: Mapped[str | None] = mapped_column(String(64))
    args_hash: Mapped[str | None] = mapped_column(String(64))  # SHA-256 of the canonical arguments
    # The tool job behind a slow tool's step, stored as soon as the server hands it out: a resumed
    # run polls the same job instead of submitting a new one (DS-63).
    tool_job_id: Mapped[str | None] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16), server_default="running")
    error: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        # The idempotency key (PLAN.md, "Failure handling"). Steps that call no tool have no
        # tool and no hash, and Postgres never treats two NULLs as equal, so only tool calls
        # are limited to one each.
        UniqueConstraint("job_id", "step", "tool", "args_hash", name="idempotency"),
        CheckConstraint("step >= 0", name="step"),
        CheckConstraint("(tool IS NULL) = (args_hash IS NULL)", name="tool_has_hash"),
        CheckConstraint("args_hash IS NULL OR args_hash ~ '^[0-9a-f]{64}$'", name="args_hash"),
        CheckConstraint(_in("status", STEP_STATUSES), name="status"),
    )


class ToolResult(Base):
    """What a tool step returned, kept so a resumed run reuses it instead of calling again."""

    __tablename__ = "tool_results"

    step_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("job_steps.id", ondelete="CASCADE"), primary_key=True
    )
    result: Mapped[Any] = mapped_column(JSONB)
    # Which parts carry text written by package authors (untrusted_content), for the agent.
    untrusted_flags: Mapped[list[str]] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    size_bytes: Mapped[int] = mapped_column(Integer)

    __table_args__ = (
        CheckConstraint(
            f"size_bytes = octet_length(result::text) AND size_bytes <= {MAX_RESULT_BYTES}",
            name="size",
        ),
    )


class Report(Base):
    """A run's report: the outcome, the rules' floor it may not go below, and the claims."""

    __tablename__ = "reports"

    job_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("jobs.id", ondelete="CASCADE"), primary_key=True
    )
    outcome: Mapped[str] = mapped_column(String(32))
    floor: Mapped[str] = mapped_column(String(32))  # assess_package's outcome (ADR-0005)
    rules_version: Mapped[str] = mapped_column(String(20))
    summary: Mapped[str] = mapped_column(Text)
    # Each claim names the step IDs of its evidence.
    claims: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    # The model's report was rejected twice and the run ended on the rules' own reasons.
    model_report_rejected: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        CheckConstraint(_in("outcome", tuple(OUTCOME_ORDER)), name="outcome"),
        CheckConstraint(_in("floor", tuple(OUTCOME_ORDER)), name="floor"),
        # The last line of defence for ADR-0005; the output guard is the first.
        CheckConstraint(f"{_rank('outcome')} >= {_rank('floor')}", name="not_below_floor"),
        CheckConstraint("jsonb_typeof(claims) = 'array'", name="claims"),
    )


class GuardDecision(Base):
    """One guard decision during a run (ADR-0007): what was judged, the verdict and why.

    The judged text isn't stored, only its hash: it is already in ``tool_results`` or the report.
    The hash, the guard and the policy version identify a decision within its run, so a resumed
    run looks the decision up instead of asking the judge again.
    """

    __tablename__ = "guard_decisions"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    job_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("jobs.id", ondelete="CASCADE")
    )
    # The step whose result (injection) or evidence (claim) was judged.
    step_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("job_steps.id", ondelete="CASCADE")
    )
    guard: Mapped[str] = mapped_column(String(16))
    target: Mapped[str] = mapped_column(String(200))  # "$.readme.untrusted_content", "claim 2"
    content_hash: Mapped[str] = mapped_column(String(64))  # SHA-256 of what the judge was sent
    verdict: Mapped[str] = mapped_column(String(16))
    probability: Mapped[float | None] = mapped_column(Float)  # P(yes) for the guard's question
    source: Mapped[str | None] = mapped_column(String(16))
    threshold: Mapped[float] = mapped_column(Float)
    policy_version: Mapped[str] = mapped_column(String(20))
    reason: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        UniqueConstraint("job_id", "guard", "content_hash", "policy_version", name="judged_once"),
        CheckConstraint(_in("guard", GUARDS), name="guard"),
        CheckConstraint(_in("verdict", GUARD_VERDICTS), name="verdict"),
        CheckConstraint(f"source IS NULL OR {_in('source', GUARD_SOURCES)}", name="source"),
        CheckConstraint("content_hash ~ '^[0-9a-f]{64}$'", name="content_hash"),
        CheckConstraint("probability IS NULL OR probability BETWEEN 0 AND 1", name="probability"),
        CheckConstraint("threshold BETWEEN 0 AND 1", name="threshold"),
        CheckConstraint("(probability IS NULL) = (source IS NULL)", name="probability_has_source"),
        # No answer is never a pass: inconclusive exactly when there's no probability; with a
        # reason.
        CheckConstraint(
            "(verdict = 'inconclusive') = (probability IS NULL)", name="inconclusive_has_no_answer"
        ),
        CheckConstraint(
            "verdict <> 'inconclusive' OR reason IS NOT NULL", name="inconclusive_has_reason"
        ),
        Index(None, "job_id", "id"),
    )


class ProviderConfig(Base):
    """A model to run assessments with: provider, model, address and, encrypted, an API key.

    The key is sealed with envelope encryption (``depscout_store.secrets``): ``encrypted_key`` is
    the key under a per-row data key, ``data_key_wrapped`` that data key under the master key,
    which the database never holds. Only the key's last four characters are kept in the clear.
    """

    __tablename__ = "provider_configs"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()
    )
    scope: Mapped[str] = mapped_column(String(16))
    owner: Mapped[str] = mapped_column(String(255))  # "instance" (or a team or a user, later)
    label: Mapped[str] = mapped_column(String(100))
    provider: Mapped[str] = mapped_column(String(32))
    model: Mapped[str] = mapped_column(String(200))
    base_url: Mapped[str | None] = mapped_column(String(500))  # from the instance's allowlist
    encrypted_key: Mapped[bytes | None] = mapped_column(LargeBinary)
    data_key_wrapped: Mapped[bytes | None] = mapped_column(LargeBinary)
    master_key_id: Mapped[str | None] = mapped_column(String(16))
    key_last4: Mapped[str | None] = mapped_column(String(4))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    # Test connection (DS-85): asked for by the App API, answered by an agent worker (only it can
    # open the key). The detail is cleaned of the key and of providers' own error text.
    test_requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    tested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    test_passed: Mapped[bool | None] = mapped_column(Boolean)
    test_detail: Mapped[str | None] = mapped_column(String(300))
    created_by: Mapped[str | None] = mapped_column(String(255))  # the admin who added it (DS-85)

    __table_args__ = (
        CheckConstraint(_in("scope", CONFIG_SCOPES), name="scope"),
        # A key is all four parts or none: never an encrypted key without what opens it.
        CheckConstraint(
            "(encrypted_key IS NULL) = (data_key_wrapped IS NULL)"
            " AND (encrypted_key IS NULL) = (master_key_id IS NULL)"
            " AND (encrypted_key IS NULL) = (key_last4 IS NULL)",
            name="key_parts",
        ),
        Index(None, "owner", "created_at"),
    )

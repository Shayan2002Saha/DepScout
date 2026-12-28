"""Assessment runs through the App API: submit, follow, cancel, read, and stop (DS-59)."""

import hashlib
import secrets
import uuid
from collections.abc import Iterator

import pytest
from api_testing import (
    DEV_ADMIN,
    DEV_USER,
    OUTSIDER,
    RUN_KEY,
    FakeAgent,
    RunsHarness,
    harness,
    harness_with_runs,
)
from store_testing import as_user, empty_database

from depscout_api.runs import CANCELLED, NOT_QUEUED, SIGN_IN_ENDED, SIGNED_OUT
from depscout_store.credentials import open_sealed
from depscout_store.migrate import apply_roles, upgrade

pytestmark = pytest.mark.postgres


@pytest.fixture
def db_url() -> Iterator[str]:
    with empty_database() as url:
        upgrade(url)
        yield url


@pytest.fixture
def h(db_url: str) -> Iterator[RunsHarness]:
    yield from harness_with_runs(db_url)


# --- Submitting -----------------------------------------------------------------------------


def test_a_submitted_run_is_written_then_queued_with_only_its_id(h: RunsHarness) -> None:
    h.sign_in()
    response = h.submit(question="Is it safe to use?")
    assert response.status_code == 202
    run = response.json()
    assert run["state"] == "queued" and run["package"] == "idna" and run["mine"] is True
    assert h.queue.queued == [uuid.UUID(run["id"])]  # the ID, nothing else
    row = FakeAgent(h.db_url).row(h.queue.queued[0])
    assert row.owner_sub == "user-1" and row.owner_teams == ["dev"]
    assert row.question == "Is it safe to use?"


def test_the_agents_credential_is_exchanged_sealed_and_never_shown(h: RunsHarness) -> None:
    h.sign_in()
    h.submit()
    exchange = h.keycloak.exchanges[0]
    assert exchange["audience"] == "depscout-mcp"
    assert exchange["requested_token_type"].endswith(":refresh_token")
    assert "assess:run" in exchange["scope"].split()
    run_id = h.queue.queued[0]
    row = FakeAgent(h.db_url).row(run_id)
    agent_token = h.keycloak.agent_tokens[0]
    assert row.agent_credential is not None
    assert agent_token.encode() not in row.agent_credential  # sealed, not stored as is
    assert open_sealed(RUN_KEY, run_id, row.agent_credential) == agent_token
    h.request("GET", f"/app/api/runs/{run_id}")
    h.request("GET", "/app/api/runs")
    assert h.leaked_tokens() == []  # no token, of the web app or the agent, reached the browser


def test_a_run_remembers_the_sign_in_it_came_from(h: RunsHarness) -> None:
    h.sign_in()
    h.submit()
    sid = next(iter(h.keycloak.refresh_tokens.values()))["sid"]
    row = FakeAgent(h.db_url).row(h.queue.queued[0])
    assert row.session_ref == hashlib.sha256(sid.encode()).hexdigest()


@pytest.mark.parametrize(
    "body",
    [
        {"name": "not a name!"},
        {"name": "idna", "version": "x y"},
        {"name": "idna", "question": "q" * 2001},
    ],
)
def test_bad_requests_are_refused_before_anything_is_done(
    h: RunsHarness, body: dict[str, str]
) -> None:
    h.sign_in()
    response = h.request("POST", "/app/api/runs", json=body, headers={"x-csrf-token": h.csrf()})
    assert response.status_code == 422
    assert h.keycloak.exchanges == [] and h.queue.queued == []


def test_submitting_needs_the_csrf_token(h: RunsHarness) -> None:
    h.sign_in()
    assert h.request("POST", "/app/api/runs", json={"name": "idna"}).status_code == 403
    assert h.queue.queued == []


def test_a_user_may_have_only_a_few_unfinished_runs(db_url: str) -> None:
    for h in harness_with_runs(db_url, active_runs=2):
        h.sign_in()
        assert [h.submit().status_code for _ in range(3)] == [202, 202, 429]
        assert "2 unfinished runs" in h.responses[-1].json()["detail"]
        first = h.queue.queued[0]
        h.request("POST", f"/app/api/runs/{first}/cancel", headers={"x-csrf-token": h.csrf()})
        assert h.submit().status_code == 202  # one finished: room for another


def test_submitting_is_limited_per_minute(db_url: str) -> None:
    for h in harness_with_runs(db_url, runs_per_minute=2, active_runs=10):
        h.sign_in()
        assert [h.submit().status_code for _ in range(3)] == [202, 202, 429]
        assert int(h.responses[-1].headers["retry-after"]) >= 1


def test_if_the_exchange_is_refused_nothing_is_written(h: RunsHarness) -> None:
    h.sign_in()
    h.keycloak.ended = True  # e.g. signed out on the account page a moment ago
    assert h.submit().status_code == 401
    assert h.queue.queued == []
    assert h.request("GET", "/app/api/runs").status_code in (200, 401)


def test_a_run_that_couldnt_be_queued_fails_at_once_and_keeps_no_credential(h: RunsHarness) -> None:
    h.sign_in()
    h.queue.fail = True
    assert h.submit().status_code == 503
    run = h.request("GET", "/app/api/runs").json()[0]
    assert run["state"] == "failed" and run["state_reason"] == NOT_QUEUED
    row = FakeAgent(h.db_url).row(uuid.UUID(run["id"]))
    assert row.agent_credential is None


def test_without_a_database_runs_are_unavailable() -> None:
    for h in harness():
        h.sign_in()
        response = h.request("GET", "/app/api/runs")
        assert response.status_code == 503


# --- Following a run, as a fake agent moves it ----------------------------------------------


def test_a_run_moves_through_plans_states_and_its_steps_show(h: RunsHarness) -> None:
    h.sign_in()
    run_id = uuid.UUID(h.submit().json()["id"])
    agent = FakeAgent(h.db_url)
    seen = [h.request("GET", f"/app/api/runs/{run_id}").json()["state"]]
    agent.step(run_id, 0, "assess_package", "assess_package")
    for state in ("running", "waiting_on_tool", "running", "guarding", "succeeded"):
        agent.move(run_id, state)
        seen.append(h.request("GET", f"/app/api/runs/{run_id}").json()["state"])
    assert seen == ["queued", "running", "waiting_on_tool", "running", "guarding", "succeeded"]
    detail = h.request("GET", f"/app/api/runs/{run_id}").json()
    assert detail["steps"][0]["tool"] == "assess_package"
    assert detail["started_at"] and detail["finished_at"]


def test_guard_decisions_show_with_the_run_without_the_judged_text(h: RunsHarness) -> None:
    h.sign_in()
    run_id = uuid.UUID(h.submit().json()["id"])
    agent = FakeAgent(h.db_url)
    assert h.request("GET", f"/app/api/runs/{run_id}").json()["guard_decisions"] == []
    agent.step(run_id, 0, "assess_package", "assess_package")
    agent.guard_decision(run_id, 0)
    agent.guard_decision(run_id, None, guard="claim", target="claim 0", content_hash="b" * 64,
                         verdict="inconclusive", probability=None, source=None, threshold=0.5,
                         reason="the judge call failed (ConnectError)")  # fmt: skip
    decisions = h.request("GET", f"/app/api/runs/{run_id}").json()["guard_decisions"]
    assert [(d["step"], d["guard"], d["verdict"]) for d in decisions] == [
        (0, "injection", "flag"),
        (None, "claim", "inconclusive"),
    ]
    assert decisions[0]["probability"] == 0.87 and decisions[0]["policy_version"] == "v1"
    assert decisions[1]["reason"] == "the judge call failed (ConnectError)"
    assert all("content_hash" not in d and "text" not in d for d in decisions)


def test_the_report_appears_once_the_agent_writes_it(h: RunsHarness) -> None:
    h.sign_in()
    run_id = uuid.UUID(h.submit().json()["id"])
    response = h.request("GET", f"/app/api/runs/{run_id}/report")
    assert response.status_code == 404 and "no report yet" in response.json()["detail"]
    agent = FakeAgent(h.db_url)
    agent.report(run_id, "avoid", "adopt_with_caution")
    agent.move(run_id, "succeeded")
    report = h.request("GET", f"/app/api/runs/{run_id}/report").json()
    assert report["outcome"] == "avoid" and report["floor"] == "adopt_with_caution"
    assert report["claims"] == [{"statement": "s", "steps": [1]}]
    assert h.request("GET", f"/app/api/runs/{run_id}").json()["has_report"] is True


def test_runs_are_listed_newest_first_in_pages(db_url: str) -> None:
    for h in harness_with_runs(db_url, active_runs=10, runs_per_minute=10):
        h.sign_in()
        ids = [h.submit(name=f"pkg{i}").json()["id"] for i in range(3)]
        page = h.request("GET", "/app/api/runs", params={"limit": 2}).json()
        assert [r["id"] for r in page] == [ids[2], ids[1]]
        rest = h.request("GET", "/app/api/runs",
                         params={"limit": 2, "before": page[-1]["created_at"]}).json()  # fmt: skip
        assert [r["id"] for r in rest] == [ids[0]]


# --- Who may see and cancel -----------------------------------------------------------------


def test_someone_else_is_told_there_is_no_such_run(h: RunsHarness) -> None:
    h.sign_in()
    run_id = h.submit().json()["id"]
    with h.browser() as other:
        other.sign_in(OUTSIDER)
        csrf = other.csrf()
        for method, path in (("GET", f"/app/api/runs/{run_id}"),
                             ("GET", f"/app/api/runs/{run_id}/report"),
                             ("POST", f"/app/api/runs/{run_id}/cancel")):  # fmt: skip
            response = other.request(method, path, headers={"x-csrf-token": csrf})
            assert response.status_code == 404
            assert response.json()["detail"] == "no run with this ID"
        assert other.request("GET", "/app/api/runs").json() == []
    random_id = "00000000-0000-4000-8000-" + secrets.token_hex(6)
    assert h.request("GET", f"/app/api/runs/{random_id}").json()["detail"] == "no run with this ID"


def test_a_team_admin_sees_members_runs_but_cannot_cancel_them(h: RunsHarness) -> None:
    h.sign_in(DEV_USER)
    run_id = h.submit().json()["id"]
    with h.browser() as admin:
        admin.sign_in(DEV_ADMIN)
        listed = admin.request("GET", "/app/api/runs").json()
        assert [r["id"] for r in listed] == [run_id] and listed[0]["mine"] is False
        assert admin.request("GET", f"/app/api/runs/{run_id}").status_code == 200
        response = admin.request("POST", f"/app/api/runs/{run_id}/cancel",
                                 headers={"x-csrf-token": admin.csrf()})  # fmt: skip
        assert response.status_code == 403


def test_the_owner_cancels_and_the_credential_goes(h: RunsHarness) -> None:
    h.sign_in()
    run_id = h.submit().json()["id"]
    response = h.request(
        "POST", f"/app/api/runs/{run_id}/cancel", headers={"x-csrf-token": h.csrf()}
    )
    assert response.status_code == 200
    assert response.json()["state"] == "cancelled" and response.json()["state_reason"] == CANCELLED
    row = FakeAgent(h.db_url).row(h.queue.queued[0])
    assert row.agent_credential is None and row.finished_at is not None
    again = h.request("POST", f"/app/api/runs/{run_id}/cancel", headers={"x-csrf-token": h.csrf()})
    assert again.status_code == 409  # already finished


# --- Signing out stops the sign-in's runs ---------------------------------------------------


def test_signing_out_stops_the_runs_of_that_sign_in_only(h: RunsHarness) -> None:
    h.sign_in()
    here = h.submit().json()["id"]
    with h.browser() as elsewhere:
        elsewhere.sign_in()  # the same person, another browser: another sign-in
        there = elsewhere.submit().json()["id"]
        h.request("POST", "/app/logout", headers={"x-csrf-token": h.csrf()})
        runs = {r["id"]: r for r in elsewhere.request("GET", "/app/api/runs").json()}
    assert runs[here]["state"] == "needs_review" and runs[here]["state_reason"] == SIGNED_OUT
    assert runs[there]["state"] == "queued"  # started from the other browser: untouched
    agent = FakeAgent(h.db_url)
    rows = {str(r.id): r for r in (agent.row(uuid.UUID(i)) for i in (here, there))}
    assert rows[here].agent_credential is None and rows[there].agent_credential is not None


def test_when_the_sign_in_ends_at_keycloak_its_runs_stop(h: RunsHarness) -> None:
    h.sign_in()
    run_id = h.submit().json()["id"]
    h.keycloak.ended = True
    h.clock.now += 300  # the next request renews, and Keycloak refuses
    assert h.request("GET", "/app/api/runs").status_code == 401
    row = FakeAgent(h.db_url).row(uuid.UUID(run_id))
    assert row.state == "needs_review" and row.state_reason == SIGN_IN_ENDED
    assert row.agent_credential is None


def test_finished_runs_are_left_alone_on_sign_out(h: RunsHarness) -> None:
    h.sign_in()
    run_id = uuid.UUID(h.submit().json()["id"])
    FakeAgent(h.db_url).move(run_id, "succeeded")
    h.request("POST", "/app/logout", headers={"x-csrf-token": h.csrf()})
    assert FakeAgent(h.db_url).row(run_id).state == "succeeded"


# --- As the API's own database role ---------------------------------------------------------


def test_everything_works_as_the_restricted_api_role(db_url: str) -> None:
    password = secrets.token_urlsafe(24)
    apply_roles(db_url, {"DEPSCOUT_DB_API_PASSWORD": password})
    for h in harness_with_runs(as_user(db_url, "depscout_api", password)):
        h.sign_in()
        run_id = h.submit().json()["id"]
        assert h.request("GET", f"/app/api/runs/{run_id}").status_code == 200
        assert h.request("GET", f"/app/api/runs/{run_id}/report").status_code == 404
        cancel = h.request(
            "POST", f"/app/api/runs/{run_id}/cancel", headers={"x-csrf-token": h.csrf()}
        )
        assert cancel.status_code == 200
        h.submit()
        assert (
            h.request("POST", "/app/logout", headers={"x-csrf-token": h.csrf()}).status_code == 200
        )

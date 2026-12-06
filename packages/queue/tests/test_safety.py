"""The JSON-only rules of ADR-0003, checked without Redis: no pickle, masked errors, TLS checks."""

import ast
import asyncio
import pickle
from datetime import timedelta
from pathlib import Path

import pytest
from arq.worker import JobExecutionFailed

from depscout_core.jobs import DEFAULT_TTL
from depscout_queue.connection import redis_settings, redis_url
from depscout_queue.keys import QUEUE_LIMIT, RECORD_TTL
from depscout_queue.serialization import ERROR_KEY, dumps, loads
from depscout_queue.worker import ARQ_GRACE, DEFAULT_LIMIT, TIME_LIMITS

ROOT = Path(__file__).parents[3]
SOURCES = [*ROOT.glob("packages/*/src/**/*.py"), *ROOT.glob("apps/*/src/**/*.py")]


class Exploit:
    """A pickle that would create a marker file when unpickled."""

    def __init__(self, marker: Path) -> None:
        self.marker = marker

    def __reduce__(self) -> tuple[object, tuple[str]]:
        return (Path.touch, (str(self.marker),))


# --- JSON, never pickle ---------------------------------------------------------------------


def test_json_goes_in_and_out() -> None:
    value = {"ok": True, "result": {"name": "demo", "score": [1, 2]}}
    assert loads(dumps(value)) == value


def test_a_pickle_is_refused_without_being_unpickled(tmp_path: Path) -> None:
    marker = tmp_path / "pwned"
    with pytest.raises(ValueError, match="isn't JSON"):
        loads(pickle.dumps(Exploit(marker)))
    assert not marker.exists()


@pytest.mark.parametrize(
    ("error", "kind", "message"),
    [
        (TimeoutError(), "timeout", "did not finish within its time limit"),
        (asyncio.CancelledError(), "shutdown", "cancelled"),
        (JobExecutionFailed("max 2 retries exceeded"), "error", "gave up after too many tries"),
        (JobExecutionFailed("job expired"), "timeout", "no worker picked this job up in time"),
        (ValueError("text from /home/x/secret-package"), "error", "internal error (ValueError)"),
    ],
)
def test_exceptions_are_stored_masked(error: BaseException, kind: str, message: str) -> None:
    stored = loads(dumps({"s": False, "r": error}))
    assert stored["r"] == {ERROR_KEY: {"kind": kind, "message": message}}
    assert "secret-package" not in dumps({"r": error}).decode()


def test_other_objects_are_refused() -> None:
    with pytest.raises(TypeError, match="can't be stored as JSON"):
        dumps({"r": object()})


# --- Only one place makes arq Jobs, and every arq connection reads JSON ----------------------


def _calls(name: str) -> list[tuple[Path, ast.Call]]:
    found = []
    for path in SOURCES:
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call):
                func = node.func
                called = func.id if isinstance(func, ast.Name) else getattr(func, "attr", None)
                if called == name:
                    found.append((path, node))
    return found


def _imports_from_arq(path: Path, name: str) -> bool:
    """Whether ``name`` in this file is arq's (``from arq... import name``)."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return any(
        isinstance(node, ast.ImportFrom)
        and (node.module or "").split(".")[0] == "arq"
        and any(alias.name == name and alias.asname is None for alias in node.names)
        for node in ast.walk(tree)
    )


def test_arq_jobs_are_made_in_one_place_only() -> None:
    """arq's Job reads with pickle unless given a deserializer; only _arq_job makes one.

    Only arq's ``Job`` counts: the store's ``Job`` (a run's database row, DS-57) shares the name.
    """
    places = [(path, call) for path, call in _calls("Job") if _imports_from_arq(path, "Job")]
    assert [path.name for path, _ in places] == ["runner.py"]
    ((_, call),) = places
    assert any(k.arg == "_deserializer" for k in call.keywords)


@pytest.mark.parametrize("name", ["create_pool", "Worker"])
def test_every_arq_connection_reads_and_writes_json(name: str) -> None:
    places = _calls(name)
    assert places, f"no {name}(...) found"
    for path, call in places:
        keywords = {k.arg for k in call.keywords}
        assert {"job_serializer", "job_deserializer"} <= keywords, f"{path.name}: {name} pickles"


# --- Connecting -----------------------------------------------------------------------------


def test_tls_always_checks_the_host_name(tmp_path: Path) -> None:
    ca = tmp_path / "ca.pem"
    settings = redis_settings("rediss://depscout:secret@redis.example:6380/0", str(ca))
    assert settings.ssl and settings.ssl_check_hostname
    assert settings.ssl_cert_reqs == "required" and settings.ssl_ca_certs == str(ca)


def test_plain_redis_on_a_private_network() -> None:
    settings = redis_settings("redis://depscout:secret@redis:6379/0")
    assert not settings.ssl
    assert (settings.host, settings.username, settings.password) == ("redis", "depscout", "secret")


def test_a_bad_address_is_refused_without_repeating_it() -> None:
    with pytest.raises(ValueError, match="redis:// or rediss://") as caught:
        redis_settings("http://user:hunter2@redis:6379")
    assert "hunter2" not in str(caught.value)


def test_the_address_comes_from_the_environment() -> None:
    assert redis_url({}) is None
    assert redis_url({"DEPSCOUT_REDIS_URL": " redis://redis:6379/0 "}) == "redis://redis:6379/0"


# --- How long things are kept ---------------------------------------------------------------


def test_a_job_record_outlives_the_longest_possible_job_and_its_result() -> None:
    """Otherwise its owner would be told "no job with this ID" while the result still exists."""
    longest_limit = max([*TIME_LIMITS.values(), DEFAULT_LIMIT]) + ARQ_GRACE
    claim = timedelta(seconds=longest_limit + 10)  # arq: the longest limit plus 10 seconds
    # Three queue waits (first pickup, and after each of two crashed workers), two lapsed claims,
    # then the result, kept for an hour.
    longest = 3 * QUEUE_LIMIT + 2 * claim + timedelta(seconds=DEFAULT_TTL)
    assert longest < RECORD_TTL

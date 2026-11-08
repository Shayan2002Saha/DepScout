"""TLS to Redis: the certificate must name the host DepScout connected to (ADR-0003).

Needs the throwaway TLS Redis from scripts/start_test_redis_tls.sh, whose certificate names only
"localhost". Skipped without it, unless DEPSCOUT_REQUIRE_REDIS=1 (as in CI).
"""

import dataclasses
import os

import pytest
from arq.connections import create_pool

from depscout_queue.connection import redis_settings
from depscout_queue.serialization import dumps, loads

pytestmark = [pytest.mark.anyio, pytest.mark.redis_tls]


def tls_redis() -> tuple[str, str]:
    url = os.environ.get("DEPSCOUT_TEST_REDIS_TLS_URL", "").strip()
    ca = os.environ.get("DEPSCOUT_TEST_REDIS_TLS_CA", "").strip()
    if not (url and ca):
        if os.environ.get("DEPSCOUT_REQUIRE_REDIS"):
            pytest.fail("DEPSCOUT_REQUIRE_REDIS is set but the TLS Redis isn't")
        pytest.skip("no TLS Redis (run scripts/start_test_redis_tls.sh)")
    return url, ca


async def ping(settings: object) -> bool:
    pool = await create_pool(settings, job_serializer=dumps, job_deserializer=loads)  # type: ignore[arg-type]
    try:
        return bool(await pool.ping())
    finally:
        await pool.aclose()


async def test_the_name_in_the_certificate_connects() -> None:
    url, ca = tls_redis()
    assert await ping(redis_settings(url, ca))


async def test_a_name_the_certificate_doesnt_list_is_refused() -> None:
    url, ca = tls_redis()
    other_name = url.replace("localhost", "127.0.0.1")  # same server, a name not in its certificate
    settings = dataclasses.replace(redis_settings(other_name, ca), conn_retries=0)
    with pytest.raises(Exception, match=r"(?i)hostname|certificate|match"):
        await ping(settings)


async def test_without_the_check_the_same_connection_would_be_accepted() -> None:
    """arq's default: proves the test above detects the difference, not something else."""
    url, ca = tls_redis()
    other_name = url.replace("localhost", "127.0.0.1")
    unchecked = dataclasses.replace(redis_settings(other_name, ca), ssl_check_hostname=False)
    assert await ping(unchecked)

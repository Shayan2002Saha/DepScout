"""Run the App API: ``depscout-api`` (settings from the environment; see ``settings``).

Logs go to stderr. Uvicorn's own access log is off: it would write each request's query string,
and the sign-in callback's query carries the login code. The app logs method, path and status.
"""

import logging
import os
import sys

import httpx
import uvicorn
from arq.connections import ArqRedis, create_pool

from depscout_api.app import create_app
from depscout_api.oidc import Oidc
from depscout_api.providers import ConfigPolicy
from depscout_api.runs import ArqRunQueue, RunQueue, RunStore
from depscout_api.sessions import MemoryStore, RawStore, RedisStore, Sealer, Sessions
from depscout_api.settings import ApiSettings, SettingsError
from depscout_core.ratelimit import Counter, MemoryCounter
from depscout_queue.connection import CA_ENV_VAR, redis_settings
from depscout_queue.ratelimit import RedisCounter
from depscout_queue.serialization import dumps, loads

logger = logging.getLogger("depscout_api")


def main() -> None:
    logging.basicConfig(
        stream=sys.stderr,
        level=os.environ.get("DEPSCOUT_LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        force=True,
    )
    try:
        settings = ApiSettings.from_env()
    except SettingsError as error:
        logger.error("can't start: %s", error)
        sys.exit(2)

    store: RawStore
    limiter: Counter
    if settings.redis_url:
        try:
            redis = redis_settings(settings.redis_url, os.environ.get(CA_ENV_VAR) or None)
        except ValueError as error:
            logger.error("can't start: %s", error)
            sys.exit(2)
        pool: ArqRedis | None = None

        async def connection() -> ArqRedis:
            nonlocal pool
            if pool is None:
                # JSON, never pickle, like every DepScout connection (ADR-0003).
                pool = await create_pool(redis, job_serializer=dumps, job_deserializer=loads)
            return pool

        store, limiter = RedisStore(connection), RedisCounter(connection)
        queue: RunQueue | None = ArqRunQueue(connection)
    else:
        logger.warning("no DEPSCOUT_REDIS_URL: sessions kept in memory (one App API copy only)")
        store, limiter = MemoryStore(), MemoryCounter()
        queue = None

    runs = RunStore.connect(settings.database_url) if settings.database_url else None
    if runs is None or queue is None:
        logger.warning("runs are off: they need DEPSCOUT_DATABASE_URL and DEPSCOUT_REDIS_URL")

    http = httpx.AsyncClient(timeout=httpx.Timeout(10, connect=5))
    app = create_app(settings, Sessions(store, Sealer(settings.secret_key)), Oidc(settings, http),
                     limiter, runs=runs, queue=queue, policy=ConfigPolicy.from_env())  # fmt: skip
    port = int(os.environ.get("DEPSCOUT_API_PORT", "8000"))
    uvicorn.run(app, host="0.0.0.0", port=port, access_log=False, log_config=None)  # noqa: S104


if __name__ == "__main__":
    main()

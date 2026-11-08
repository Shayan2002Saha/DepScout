"""How DepScout connects to Redis: from ``DEPSCOUT_REDIS_URL``, with TLS hostname checking on.

The address is ``redis://user:password@host:6379/0``, or ``rediss://...`` for TLS. With TLS, arq
encrypts but by default doesn't check that the server's certificate names the host it connected
to, so anyone holding any certificate from the same authority could pose as Redis. DepScout
always turns that check on (ADR-0003), and a test proves it takes effect.
"""

import dataclasses
import os
from collections.abc import Mapping

from arq.connections import RedisSettings

ENV_VAR = "DEPSCOUT_REDIS_URL"
CA_ENV_VAR = "DEPSCOUT_REDIS_CA"  # the authority that signed Redis's certificate, if not public


def redis_url(env: Mapping[str, str] = os.environ) -> str | None:
    """The configured Redis address, or None (then the server keeps jobs in its own memory)."""
    return env.get(ENV_VAR, "").strip() or None


def redis_settings(url: str, ca_file: str | None = None) -> RedisSettings:
    try:
        settings = RedisSettings.from_dsn(url)
    except (RuntimeError, ValueError) as error:
        # Don't repeat the address: it can contain the password.
        raise ValueError(f"{ENV_VAR} must be a redis:// or rediss:// address") from error
    if settings.ssl:
        settings = dataclasses.replace(
            settings, ssl_check_hostname=True, ssl_cert_reqs="required", ssl_ca_certs=ca_file
        )
    return dataclasses.replace(settings, conn_timeout=5, conn_retries=3)

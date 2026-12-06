"""The user's token for a run, renewed from the run's sealed credential (DS-53, DS-62).

When the run was submitted, the App API exchanged the user's web login for the agent's refresh
token, tied to the user's sign-in, and sealed it into the run's row. The worker opens it and
renews 5-minute access tokens with the agent client's secret, a little before each expires.
Keycloak hands back a newer refresh token with each renewal; it's sealed back into the row
(``on_renewed``). If Keycloak refuses (the user signed out, or the sign-in ended), ``ended`` is
set and ``AuthorizationEnded`` raised: the run's control then ends the run as ``needs_review``.
"""

import time
import uuid
from collections.abc import Awaitable, Callable

import httpx

from depscout_agent_worker.settings import WorkerSettings
from depscout_store.credentials import open_sealed, seal

RENEW_BEFORE = 30.0  # seconds before an access token expires


class AuthorizationEnded(Exception):
    """Keycloak refused to renew the run's token: the user's sign-in has ended."""


class RunToken:
    def __init__(
        self,
        settings: WorkerSettings,
        run_id: uuid.UUID,
        sealed: bytes,
        http: httpx.AsyncClient,
        on_renewed: Callable[[bytes], Awaitable[None]],
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.settings = settings
        self.run_id = run_id
        self.refresh = open_sealed(settings.run_key, run_id, sealed)
        self.http = http
        self.on_renewed = on_renewed
        self.clock = clock
        self.access: str | None = None
        self.expires_at = 0.0
        self.ended = False

    async def current(self) -> str:
        """A valid access token for the user, renewed if due. Never logged."""
        if self.ended:
            raise AuthorizationEnded("the run's authorization has ended")
        if self.access is None or self.expires_at - self.clock() < RENEW_BEFORE:
            await self._renew()
        assert self.access is not None  # noqa: S101 - set by _renew or it raised
        return self.access

    async def _renew(self) -> None:
        response = await self.http.post(
            self.settings.token_endpoint,
            data={
                "grant_type": "refresh_token",
                "refresh_token": self.refresh,
                "client_id": self.settings.agent_client_id,
                "client_secret": self.settings.agent_client_secret,
            },
        )
        if response.status_code == 400:
            self.ended = True
            raise AuthorizationEnded("Keycloak refused to renew: the user's sign-in has ended")
        response.raise_for_status()
        body = response.json()
        self.access = str(body["access_token"])
        self.expires_at = self.clock() + float(body["expires_in"])
        newer = body.get("refresh_token")
        if isinstance(newer, str) and newer and newer != self.refresh:
            self.refresh = newer
            await self.on_renewed(seal(self.settings.run_key, self.run_id, newer))

"""Test helpers shared by the core test modules: a scripted fake server and a fake sleep."""

from collections.abc import Callable

import httpx

from depscout_core.http import HttpConfig, HttpFetcher

# A scripted step: a ready response, or a function that builds one (or raises) per request.
Step = httpx.Response | Callable[[httpx.Request], httpx.Response]


class FakeSleep:
    """Records requested waits instead of sleeping, so retry tests run instantly."""

    def __init__(self) -> None:
        self.calls: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.calls.append(seconds)


class ScriptedServer:
    """A fake server that answers requests from a fixed script and records them."""

    def __init__(self, *steps: Step) -> None:
        self._steps = list(steps)
        self.requests: list[httpx.Request] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if not self._steps:
            raise AssertionError(f"unexpected extra request to {request.url}")
        step = self._steps.pop(0)
        return step(request) if callable(step) else step

    def fetcher(self, sleep: FakeSleep, config: HttpConfig | None = None) -> HttpFetcher:
        return HttpFetcher(config=config, transport=httpx.MockTransport(self.handle), sleep=sleep)


def raises(exc_type: type[httpx.TransportError]) -> Callable[[httpx.Request], httpx.Response]:
    def step(request: httpx.Request) -> httpx.Response:
        raise exc_type("simulated failure", request=request)

    return step

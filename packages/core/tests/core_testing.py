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


class RoutedServer:
    """A fake server that answers by exact URL (including the query) and records requests."""

    def __init__(self, routes: dict[str, Step]) -> None:
        self.routes = routes
        self.requests: list[httpx.Request] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        step = self.routes.get(str(request.url))
        if step is None:
            raise AssertionError(f"unexpected request to {request.url}")
        return step(request) if callable(step) else step

    def fetcher(self, sleep: FakeSleep, config: HttpConfig | None = None) -> HttpFetcher:
        return HttpFetcher(config=config, transport=httpx.MockTransport(self.handle), sleep=sleep)

    def hits(self, host: str) -> int:
        return sum(1 for request in self.requests if request.url.host == host)

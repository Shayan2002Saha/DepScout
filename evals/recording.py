"""Recorded HTTP responses, so labelled cases replay real upstream data with no network.

A recording is a folder with ``responses.json`` (each request URL and its status, and the body
file holding its content) and one ``.body`` file per response. Only status, ``Location`` and
body are kept: never request headers, so a GitHub token used while recording is not stored.
"""

import hashlib
import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

INDEX = "responses.json"


@dataclass
class Recording:
    """URL -> (status, location, body). POST bodies are not part of the key: every case makes
    at most one POST per URL (the OSV query)."""

    meta: dict[str, Any] = field(default_factory=dict)
    responses: dict[str, tuple[int, str | None, bytes]] = field(default_factory=dict)

    @classmethod
    def load(cls, folder: Path) -> "Recording":
        index = json.loads((folder / INDEX).read_text("utf-8"))
        responses = {
            url: (entry["status"], entry.get("location"), (folder / entry["body"]).read_bytes())
            for url, entry in index["responses"].items()
        }
        return cls(meta=index["meta"], responses=responses)

    def save(self, folder: Path) -> None:
        folder.mkdir(parents=True, exist_ok=True)
        for old in folder.glob("*.body"):
            old.unlink()
        index: dict[str, Any] = {"meta": self.meta, "responses": {}}
        for url, (status, location, body) in sorted(self.responses.items()):
            name = hashlib.sha256(url.encode()).hexdigest()[:16] + ".body"
            (folder / name).write_bytes(body)
            entry: dict[str, Any] = {"status": status, "body": name, "bytes": len(body)}
            if location:
                entry["location"] = location
            index["responses"][url] = entry
        (folder / INDEX).write_text(json.dumps(index, indent=1) + "\n", "utf-8")

    def routes(self) -> dict[str, httpx.Response]:
        """Routes for ``core_testing.RoutedServer``."""
        return {
            url: httpx.Response(
                status,
                content=body,
                headers={"location": location} if location else None,
            )
            for url, (status, location, body) in self.responses.items()
        }


class RecordingTransport(httpx.AsyncBaseTransport):
    """Passes requests to the real network and keeps a copy of every response."""

    def __init__(self, recording: Recording) -> None:
        self._inner = httpx.AsyncHTTPTransport()
        self._recording = recording

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        response = await self._inner.handle_async_request(request)
        body = await response.aread()
        await response.aclose()
        location = response.headers.get("location")
        if response.status_code < 400 or response.status_code == 404:  # keep real answers only
            self._recording.responses[str(request.url)] = (response.status_code, location, body)
        # The body is already decoded, so drop headers that describe the encoded form.
        headers = [
            (key, value)
            for key, value in response.headers.multi_items()
            if key.lower() not in ("content-encoding", "content-length", "transfer-encoding")
        ]
        return httpx.Response(
            response.status_code,
            headers=headers,
            content=body,
            request=request,
            extensions=response.extensions,
        )

    async def aclose(self) -> None:
        await self._inner.aclose()


def recorded_at() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")

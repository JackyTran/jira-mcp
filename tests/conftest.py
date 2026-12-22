import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from mcp import Client

from jira_mcp.client import JiraClient
from jira_mcp.config import Config
from jira_mcp.server import build_server

TOKEN = "fake-token-for-tests"
FIELDS = [
    {"id": "summary", "name": "Summary", "custom": False, "schema": {"type": "string"}},
    {"id": "description", "name": "Description", "custom": False, "schema": {"type": "string"}},
    {"id": "labels", "name": "Labels", "schema": {"type": "array", "items": "string"}},
    {"id": "fixVersions", "name": "Fix versions", "schema": {"type": "array", "items": "version"}},
    {"id": "customfield_1", "name": "Story Points", "custom": True, "schema": {"type": "number"}},
    {"id": "customfield_2", "name": "Team", "custom": True, "schema": {"type": "option"}},
    {"id": "customfield_3", "name": "Team", "custom": True, "schema": {"type": "string"}},
    {"id": "customfield_4", "name": "Severity", "custom": True, "schema": {"type": "option"}},
    {
        "id": "customfield_5",
        "name": "Notes",
        "custom": True,
        "schema": {"type": "string", "custom": "com.atlassian.jira:textarea"},
    },
]


def make_config(**overrides: str) -> Config:
    return Config.from_env(
        {
            "JIRA_SITE_URL": "https://example.atlassian.net",
            "JIRA_EMAIL": "me@example.com",
            "JIRA_API_TOKEN": TOKEN,
            **overrides,
        }
    )


class FakeJira:
    """Answers requests from registered routes and records what was sent."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.routes: list[tuple[str, str, Any]] = []
        self.on("GET", "/rest/api/3/field", FIELDS)

    def on(self, method: str, pattern: str, reply: Any = None, status: int = 200) -> None:
        """Reply may be JSON, a Response, an exception, a function, or a list ``Seq`` of these."""
        self.routes.insert(0, (method, pattern, reply if status == 200 else (status, reply)))

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        for method, pattern, reply in self.routes:
            if method == request.method and re.fullmatch(pattern, request.url.path):
                if isinstance(reply, Seq):
                    reply = reply.pop(0) if len(reply) > 1 else reply[0]
                if callable(reply):
                    reply = reply(request)
                if isinstance(reply, Exception):
                    raise reply
                if isinstance(reply, httpx.Response):
                    return reply
                status = 200
                if isinstance(reply, tuple):
                    status, reply = reply
                if reply is None:
                    return httpx.Response(204 if status == 200 else status)
                return httpx.Response(status, json=reply)
        return httpx.Response(404, json={"errorMessages": [f"no route {request.url.path}"]})

    def sent(self, method: str, suffix: str = "") -> list[Any]:
        return [
            json.loads(r.content) if r.content else None
            for r in self.requests
            if r.method == method and r.url.path.endswith(suffix)
        ]


class Seq(list):
    """Successive replies; the last one repeats."""


@pytest.fixture
def fake() -> FakeJira:
    return FakeJira()


@pytest.fixture
def sleeps(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    waits: list[float] = []

    async def record(self: JiraClient, seconds: float) -> None:
        waits.append(seconds)

    monkeypatch.setattr(JiraClient, "_sleep", record)
    return waits


@pytest.fixture
def call(fake: FakeJira, sleeps: list[float], tmp_path: Path) -> Callable[..., Any]:
    """Call a tool through a real MCP client. Returns (is_error, data or message)."""

    root = tmp_path / "files"
    root.mkdir()

    async def run(tool: str, _mode: str = "read-write", **arguments: Any) -> tuple[bool, Any]:
        server = build_server(
            make_config(JIRA_MODE=_mode, JIRA_FILE_ROOT=str(root)), httpx.MockTransport(fake.handle)
        )
        async with Client(server) as client:
            result = await client.call_tool(tool, arguments)
        text = result.content[0].text
        assert TOKEN not in text
        return bool(result.is_error), text if result.is_error else json.loads(text)

    return run

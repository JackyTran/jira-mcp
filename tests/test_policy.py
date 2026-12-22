import httpx
import pytest
from conftest import make_config
from mcp import Client
from mcp.server.mcpserver.exceptions import ToolError

from jira_mcp.client import JiraClient
from jira_mcp.policy import Access, Mode, enforce
from jira_mcp.server import build_server

DELETES = {"jira_delete_issue", "jira_delete_comment"}
WRITES = {
    "jira_create_issue",
    "jira_update_issue",
    "jira_assign_issue",
    "jira_transition_issue",
    "jira_add_comment",
    "jira_update_comment",
}


async def tools(mode):
    async with Client(build_server(make_config(JIRA_MODE=mode))) as client:
        return {t.name: t for t in (await client.list_tools()).tools}


async def test_each_mode_offers_only_permitted_tools():
    full = await tools("full")
    assert len(full) == 20
    assert (await tools("read-write")).keys() == full.keys() - DELETES
    assert (await tools("read-only")).keys() == full.keys() - DELETES - WRITES


async def test_annotations_match_behaviour():
    for name, tool in (await tools("full")).items():
        assert tool.annotations.read_only_hint == (name not in WRITES | DELETES), name
        assert tool.description
        if name in DELETES:
            assert tool.annotations.destructive_hint
        if tool.annotations.read_only_hint:
            assert "untrusted" in tool.description


@pytest.mark.parametrize(
    ("mode", "access", "method"),
    [
        ("read-only", Access.WRITE, "POST"),
        ("read-only", Access.DESTRUCTIVE, "DELETE"),
        ("read-write", Access.DESTRUCTIVE, "DELETE"),
        ("read-write", Access.DESTRUCTIVE, "POST"),
    ],
)
async def test_blocked_calls_never_reach_jira(fake, mode, access, method):
    client = JiraClient(make_config(JIRA_MODE=mode), httpx.MockTransport(fake.handle))
    with pytest.raises(ToolError, match="Blocked"):
        await client.request(method, "/x", access)
    assert fake.requests == []


@pytest.mark.parametrize(
    ("access", "method"), [(Access.WRITE, "DELETE"), (Access.READ, "PUT"), (Access.READ, "DELETE")]
)
def test_misclassified_calls_are_programming_errors(access, method):
    with pytest.raises(ValueError):
        enforce(Mode.FULL, access, method)


async def test_hidden_tool_cannot_be_called(call, fake):
    error, _ = await call("jira_delete_issue", issue="ABC-1")
    assert error and fake.requests == []

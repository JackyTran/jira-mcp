import httpx
import pytest
from conftest import make_config
from mcp import Client
from mcp.server.mcpserver.exceptions import ToolError

from jira_mcp.client import JiraClient
from jira_mcp.policy import Access, Mode, enforce
from jira_mcp.server import build_server

DELETES = {
    "jira_delete_issue",
    "jira_delete_comment",
    "jira_unlink_issues",
    "jira_delete_worklog",
    "jira_delete_attachment",
}
WRITES = {
    "jira_create_issue",
    "jira_update_issue",
    "jira_assign_issue",
    "jira_transition_issue",
    "jira_add_comment",
    "jira_update_comment",
    "jira_link_issues",
    "jira_add_web_link",
    "jira_add_worklog",
    "jira_update_worklog",
    "jira_upload_attachment",
    "jira_update_watchers",
    "jira_save_sprint",
    "jira_move_issues",
    "jira_save_version",
    "jira_save_component",
    "jira_bulk_edit",
    "jira_bulk_transition",
}
FILES = {"jira_upload_attachment", "jira_download_attachment"}


async def tools(mode, **settings):
    async with Client(build_server(make_config(JIRA_MODE=mode, **settings))) as client:
        return {t.name: t for t in (await client.list_tools()).tools}


async def test_each_mode_offers_only_permitted_tools(tmp_path):
    root = {"JIRA_FILE_ROOT": str(tmp_path)}
    full = await tools("full", **root)
    assert len(full) == 42
    assert (await tools("read-write", **root)).keys() == full.keys() - DELETES
    assert (await tools("read-only", **root)).keys() == full.keys() - DELETES - WRITES


async def test_file_tools_need_a_folder(tmp_path):
    full = await tools("full", JIRA_FILE_ROOT=str(tmp_path))
    assert full.keys() - (await tools("full")).keys() == FILES


async def test_annotations_match_behaviour(tmp_path):
    for name, tool in (await tools("full", JIRA_FILE_ROOT=str(tmp_path))).items():
        # A download changes nothing in Jira, but it does create a local file.
        read_only = name not in WRITES | DELETES | {"jira_download_attachment"}
        assert tool.annotations.read_only_hint == read_only, name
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


def test_only_watcher_removal_is_a_reversible_delete():
    issue = "/rest/api/3/issue/ABC-1"
    enforce(Mode.READ_WRITE, Access.WRITE, "DELETE", f"{issue}/watchers")
    for path in (issue, f"{issue}/comment/1", f"{issue}/watchers/x"):
        with pytest.raises(ValueError):
            enforce(Mode.FULL, Access.WRITE, "DELETE", path)
    with pytest.raises(ToolError, match="Blocked"):
        enforce(Mode.READ_ONLY, Access.WRITE, "DELETE", f"{issue}/watchers")


async def test_hidden_tool_cannot_be_called(call, fake):
    error, _ = await call("jira_delete_issue", issue="ABC-1")
    assert error and fake.requests == []

"""Run the installed program as a client would."""

import os
import subprocess
import sys

from conftest import TOKEN
from mcp import Client, StdioServerParameters

ENV = {
    "JIRA_SITE_URL": "https://example.atlassian.net",
    "JIRA_EMAIL": "me@example.com",
    "JIRA_API_TOKEN": TOKEN,
    "JIRA_MODE": "read-only",
}


async def test_serves_over_stdio():
    params = StdioServerParameters(command=sys.executable, args=["-m", "jira_mcp"], env=ENV)
    async with Client(params) as client:
        names = {t.name for t in (await client.list_tools()).tools}
        result = await client.call_tool("jira_get_issue", {"issue": "bad key"})
    assert "jira_search_issues" in names and "jira_create_issue" not in names
    assert result.is_error


async def test_works_with_older_protocol_clients():
    params = StdioServerParameters(command=sys.executable, args=["-m", "jira_mcp"], env=ENV)
    async with Client(params, mode="legacy") as client:
        assert len((await client.list_tools()).tools) == 12
        assert client.protocol_version < "2026"


def test_bad_settings_exit_cleanly():
    env = {k: v for k, v in os.environ.items() if not k.startswith("JIRA_")}
    env |= ENV | {"JIRA_MODE": "nope"}
    done = subprocess.run(
        [sys.executable, "-m", "jira_mcp"], env=env, capture_output=True, text=True, timeout=20
    )
    assert done.returncode == 2 and done.stdout == ""
    assert "JIRA_MODE" in done.stderr
    assert TOKEN not in done.stderr and "Traceback" not in done.stderr

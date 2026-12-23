# jira-mcp

A local [Model Context Protocol](https://modelcontextprotocol.io) server that lets AI clients such as Claude Code and Claude Desktop work with **Jira Cloud** using your own Atlassian API token.

> **Status: phase 2 of 3.** Everyday work is covered: issues, comments, sprints, worklogs, attachments, versions and bulk changes. It has been tested against simulated Jira responses, not yet a live site, so try it on a test project first. The remaining Jira operations come in phase 3.

This is an independent project. It is not affiliated with or endorsed by Atlassian.

## Requirements

- Python 3.11 or later
- A Jira Cloud site (Data Center and Server are not supported)
- An [Atlassian API token](https://id.atlassian.com/manage-profile/security/api-tokens)

## Install

From the project folder:

```bash
python3 -m venv .venv
.venv/bin/pip install .
```

On Windows, use `.venv\Scripts\pip` and `.venv\Scripts\jira-mcp.exe`.

## Connect a client

### Claude Code

Set the token in your shell, not in a file you might commit:

```bash
export JIRA_API_TOKEN="your-token"
```

Then create `.mcp.json` in the project where you want to use Jira. Claude Code fills in `${JIRA_API_TOKEN}` from your environment:

```json
{
  "mcpServers": {
    "jira": {
      "command": "/absolute/path/to/jira-mcp/.venv/bin/jira-mcp",
      "env": {
        "JIRA_SITE_URL": "https://example.atlassian.net",
        "JIRA_EMAIL": "you@example.com",
        "JIRA_API_TOKEN": "${JIRA_API_TOKEN}"
      }
    }
  }
}
```

### Claude Desktop

Add the same `jira` entry to `claude_desktop_config.json`, with the real token in place of `${JIRA_API_TOKEN}`. The token is then stored in that file as plain text, so keep the file private.

### Check it works

Ask: *"Check my Jira connection."* You should see your name, site and safety mode.

## Settings

| Variable | Required | Purpose |
|---|---|---|
| `JIRA_SITE_URL` | Yes | Your site, such as `https://example.atlassian.net` |
| `JIRA_EMAIL` | Yes | Email of the account that owns the token |
| `JIRA_API_TOKEN` | Yes | The API token |
| `JIRA_MODE` | No | `read-only`, `read-write` (default) or `full` |
| `JIRA_TOKEN_TYPE` | No | `classic` (default), or `scoped` for a token created with scopes |
| `JIRA_CLOUD_ID` | No | Used with scoped tokens. Looked up from the site if not set |
| `JIRA_FILE_ROOT` | No | Absolute path of the only folder attachments may be uploaded from or saved to. Without it, those tools are off |
| `JIRA_MAX_RETRY_WAIT` | No | Longest total wait for rate limits, in seconds (default 30) |
| `JIRA_LOG_LEVEL` | No | `debug`, `info` (default), `warning` or `error` |

## Safety modes

| Mode | Read | Create and change | Delete and unlink |
|---|:---:|:---:|:---:|
| `read-only` | Yes | No | No |
| `read-write` (default) | Yes | Yes | No |
| `full` | Yes | Yes | Yes |

Tools that a mode forbids are not offered to the AI, and every request is checked again before it is sent.

The server can never do more than your Jira account can. Text in Jira may have been written by anyone and could try to mislead the AI, so review changes before approving them, and prefer `read-only` when you do not need to make any.

## Tools

| Area | Tools |
|---|---|
| Connection | `jira_check_connection` |
| Search | `jira_search_issues`, `jira_count_issues` |
| Issues | `jira_get_issue`, `jira_create_issue`, `jira_update_issue`, `jira_assign_issue`, `jira_get_issue_history`, `jira_delete_issue`* |
| Workflow | `jira_list_transitions`, `jira_transition_issue` |
| Comments | `jira_list_comments`, `jira_add_comment`, `jira_update_comment`, `jira_delete_comment`* |
| Links | `jira_link_issues`, `jira_add_web_link`, `jira_unlink_issues`* |
| Worklogs | `jira_list_worklogs`, `jira_add_worklog`, `jira_update_worklog`, `jira_delete_worklog`* |
| Attachments | `jira_upload_attachment`†, `jira_download_attachment`†, `jira_delete_attachment`* |
| Watchers | `jira_update_watchers` |
| Boards and sprints | `jira_list_boards`, `jira_list_sprints`, `jira_get_sprint_issues`, `jira_save_sprint`, `jira_move_issues` |
| Versions and components | `jira_list_versions`, `jira_save_version`, `jira_save_component` |
| Bulk changes | `jira_bulk_edit`, `jira_bulk_transition`, `jira_get_task_status` |
| Lookups | `jira_list_projects`, `jira_get_project`, `jira_find_users`, `jira_find_fields`, `jira_get_create_fields` |

\* Only in `full` mode.<br>
† Only when `JIRA_FILE_ROOT` is set.

Example requests:

- "Show open bugs in ABC assigned to me."
- "Create a task in ABC to update the login page, and assign it to me."
- "Move ABC-12 to In Progress and comment that I've started."
- "Create Sprint 14 on the ABC board and move the top five backlog items into it."
- "Log 2 hours on ABC-12 for yesterday at 2pm."

### Good to know

- **Formatting:** descriptions and comments are written and shown as Markdown. Some Jira content, such as panels and embedded media, has no Markdown equivalent. The server refuses to overwrite such text unless told to.
- **Names:** you can use names for people, fields and statuses. If a name matches more than one, the server lists the options and does not guess.
- **Attachments:** files can only be read from or saved to `JIRA_FILE_ROOT`. Use a dedicated folder, not your home folder. Downloads never replace an existing file, and uploads are limited to 100 MB.
- **Times:** dates and times without an offset use the time zone in your Jira profile.
- **Bulk changes:** these need Jira's global *Bulk change* permission and run in the background, for up to 1,000 issues. A bulk status change starts only if every issue can make the move.
- **Counts:** `jira_count_issues` returns Jira's approximate count.

## Troubleshooting

| Problem | What to check |
|---|---|
| "Jira rejected the login" or HTTP 401 | The token may be wrong, expired or revoked, or the email may not match it. A scoped token needs `JIRA_TOKEN_TYPE=scoped` |
| HTTP 403 | Your account lacks the permission, or a scoped token lacks the scope |
| HTTP 404 | The item does not exist, or your account cannot see it |
| "The outcome is unknown" | The connection failed during a change. Check Jira before trying again |
| A delete or unlink tool is missing | Set `JIRA_MODE=full` and restart the client |
| The upload and download tools are missing | Set `JIRA_FILE_ROOT` to an existing folder and restart the client |

## Development

```bash
.venv/bin/pip install -e ".[dev]"
.venv/bin/pytest
.venv/bin/ruff check . && .venv/bin/ruff format --check .
.venv/bin/mypy
```

The tests use simulated Jira responses and need no Jira account.
## Test on free Jira

1. Create a Jira site

1. Go to atlassian.com/software/jira/free and sign up. Choose Jira, not Jira Service Management.
2. Pick a site name. Your address will look like https://your-name.atlassian.net.
3. Create a project with the Scrum template, so you can test sprints. Use the key TEST.
4. Add 3 or 4 sample issues.

2. Create an API token

Open your API tokens page and choose Create API token (the one without scopes). Copy it, but don't paste it into this chat.

3. Connect the server

In your own terminal:

mkdir -p ~/jira-test/files && cd ~/jira-test

Create ~/jira-test/.mcp.json with your site and email:

{
  "mcpServers": {
    "jira": {
      "command": "<Path to jira-mcp>/.venv/bin/jira-mcp",
      "env": {
        "JIRA_SITE_URL": "https://your-name.atlassian.net",
        "JIRA_EMAIL": "you@example.com",
        "JIRA_API_TOKEN": "${JIRA_API_TOKEN}",
        "JIRA_MODE": "read-only",
        "JIRA_FILE_ROOT": "/Users/admin/jira-test/files"
      }
    }
  }
}

you need create Jira Token then run

```
read -s Jira Token && export JIRA_API_TOKEN
claude
```
with JIRA_MODE = read-only can run some promt as below

```promt
Check my Jira Connection
List the issues in TEST 
Move ticket TEST-1 to Inprogress (not allow)
```
** JIRA_MODE = read-write

```promt
Create a task in TEST with title: Test mcp and Description: this call from mcp then assign it to me
set ticket TEST-1 is blocked by TEST-2
Log 3 hours on TEST-1
Create release version 1 into TEST
add a file to folder ~/jira-test/files then ask to attach it to TEST-1
```

with JIRA_MODE = full can test with delete a ticket

## License

[MIT](LICENSE)

from conftest import FakeJira

from jira_mcp.adf import from_markdown

API = "/rest/api/3"
ANN = {"accountId": "a1", "displayName": "Ann", "accountType": "atlassian", "active": True}
ANNE = {"accountId": "a2", "displayName": "Anne", "accountType": "atlassian", "active": True}
BOT = {"accountId": "b1", "displayName": "Ann", "accountType": "app", "active": True}
OPEN = {"id": "1", "name": "Open"}
PANEL = {
    "type": "doc",
    "version": 1,
    "content": [{"type": "panel", "content": [{"type": "paragraph", "content": []}]}],
}


async def test_check_connection(call, fake):
    fake.on("GET", f"{API}/myself", ANN)
    _, data = await call("jira_check_connection")
    assert data["user"] == {"name": "Ann", "accountId": "a1"}
    assert data["mode"] == "read-write"


async def test_search_uses_the_current_endpoint_and_token_paging(call, fake):
    issue = {
        "key": "ABC-1",
        "fields": {
            "summary": "S",
            "status": {"id": "1", "name": "Open"},
            "assignee": ANN,
            "priority": None,
            "customfield_1": 3,
        },
    }
    fake.on("POST", f"{API}/search/jql", {"issues": [issue], "nextPageToken": "t2"})
    _, data = await call(
        "jira_search_issues", jql="project = ABC", fields=["Story Points"], page_token="t1"
    )
    assert fake.sent("POST")[0] == {
        "jql": "project = ABC",
        "fields": ["customfield_1"],
        "maxResults": 25,
        "nextPageToken": "t1",
    }
    assert data["has_more"] and data["next_page_token"] == "t2"
    found = data["issues"][0]
    assert found["status"] == "Open" and found["Story Points (customfield_1)"] == 3
    assert "priority" not in found
    assert found["url"] == "https://example.atlassian.net/browse/ABC-1"


async def test_search_works_in_read_only_mode(call, fake):
    fake.on("POST", f"{API}/search/jql", {"issues": [], "isLast": True})
    error, data = await call("jira_search_issues", "read-only", jql="project = ABC")
    assert not error and data == {"issues": [], "has_more": False}


async def test_count(call, fake):
    fake.on("POST", f"{API}/search/approximate-count", {"count": 7})
    assert (await call("jira_count_issues", jql="project = ABC"))[1] == {"approximate_count": 7}


async def test_get_issue_shapes_values(call, fake):
    fields = {
        "description": from_markdown("**hi**"),
        "parent": {
            "id": "9",
            "key": "ABC-9",
            "fields": {"summary": "P", "status": {"id": "1", "name": "Open"}},
        },
        "issuelinks": [
            {
                "id": "5",
                "type": {"inward": "is blocked by", "outward": "blocks"},
                "outwardIssue": {"key": "ABC-2", "fields": {"summary": "T"}},
            }
        ],
    }
    fake.on("GET", f"{API}/issue/ABC-1", {"key": "ABC-1", "fields": fields})
    _, data = await call("jira_get_issue", issue="ABC-1")
    assert data["description"] == "**hi**"
    assert data["parent"] == {"key": "ABC-9", "summary": "P", "status": "Open"}
    assert data["issuelinks"][0]["relation"] == "blocks"


async def test_large_result_is_cut_and_says_so(call, fake):
    fake.on("GET", f"{API}/issue/ABC-1", {"key": "ABC-1", "fields": {"summary": "x" * 70_000}})
    _, data = await call("jira_get_issue", issue="ABC-1")
    assert "truncated" in data and "[cut:" in data["summary"]


async def test_create_issue(call, fake):
    fake.on("GET", f"{API}/user/assignable/search", [ANN, ANNE, BOT])
    fake.on("POST", f"{API}/issue", {"id": "1", "key": "ABC-5"}, status=201)
    _, data = await call(
        "jira_create_issue",
        project="ABC",
        issue_type="Bug",
        summary="S",
        description="d",
        assignee="ann",
        parent="ABC-1",
        due_date="2026-12-31",
        fields={"Severity": "High", "Fix versions": ["1.0"], "Notes": "*n*", "Story Points": 2},
    )
    assert data["created"] == "ABC-5"
    assert fake.sent("POST")[0]["fields"] == {
        "project": {"key": "ABC"},
        "issuetype": {"name": "Bug"},
        "summary": "S",
        "description": from_markdown("d"),
        "assignee": {"accountId": "a1"},
        "parent": {"key": "ABC-1"},
        "duedate": "2026-12-31",
        "customfield_4": {"value": "High"},
        "fixVersions": [{"name": "1.0"}],
        "customfield_5": from_markdown("*n*"),
        "customfield_1": 2,
    }


async def test_ambiguous_names_are_not_guessed(call, fake):
    base = {"project": "ABC", "issue_type": "Bug", "summary": "S"}
    fake.on("GET", f"{API}/user/assignable/search", [ANN, ANNE])
    error, text = await call("jira_create_issue", **base, assignee="an")
    assert error and "Ann = a1" in text and "Anne = a2" in text
    error, text = await call("jira_create_issue", **base, fields={"Team": "Core"})
    assert error and "customfield_2" in text and "customfield_3" in text
    error, text = await call("jira_create_issue", **base, fields={"Nope": 1})
    assert error and "No field" in text
    error, text = await call("jira_create_issue", **base, fields={"Summary": "again"})
    assert error and "Given twice" in text
    assert fake.sent("POST") == []


async def test_update_issue(call, fake):
    fake.on("GET", f"{API}/issue/ABC-1", {"fields": {"description": from_markdown("old")}})
    fake.on("PUT", f"{API}/issue/ABC-1")
    error, data = await call(
        "jira_update_issue",
        issue="ABC-1",
        description="new",
        add_labels=["x"],
        remove_labels=["y"],
        fields={"Severity": None},
    )
    assert not error and data["fields"] == ["customfield_4", "description", "labels"]
    assert fake.sent("PUT")[0] == {
        "fields": {"description": from_markdown("new"), "customfield_4": None},
        "update": {"labels": [{"add": "x"}, {"remove": "y"}]},
    }


async def test_update_refuses_to_lose_rich_content(call, fake: FakeJira):
    fake.on("GET", f"{API}/issue/ABC-1", {"fields": {"customfield_5": PANEL}})
    fake.on("PUT", f"{API}/issue/ABC-1")
    error, text = await call("jira_update_issue", issue="ABC-1", fields={"Notes": "new"})
    assert error and "Notes (panel)" in text and fake.sent("PUT") == []
    error, _ = await call(
        "jira_update_issue", issue="ABC-1", fields={"Notes": "n"}, overwrite_rich_content=True
    )
    assert not error and len(fake.sent("PUT")) == 1


async def test_update_rejects_empty_and_conflicting_input(call, fake):
    assert "Nothing to update" in (await call("jira_update_issue", issue="ABC-1"))[1]
    _, text = await call("jira_update_issue", issue="ABC-1", labels=["a"], add_labels=["b"])
    assert "not both" in text


async def test_assign_me_and_unassign(call, fake):
    fake.on("GET", f"{API}/myself", ANN)
    fake.on("PUT", f"{API}/issue/ABC-1/assignee")
    await call("jira_assign_issue", issue="ABC-1", assignee="me")
    await call("jira_assign_issue", issue="ABC-1", assignee=None)
    assert fake.sent("PUT") == [{"accountId": "a1"}, {"accountId": None}]


async def test_delete_issue_in_full_mode(call, fake):
    fake.on("DELETE", f"{API}/issue/ABC-1")
    error, _ = await call("jira_delete_issue", "full", issue="ABC-1")
    assert not error
    assert fake.requests[-1].url.params["deleteSubtasks"] == "false"


async def test_history(call, fake):
    entry = {
        "created": "t",
        "author": ANN,
        "items": [{"field": "status", "fromString": "A", "toString": "B"}],
    }
    fake.on("GET", f"{API}/issue/ABC-1/changelog", {"values": [entry], "total": 2, "isLast": False})
    _, data = await call("jira_get_issue_history", issue="ABC-1", limit=1)
    assert data["history"][0]["changes"] == [{"field": "status", "from": "A", "to": "B"}]
    assert data["has_more"] and data["next_offset"] == 1


TRANSITIONS = {
    "transitions": [
        {"id": "11", "name": "Start", "to": {"name": "In Progress"}, "fields": {}},
        {
            "id": "21",
            "name": "Finish",
            "to": {"name": "Done"},
            "fields": {"resolution": {"name": "Resolution", "required": True}},
        },
        {"id": "31", "name": "Reject", "to": {"name": "Done"}, "fields": {}},
    ]
}


async def test_transitions(call, fake):
    path = f"{API}/issue/ABC-1/transitions"
    fake.on("GET", path, TRANSITIONS)
    fake.on("POST", path)
    _, data = await call("jira_list_transitions", issue="ABC-1")
    assert data["transitions"][1]["required_fields"] == ["Resolution"]

    _, data = await call(
        "jira_transition_issue", issue="ABC-1", transition="in progress", comment="go"
    )
    assert data["status"] == "In Progress"
    assert fake.sent("POST")[0] == {
        "transition": {"id": "11"},
        "update": {"comment": [{"add": {"body": from_markdown("go")}}]},
    }
    error, text = await call("jira_transition_issue", issue="ABC-1", transition="Done")
    assert error and "Several" in text and "31 = Reject" in text
    error, text = await call("jira_transition_issue", issue="ABC-1", transition="Nope")
    assert error and "11 = Start" in text
    assert len(fake.sent("POST")) == 1


async def test_comments(call, fake):
    path = f"{API}/issue/ABC-1/comment"
    visibility = {"type": "role", "value": "Developers"}
    comment = {"id": "7", "author": ANN, "body": from_markdown("hi"), "visibility": visibility}
    fake.on("GET", path, {"comments": [comment], "total": 1})
    fake.on("GET", f"{path}/7", comment)
    fake.on("POST", path, {"id": "8"}, status=201)
    fake.on("PUT", f"{path}/7", comment)
    fake.on("DELETE", f"{path}/7")

    _, data = await call("jira_list_comments", issue="ABC-1")
    assert data["comments"][0]["body"] == "hi" and not data["has_more"]
    assert data["comments"][0]["visible_to"] == "Developers"
    assert (await call("jira_add_comment", issue="ABC-1", body="x"))[1]["comment_id"] == "8"
    await call("jira_update_comment", issue="ABC-1", comment_id="7", body="y")
    assert fake.sent("PUT")[0] == {"body": from_markdown("y"), "visibility": visibility}
    assert not (await call("jira_delete_comment", "full", issue="ABC-1", comment_id="7"))[0]


async def test_update_comment_guards_rich_content(call, fake):
    fake.on("GET", f"{API}/issue/ABC-1/comment/7", {"id": "7", "body": PANEL})
    error, text = await call("jira_update_comment", issue="ABC-1", comment_id="7", body="y")
    assert error and "panel" in text and fake.sent("PUT") == []


async def test_lookups(call, fake):
    project = {
        "id": "1",
        "key": "ABC",
        "name": "Alpha",
        "lead": ANN,
        "issueTypes": [{"id": "3", "name": "Bug"}],
    }
    fake.on("GET", f"{API}/project/search", {"values": [project], "total": 1, "isLast": True})
    fake.on("GET", f"{API}/project/ABC", project)
    fake.on("GET", f"{API}/user/search", [ANN, BOT])
    assert (await call("jira_list_projects"))[1]["projects"][0]["key"] == "ABC"
    assert (await call("jira_get_project", project="ABC"))[1]["lead"]["name"] == "Ann"
    assert len((await call("jira_find_users", query="ann"))[1]["users"]) == 1
    _, data = await call("jira_find_fields", query="team", limit=1)
    assert data["total"] == 2 and data["next_offset"] == 1


async def test_create_fields(call, fake):
    base = f"{API}/issue/createmeta/ABC/issuetypes"
    fake.on("GET", base, {"issueTypes": [{"id": "3", "name": "Bug"}], "total": 1})
    all_fields = [
        {
            "fieldId": "customfield_4",
            "name": "Severity",
            "required": False,
            "allowedValues": [{"id": "1", "value": "High"}],
        },
        {"fieldId": "summary", "name": "Summary", "required": True},
    ]

    def page(request):
        start = int(request.url.params["startAt"])
        return {"fields": all_fields[start : start + 1], "total": 2}

    fake.on("GET", f"{base}/3", page)
    assert (await call("jira_get_create_fields", project="ABC"))[1]["issue_types"][0]["id"] == "3"
    _, data = await call("jira_get_create_fields", project="ABC", issue_type="bug")
    assert [f["name"] for f in data["fields"]] == ["Summary", "Severity"]
    assert data["fields"][1]["allowed_values"] == ["High"]
    error, text = await call("jira_get_create_fields", project="ABC", issue_type="Epic")
    assert error and "Bug (3)" in text


async def test_bad_issue_key_never_reaches_a_url(call, fake):
    error, _ = await call("jira_get_issue", issue="../../myself")
    assert error and fake.requests == []


async def test_server_survives_an_unexpected_reply(call, fake):
    fake.on("POST", f"{API}/search/approximate-count", {"unexpected": True})
    error, _ = await call("jira_count_issues", jql="x")
    assert error

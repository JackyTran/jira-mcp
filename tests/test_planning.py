import httpx
import pytest

API = "/rest/api/3"
AGILE = "/rest/agile/1.0"
SOFTWARE = "/rest/software/1.0"
ANN = {"accountId": "a1", "displayName": "Ann", "accountType": "atlassian"}


async def test_boards_and_sprints(call, fake):
    board = {"id": 1, "name": "B", "type": "scrum", "location": {"projectKey": "ABC"}}
    fake.on("GET", f"{AGILE}/board", {"values": [board], "isLast": True, "total": 1})
    sprint = {"id": 5, "name": "S", "state": "active", "self": "x"}
    fake.on("GET", f"{AGILE}/board/1/sprint", {"values": [sprint], "isLast": False})
    assert (await call("jira_list_boards", project="ABC"))[1]["boards"][0]["project"] == "ABC"
    _, data = await call("jira_list_sprints", board_id=1)
    assert data["sprints"] == [{"id": 5, "name": "S", "state": "active"}]
    assert data["has_more"] and data["next_offset"] == 1
    assert fake.requests[-1].url.params["state"] == "active,future"


async def test_sprint_and_backlog_issues_use_the_new_endpoints(call, fake):
    reply = {"issues": [{"key": "ABC-1", "fields": {"summary": "S"}}], "nextPageToken": "n"}
    fake.on("GET", f"{SOFTWARE}/sprint/5/issue", reply)
    fake.on("GET", f"{SOFTWARE}/board/1/backlog", {"issues": [], "isLast": True})
    _, data = await call("jira_get_sprint_issues", sprint_id=5, page_token="t", limit=10)
    assert data["next_page_token"] == "n" and data["issues"][0]["key"] == "ABC-1"
    params = fake.requests[-1].url.params
    assert params["nextPageToken"] == "t" and "summary" in params.get_list("fields")
    assert (await call("jira_get_sprint_issues", backlog_of_board=1))[1]["has_more"] is False
    assert (await call("jira_get_sprint_issues"))[0]
    assert (await call("jira_get_sprint_issues", sprint_id=5, backlog_of_board=1))[0]


async def test_create_sprint(call, fake):
    fake.on("GET", f"{API}/myself", {**ANN, "timeZone": "Europe/Berlin"})
    fake.on("POST", f"{AGILE}/sprint", {"id": 6, "name": "S14", "state": "future"}, status=201)
    _, data = await call(
        "jira_save_sprint", board_id=1, name="S14", start="2026-07-01", end="2026-07-14T17:00Z"
    )
    assert data["created"]["id"] == 6
    assert fake.sent("POST")[0] == {
        "name": "S14",
        "startDate": "2026-07-01T00:00:00.000+02:00",
        "endDate": "2026-07-14T17:00:00.000+00:00",
        "originBoardId": 1,
    }


async def test_update_sprint_sends_only_what_changed(call, fake):
    fake.on("POST", f"{AGILE}/sprint/6", {"id": 6, "name": "S14", "state": "active"})
    await call("jira_save_sprint", sprint_id=6, state="active")
    assert fake.sent("POST") == [{"state": "active"}] and fake.sent("PUT") == []


@pytest.mark.parametrize(
    "bad",
    [
        {},
        {"name": "S"},
        {"board_id": 1},
        {"board_id": 1, "name": "S", "state": "active"},
        {"sprint_id": 6},
        {"sprint_id": 6, "board_id": 1, "name": "S"},
        {"sprint_id": 6, "state": "future"},
        {"sprint_id": 6, "start": "2026-02-02T00:00Z", "end": "2026-02-01T00:00Z"},
    ],
)
async def test_bad_sprint_input(call, fake, bad):
    assert (await call("jira_save_sprint", **bad))[0] and fake.requests == []


async def test_move_issues(call, fake):
    fake.on("POST", f"{AGILE}/sprint/5/issue")
    fake.on("POST", f"{AGILE}/backlog/issue")
    fake.on("PUT", f"{AGILE}/issue/rank")
    keys = ["ABC-1", "ABC-2"]
    await call("jira_move_issues", issues=keys, sprint_id=5, before_issue="ABC-9")
    await call("jira_move_issues", issues=keys, to_backlog=True)
    await call("jira_move_issues", issues=keys, after_issue="ABC-9")
    assert fake.sent("POST") == [{"issues": keys, "rankBeforeIssue": "ABC-9"}, {"issues": keys}]
    assert fake.sent("PUT") == [{"issues": keys, "rankAfterIssue": "ABC-9"}]


async def test_partly_failed_move_is_an_error(call, fake):
    entries = [
        {"issueKey": "ABC-1", "status": 200},
        {"issueKey": "ABC-2", "status": 503, "errors": ["Try later"]},
    ]
    fake.on("PUT", f"{AGILE}/issue/rank", httpx.Response(207, json={"entries": entries}))
    error, text = await call("jira_move_issues", issues=["ABC-1", "ABC-2"], before_issue="ABC-9")
    assert error and "1 of 2" in text and "ABC-2 (Try later)" in text


@pytest.mark.parametrize(
    "bad",
    [
        {},
        {"sprint_id": 5, "to_backlog": True},
        {"to_backlog": True, "before_issue": "ABC-9"},
        {"before_issue": "ABC-8", "after_issue": "ABC-9"},
        {"sprint_id": 5, "issues": [f"ABC-{n}" for n in range(51)]},
    ],
)
async def test_bad_move_input(call, fake, bad):
    assert (await call("jira_move_issues", **{"issues": ["ABC-1"], **bad}))[0]
    assert fake.requests == []


async def test_versions(call, fake):
    fake.on("GET", f"{API}/project/ABC", {"id": "10", "key": "ABC"})
    fake.on(
        "GET", f"{API}/project/ABC/version", {"values": [{"id": "1", "name": "1.0"}], "total": 1}
    )
    fake.on("POST", f"{API}/version", {"id": "2", "name": "2.0"}, status=201)
    fake.on("PUT", f"{API}/version/2", {"id": "2", "name": "2.0", "released": True})
    _, data = await call("jira_list_versions", project="ABC", status=["released", "archived"])
    assert data["versions"][0]["name"] == "1.0"
    assert fake.requests[-1].url.params["status"] == "released,archived"
    await call("jira_save_version", project="ABC", name="2.0")
    assert fake.sent("POST") == [{"name": "2.0", "projectId": 10}]
    await call("jira_save_version", version_id="2", released=True, release_date="2026-02-01")
    assert fake.sent("PUT") == [{"releaseDate": "2026-02-01", "released": True}]
    for bad in (
        {"name": "x"},
        {"project": "ABC", "name": "x", "released": True},
        {"version_id": "2"},
        {"version_id": "2", "project": "ABC", "name": "x"},
    ):
        assert (await call("jira_save_version", **bad))[0]


async def test_components(call, fake):
    fake.on("GET", f"{API}/project/10", {"id": "10", "key": "ABC"})
    fake.on("GET", f"{API}/user/search", [ANN])
    fake.on("POST", f"{API}/component", {"id": "3", "name": "API", "lead": ANN}, status=201)
    fake.on("PUT", f"{API}/component/3", {"id": "3", "name": "Core"})
    _, data = await call("jira_save_component", project="10", name="API", lead="Ann")
    assert data["created"]["lead"]["name"] == "Ann"
    assert fake.sent("POST") == [{"name": "API", "leadAccountId": "a1", "project": "ABC"}]
    await call("jira_save_component", component_id="3", name="Core")
    assert fake.sent("PUT") == [{"name": "Core"}]
    for bad in ({}, {"name": "x"}, {"component_id": "3"}, {"component_id": "3", "project": "ABC"}):
        assert (await call("jira_save_component", **bad))[0]


async def test_bulk_edit(call, fake):
    fake.on("GET", f"{API}/user/search", [ANN])
    priorities = [{"id": "2", "name": "High"}, {"id": "3", "name": "Highest"}]
    fake.on("GET", f"{API}/priority/search", {"values": priorities})
    fake.on("GET", f"{API}/project/ABC/components", [{"id": "7", "name": "API"}])
    fake.on("GET", f"{API}/project/ABC/versions", [{"id": "8", "name": "1.0"}])
    fake.on("POST", f"{API}/bulk/issues/fields", {"taskId": "t1"}, status=201)
    _, data = await call(
        "jira_bulk_edit",
        issues=["abc-1", "ABC-2", "ABC-1"],
        assignee="Ann",
        priority="high",
        labels=["x"],
        components=["api"],
        fix_versions=["1.0"],
        notify=False,
    )
    assert data["task_id"] == "t1" and data["issues"] == 2
    add = {"bulkEditMultiSelectFieldOption": "ADD"}
    assert fake.sent("POST")[0] == {
        "selectedIssueIdsOrKeys": ["ABC-1", "ABC-2"],
        "selectedActions": ["assignee", "priority", "labels", "components", "fixVersions"],
        "sendBulkNotification": False,
        "editedFieldsInput": {
            "singleSelectClearableUserPickerFields": [
                {"fieldId": "assignee", "user": {"accountId": "a1"}}
            ],
            "priority": {"priorityId": "2"},
            "labelsFields": [{"fieldId": "labels", "labels": [{"name": "x"}], **add}],
            "multiselectComponents": {
                "fieldId": "components",
                "components": [{"componentId": 7}],
                **add,
            },
            "multipleVersionPickerFields": [
                {"fieldId": "fixVersions", "versions": [{"versionId": "8"}], **add}
            ],
        },
    }


async def test_bulk_clear(call, fake):
    fake.on("POST", f"{API}/bulk/issues/fields", {"taskId": "t"}, status=201)
    await call(
        "jira_bulk_edit",
        issues=["ABC-1"],
        assignee="unassigned",
        labels=[],
        list_change="replace",
    )
    edits = fake.sent("POST")[0]["editedFieldsInput"]
    assert edits["singleSelectClearableUserPickerFields"][0]["user"] is None
    assert edits["labelsFields"][0]["bulkEditMultiSelectFieldOption"] == "REMOVE_ALL"


@pytest.mark.parametrize(
    "bad",
    [
        {},
        {"labels": []},
        {"issues": ["ABC-1", "XYZ-1"], "components": ["API"]},
        {"components": ["Nope"]},
        {"issues": [], "labels": ["x"]},
        {"issues": ["123"], "labels": ["x"]},
    ],
)
async def test_bad_bulk_edit_changes_nothing(call, fake, bad):
    fake.on("GET", f"{API}/project/ABC/components", [{"id": "7", "name": "API"}])
    assert (await call("jira_bulk_edit", **{"issues": ["ABC-1"], **bad}))[0]
    assert fake.sent("POST") == []


def step(number, name, status):
    return {
        "transitionId": number,
        "transitionName": name,
        "to": {"statusId": 1, "statusName": status},
    }


BULK = f"{API}/bulk/issues/transition"


async def test_bulk_transition_across_workflows_and_pages(call, fake):
    pages = {
        None: {
            "availableTransitions": [
                {"issues": ["ABC-1", "ABC-2"], "transitions": [step(31, "Done", "Done")]}
            ],
            "startingAfter": "c",
        },
        "c": {
            "availableTransitions": [
                {
                    "issues": ["BUG-1"],
                    "transitions": [step(41, "Close", "Done"), step(51, "Hold", "Hold")],
                }
            ]
        },
    }
    fake.on("GET", BULK, lambda r: pages[r.url.params.get("startingAfter")])
    fake.on("POST", BULK, {"taskId": "t"}, status=201)
    _, data = await call(
        "jira_bulk_transition", issues=["ABC-1", "ABC-2", "BUG-1"], transition="done"
    )
    assert data == {"task_id": "t", "issues": 3}
    assert fake.sent("POST")[0]["bulkTransitionInputs"] == [
        {"selectedIssueIdsOrKeys": ["ABC-1", "ABC-2"], "transitionId": "31"},
        {"selectedIssueIdsOrKeys": ["BUG-1"], "transitionId": "41"},
    ]


async def test_bulk_transition_covers_every_issue_in_large_batches(call, fake):
    def reply(request):
        keys = request.url.params["issueIdsOrKeys"].split(",")
        assert len(keys) <= 100
        return {
            "availableTransitions": [{"issues": keys, "transitions": [step(31, "Done", "Done")]}]
        }

    fake.on("GET", BULK, reply)
    fake.on("POST", BULK, {"taskId": "t"}, status=201)
    keys = [f"ABC-{n}" for n in range(1, 251)]
    await call("jira_bulk_transition", issues=keys, transition="Done")
    assert fake.sent("POST")[0]["bulkTransitionInputs"] == [
        {"selectedIssueIdsOrKeys": keys, "transitionId": "31"}
    ]


async def test_bulk_transition_is_all_or_nothing(call, fake):
    groups = [
        {"issues": ["ABC-1"], "transitions": [step(31, "Done", "Done")]},
        {"issues": ["ABC-2"], "transitions": [step(11, "Start", "Doing")]},
        {"issues": ["ABC-3"], "transitions": [step(1, "Fix", "Done"), step(2, "Reject", "Done")]},
    ]
    fake.on("GET", BULK, {"availableTransitions": groups})
    error, text = await call(
        "jira_bulk_transition", issues=["ABC-1", "ABC-2", "ABC-3", "ABC-4"], transition="Done"
    )
    assert error and "Nothing was changed. 3 of 4" in text
    assert "ABC-2: not available; options: Start" in text
    assert "ABC-3: several match; options: Fix, Reject" in text
    assert "ABC-4: not found" in text
    assert fake.sent("POST") == []


async def test_task_status(call, fake):
    path = f"{API}/bulk/queue/t1"
    fake.on("GET", path, {"status": "RUNNING", "progressPercent": 40})
    _, data = await call("jira_get_task_status", task_id="t1")
    assert not data["finished"] and "all_succeeded" not in data
    done = {
        "status": "COMPLETE",
        "progressPercent": 100,
        "totalIssueCount": 2,
        "processedAccessibleIssues": [1],
        "failedAccessibleIssues": {"2": ["No permission"]},
        "invalidOrInaccessibleIssueCount": 0,
    }
    fake.on("GET", path, done)
    _, data = await call("jira_get_task_status", task_id="t1")
    assert data["finished"] and not data["all_succeeded"]
    assert data["failures_by_issue_id"] == {"2": ["No permission"]}

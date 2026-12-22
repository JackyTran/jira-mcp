"""Tools for boards, sprints, versions, components and bulk changes."""

from collections import defaultdict
from typing import Annotated, Any, Literal

from pydantic import Field

from .client import JiraError
from .common import (
    SEARCH_FIELDS,
    DueDate,
    IssueKey,
    Kit,
    Limit,
    NumericId,
    Offset,
    ProjectKey,
    page_info,
)
from .output import issue_view, render, simplify
from .policy import Access
from .resolve import API, format_moment

AGILE = "/rest/agile/1.0"
SOFTWARE = "/rest/software/1.0"
TRANSITION_CHUNK = 100

BoardId = Annotated[int, Field(ge=1, description="Board ID from jira_list_boards")]
SprintId = Annotated[int, Field(ge=1, description="Sprint ID from jira_list_sprints")]
SprintTime = Annotated[
    str, Field(description="Date or date-time, in the user's time zone unless it has an offset")
]
BulkKey = Annotated[str, Field(pattern=r"^[A-Za-z][A-Za-z0-9_]*-[0-9]+$")]
BulkIssues = Annotated[
    list[BulkKey], Field(min_length=1, max_length=1000, description="Issue keys, up to 1000")
]
Notify = Annotated[bool, Field(description="Email users about the change")]
How = Literal["add", "remove", "replace"]


def register(kit: Kit) -> None:
    config, jira, resolver, tool = kit.config, kit.jira, kit.resolver, kit.tool

    # --- Boards and sprints --------------------------------------------------

    @tool(Access.READ)
    async def jira_list_boards(
        project: ProjectKey | None = None,
        name: Annotated[str | None, Field(description="Part of the board name")] = None,
        offset: Offset = 0,
        limit: Annotated[int, Field(ge=1, le=50)] = 50,
    ) -> str:
        """List Jira boards."""
        data = await jira.get(
            f"{AGILE}/board",
            {
                "projectKeyOrId": project,
                "name": name or None,
                "startAt": offset,
                "maxResults": limit,
            },
        )
        boards = [
            {
                "id": b["id"],
                "name": b["name"],
                "type": b.get("type"),
                "project": (b.get("location") or {}).get("projectKey"),
            }
            for b in data.get("values", [])
        ]
        return render({"boards": boards, **page_info(data, offset, len(boards))})

    @tool(Access.READ)
    async def jira_list_sprints(
        board_id: BoardId,
        states: Annotated[
            list[Literal["future", "active", "closed"]] | None,
            Field(description="Defaults to active and future"),
        ] = None,
        offset: Offset = 0,
        limit: Annotated[int, Field(ge=1, le=50)] = 50,
    ) -> str:
        """List the sprints of a scrum board."""
        data = await jira.get(
            f"{AGILE}/board/{board_id}/sprint",
            {
                "state": ",".join(states or ["active", "future"]),
                "startAt": offset,
                "maxResults": limit,
            },
        )
        sprints = [_sprint(s) for s in data.get("values", [])]
        return render({"sprints": sprints, **page_info(data, offset, len(sprints))})

    @tool(Access.READ)
    async def jira_get_sprint_issues(
        sprint_id: SprintId | None = None,
        backlog_of_board: Annotated[
            BoardId | None, Field(description="Instead of a sprint, list this board's backlog")
        ] = None,
        jql: Annotated[str | None, Field(description="Extra JQL filter")] = None,
        fields: Annotated[
            list[str] | None, Field(description="Field names or IDs to return instead of defaults")
        ] = None,
        limit: Limit = 50,
        page_token: Annotated[
            str | None, Field(description="next_page_token from the previous page")
        ] = None,
    ) -> str:
        """List the issues in a sprint, or in a board's backlog, in rank order."""
        if (sprint_id is None) == (backlog_of_board is None):
            raise JiraError("Give either sprint_id or backlog_of_board.")
        if sprint_id is not None:
            path = f"{SOFTWARE}/sprint/{sprint_id}/issue"
        else:
            path = f"{SOFTWARE}/board/{backlog_of_board}/backlog"
        ids = [(await resolver.field(f))["id"] for f in fields] if fields else SEARCH_FIELDS
        data = await jira.get(
            path,
            {
                "fields": ids,
                "jql": jql or None,
                "maxResults": limit,
                "nextPageToken": page_token or None,
            },
        )
        names = await resolver.field_names() if fields else {}
        token = data.get("nextPageToken")
        result: dict[str, Any] = {
            "issues": [
                issue_view(i, names, set(ids) if fields else set(), config.site_url)
                for i in data.get("issues", [])
            ],
            "has_more": bool(token),
        }
        if token:
            result["next_page_token"] = token
        return render(result)

    @tool(Access.WRITE)
    async def jira_save_sprint(
        sprint_id: Annotated[
            SprintId | None, Field(description="Sprint to change. Omit to create one")
        ] = None,
        board_id: Annotated[
            BoardId | None, Field(description="Board for a new sprint. Only when creating")
        ] = None,
        name: Annotated[str | None, Field(min_length=1)] = None,
        goal: str | None = None,
        start: SprintTime | None = None,
        end: SprintTime | None = None,
        state: Annotated[
            Literal["active", "closed"] | None,
            Field(
                description="active starts the sprint and closed completes it. Confirm with "
                "the user first: it cannot be reversed here"
            ),
        ] = None,
    ) -> str:
        """Create a sprint, or rename, reschedule, start or complete one. Only the values
        given are changed."""
        body: dict[str, Any] = {}
        if name is not None:
            body["name"] = name
        if goal is not None:
            body["goal"] = goal
        begin = await resolver.moment(start) if start is not None else None
        finish = await resolver.moment(end) if end is not None else None
        if begin and finish and finish <= begin:
            raise JiraError("The sprint must end after it starts.")
        if begin:
            body["startDate"] = format_moment(begin, colon=True)
        if finish:
            body["endDate"] = format_moment(finish, colon=True)

        if sprint_id is None:
            if board_id is None or name is None:
                raise JiraError("To create a sprint, give board_id and name.")
            if state is not None:
                raise JiraError("Create the sprint first, then start it.")
            body["originBoardId"] = board_id
            data = await jira.request("POST", f"{AGILE}/sprint", Access.WRITE, json=body)
            return render({"created": _sprint(data)})

        if board_id is not None:
            raise JiraError("board_id is only for creating a sprint; omit it to change one.")
        if state is not None:
            body["state"] = state
        if not body:
            raise JiraError("Nothing to update: give at least one value.")
        # POST updates only what is sent. PUT would clear everything else.
        data = await jira.request("POST", f"{AGILE}/sprint/{sprint_id}", Access.WRITE, json=body)
        return render({"updated": _sprint(data)})

    @tool(Access.WRITE, idempotent=True)
    async def jira_move_issues(
        issues: Annotated[
            list[IssueKey], Field(min_length=1, max_length=50, description="Up to 50 issues")
        ],
        sprint_id: Annotated[SprintId | None, Field(description="Move into this sprint")] = None,
        to_backlog: Annotated[bool, Field(description="Move out of any open sprint")] = False,
        before_issue: Annotated[IssueKey | None, Field(description="Rank above this")] = None,
        after_issue: Annotated[IssueKey | None, Field(description="Rank below this")] = None,
    ) -> str:
        """Move issues into a sprint or to the backlog, or change their rank."""
        if sprint_id is not None and to_backlog:
            raise JiraError("Give either sprint_id or to_backlog, not both.")
        if before_issue and after_issue:
            raise JiraError("Give either before_issue or after_issue, not both.")
        ranked = before_issue or after_issue
        if to_backlog and ranked:
            raise JiraError("Move issues to the backlog first, then rank them in another call.")
        body: dict[str, Any] = {"issues": issues}
        if before_issue:
            body["rankBeforeIssue"] = before_issue
        if after_issue:
            body["rankAfterIssue"] = after_issue
        if sprint_id is not None:
            method, path = "POST", f"{AGILE}/sprint/{sprint_id}/issue"
        elif to_backlog:
            method, path = "POST", f"{AGILE}/backlog/issue"
        elif ranked:
            method, path = "PUT", f"{AGILE}/issue/rank"
        else:
            raise JiraError("Give sprint_id, to_backlog, before_issue or after_issue.")
        data = await jira.request(method, path, Access.WRITE, json=body, idempotent=True)
        # Jira can answer 207, with a separate status for each issue.
        failed = {
            str(e.get("issueKey") or e.get("issueId")): "; ".join(e.get("errors") or ["failed"])
            for e in (data or {}).get("entries", [])
            if e.get("status", 200) >= 400
        }
        if failed:
            details = ", ".join(f"{key} ({why})" for key, why in failed.items())
            raise JiraError(
                f"{len(failed)} of {len(issues)} issues failed: {details}. The rest were moved."
            )
        return render({"moved": issues})

    # --- Versions and components ---------------------------------------------

    @tool(Access.READ)
    async def jira_list_versions(
        project: ProjectKey,
        query: Annotated[str | None, Field(description="Part of a name or description")] = None,
        status: Annotated[
            list[Literal["released", "unreleased", "archived"]] | None,
            Field(description="Defaults to all"),
        ] = None,
        offset: Offset = 0,
        limit: Limit = 50,
    ) -> str:
        """List a project's versions (releases), newest first."""
        data = await jira.get(
            f"{API}/project/{project}/version",
            {
                "query": query or None,
                "status": ",".join(status) if status else None,
                "orderBy": "-sequence",
                "startAt": offset,
                "maxResults": limit,
            },
        )
        versions = [_version(v) for v in data.get("values", [])]
        return render({"versions": versions, **page_info(data, offset, len(versions))})

    @tool(Access.WRITE)
    async def jira_save_version(
        version_id: Annotated[
            NumericId | None, Field(description="Version to change. Omit to create one")
        ] = None,
        project: Annotated[
            ProjectKey | None, Field(description="Project for a new version. Only when creating")
        ] = None,
        name: Annotated[str | None, Field(min_length=1, max_length=255)] = None,
        description: str | None = None,
        start_date: DueDate | None = None,
        release_date: DueDate | None = None,
        released: Annotated[
            bool | None, Field(description="Mark as released or not. Only for existing versions")
        ] = None,
        archived: bool | None = None,
    ) -> str:
        """Create a version (release), or change, release or archive one. Only the values
        given are changed."""
        values = {
            "name": name,
            "description": description,
            "startDate": start_date,
            "releaseDate": release_date,
            "released": released,
            "archived": archived,
        }
        body: dict[str, Any] = {k: v for k, v in values.items() if v is not None}
        if version_id is None:
            if project is None or name is None:
                raise JiraError("To create a version, give project and name.")
            if released is not None:
                raise JiraError("Create the version first, then release it.")
            body["projectId"] = await resolver.project_id(project)
            data = await jira.request("POST", f"{API}/version", Access.WRITE, json=body)
            return render({"created": _version(data)})
        if project is not None:
            raise JiraError("project is only for creating a version; omit it to change one.")
        if not body:
            raise JiraError("Nothing to update: give at least one value.")
        data = await jira.request("PUT", f"{API}/version/{version_id}", Access.WRITE, json=body)
        return render({"updated": _version(data)})

    @tool(Access.WRITE)
    async def jira_save_component(
        component_id: Annotated[
            NumericId | None, Field(description="Component to change. Omit to create one")
        ] = None,
        project: Annotated[
            ProjectKey | None, Field(description="Project for a new component. Only when creating")
        ] = None,
        name: Annotated[str | None, Field(min_length=1, max_length=255)] = None,
        description: str | None = None,
        lead: Annotated[str | None, Field(description="Name, email, account ID, or me")] = None,
    ) -> str:
        """Create a project component, or change one. Only the values given are changed.
        List components with jira_get_project."""
        body: dict[str, Any] = {}
        if name is not None:
            body["name"] = name
        if description is not None:
            body["description"] = description
        if component_id is None and (project is None or name is None):
            raise JiraError("To create a component, give project and name.")
        if component_id is not None and project is not None:
            raise JiraError("project is only for creating a component; omit it to change one.")
        if lead is not None:
            body["leadAccountId"] = await resolver.user(lead)
        if project is not None:
            body["project"] = await resolver.project_key(project)
            data = await jira.request("POST", f"{API}/component", Access.WRITE, json=body)
            return render({"created": _component(data)})
        if not body:
            raise JiraError("Nothing to update: give at least one value.")
        data = await jira.request("PUT", f"{API}/component/{component_id}", Access.WRITE, json=body)
        return render({"updated": _component(data)})

    # --- Bulk changes --------------------------------------------------------

    @tool(Access.WRITE)
    async def jira_bulk_edit(
        issues: BulkIssues,
        assignee: Annotated[
            str | None,
            Field(description="Name, email, account ID, or me. Use unassigned to clear"),
        ] = None,
        priority: str | None = None,
        labels: list[str] | None = None,
        components: Annotated[
            list[str] | None, Field(description="Names. All issues must be in one project")
        ] = None,
        fix_versions: Annotated[
            list[str] | None, Field(description="Names. All issues must be in one project")
        ] = None,
        list_change: Annotated[
            How, Field(description="How to apply labels, components and fix_versions")
        ] = "add",
        notify: Notify = True,
    ) -> str:
        """Make the same change to many issues. Runs in the background: check the result with
        jira_get_task_status. For other fields, use jira_update_issue on each issue."""
        keys = _unique(issues)
        edits: dict[str, Any] = {}
        actions: list[str] = []

        def option(values: list[Any]) -> str:
            if values:
                return list_change.upper()
            if list_change == "replace":
                return "REMOVE_ALL"
            raise JiraError("An empty list only makes sense with list_change=replace.")

        if assignee is not None:
            user = None
            if assignee.strip().casefold() != "unassigned":
                user = {"accountId": await resolver.user(assignee)}
            edits["singleSelectClearableUserPickerFields"] = [{"fieldId": "assignee", "user": user}]
            actions.append("assignee")
        if priority is not None:
            data = await jira.get(f"{API}/priority/search", {"priorityName": priority})
            edits["priority"] = {"priorityId": _named(data["values"], [priority], "priority")[0]}
            actions.append("priority")
        if labels is not None:
            edits["labelsFields"] = [
                {
                    "fieldId": "labels",
                    "bulkEditMultiSelectFieldOption": option(labels),
                    "labels": [{"name": label} for label in labels],
                }
            ]
            actions.append("labels")
        if components is not None or fix_versions is not None:
            projects = {key.rpartition("-")[0] for key in keys}
            if len(projects) > 1:
                raise JiraError(
                    "Components and versions belong to one project, but the issues are in "
                    f"several: {', '.join(sorted(projects))}. Make one call for each."
                )
            project = projects.pop()
        if components is not None:
            found = await jira.get(f"{API}/project/{project}/components")
            edits["multiselectComponents"] = {
                "fieldId": "components",
                "bulkEditMultiSelectFieldOption": option(components),
                "components": [
                    {"componentId": int(i)} for i in _named(found, components, "component")
                ],
            }
            actions.append("components")
        if fix_versions is not None:
            found = await jira.get(f"{API}/project/{project}/versions")
            edits["multipleVersionPickerFields"] = [
                {
                    "fieldId": "fixVersions",
                    "bulkEditMultiSelectFieldOption": option(fix_versions),
                    "versions": [{"versionId": i} for i in _named(found, fix_versions, "version")],
                }
            ]
            actions.append("fixVersions")
        if not actions:
            raise JiraError("Nothing to change: give at least one field.")
        data = await jira.request(
            "POST",
            f"{API}/bulk/issues/fields",
            Access.WRITE,
            json={
                "selectedIssueIdsOrKeys": keys,
                "selectedActions": actions,
                "editedFieldsInput": edits,
                "sendBulkNotification": notify,
            },
        )
        return render({"task_id": data["taskId"], "issues": len(keys), "fields": actions})

    @tool(Access.WRITE)
    async def jira_bulk_transition(
        issues: BulkIssues,
        transition: Annotated[
            str, Field(min_length=1, description="Transition name, or the target status")
        ],
        notify: Notify = True,
    ) -> str:
        """Move many issues to another status. Nothing is changed unless every issue can make
        the move. Runs in the background: check the result with jira_get_task_status."""
        keys = _unique(issues)
        wanted = transition.strip().casefold()
        moves: dict[str, list[str]] = defaultdict(list)
        problems: dict[str, str] = {}
        remaining = set(keys)
        for start in range(0, len(keys), TRANSITION_CHUNK):
            chunk = ",".join(keys[start : start + TRANSITION_CHUNK])
            cursor = None
            seen: set[str] = set()
            while True:
                data = await jira.get(
                    f"{API}/bulk/issues/transition",
                    {"issueIdsOrKeys": chunk, "startingAfter": cursor},
                )
                for group in data.get("availableTransitions", []):
                    options = group.get("transitions", [])
                    by_name = [t for t in options if t["transitionName"].casefold() == wanted]
                    by_status = [t for t in options if t["to"]["statusName"].casefold() == wanted]
                    matches = by_name or by_status
                    members = [key for key in group.get("issues", []) if key in remaining]
                    remaining.difference_update(members)
                    if len(matches) == 1:
                        moves[str(matches[0]["transitionId"])] += members
                        continue
                    names = ", ".join(t["transitionName"] for t in matches or options) or "none"
                    reason = "several match" if matches else "not available"
                    problems.update(dict.fromkeys(members, f"{reason}; options: {names}"))
                cursor = data.get("startingAfter")
                if not cursor or cursor in seen:
                    break
                seen.add(cursor)
        problems.update(dict.fromkeys(sorted(remaining), "not found, or no bulk transitions"))
        if problems:
            shown = "; ".join(f"{key}: {why}" for key, why in list(problems.items())[:20])
            raise JiraError(
                f"Nothing was changed. {len(problems)} of {len(keys)} issues cannot make the "
                f"transition {transition!r}: {shown}. Transitions that need extra fields must "
                "be done one by one with jira_transition_issue."
            )
        data = await jira.request(
            "POST",
            f"{API}/bulk/issues/transition",
            Access.WRITE,
            json={
                "bulkTransitionInputs": [
                    {"selectedIssueIdsOrKeys": members, "transitionId": transition_id}
                    for transition_id, members in moves.items()
                ],
                "sendBulkNotification": notify,
            },
        )
        return render({"task_id": data["taskId"], "issues": len(keys)})

    @tool(Access.READ)
    async def jira_get_task_status(
        task_id: Annotated[str, Field(pattern=r"^[A-Za-z0-9-]+$")],
    ) -> str:
        """Check a bulk change: its progress, and any issues that failed and why."""
        data = await jira.get(f"{API}/bulk/queue/{task_id}")
        failed = data.get("failedAccessibleIssues") or {}
        hidden = data.get("invalidOrInaccessibleIssueCount") or 0
        status = data.get("status")
        finished = status in ("COMPLETE", "FAILED", "CANCELLED", "DEAD")
        result: dict[str, Any] = {
            "task_id": task_id,
            "status": status,
            "finished": finished,
            "progress_percent": data.get("progressPercent"),
        }
        if finished:
            result |= {
                "total": data.get("totalIssueCount"),
                "succeeded": len(data.get("processedAccessibleIssues") or []),
                "failed": len(failed),
                "invalid_or_not_visible": hidden,
                "all_succeeded": status == "COMPLETE" and not failed and not hidden,
            }
        if failed:
            result["failures_by_issue_id"] = failed
            result["note"] = "jira_get_issue accepts these issue IDs."
        return render(result)


def _unique(issues: list[str]) -> list[str]:
    return list(dict.fromkeys(key.upper() for key in issues))


def _named(items: list[dict[str, Any]], names: list[str], kind: str) -> list[str]:
    """Return the IDs of the named items, in order. Every name must match exactly one."""
    ids = []
    for name in names:
        found = [i for i in items if i["name"].casefold() == name.strip().casefold()]
        if len(found) != 1:
            options = ", ".join(i["name"] for i in items[:50]) or "none"
            problem = "Several match" if found else "There is no"
            raise JiraError(f"{problem} {kind} {name!r}. Found: {options}")
        ids.append(str(found[0]["id"]))
    return ids


def _sprint(sprint: dict[str, Any]) -> dict[str, Any]:
    keys = ("id", "name", "state", "startDate", "endDate", "completeDate", "goal")
    return {k: sprint[k] for k in keys if sprint.get(k)}


def _version(version: dict[str, Any]) -> dict[str, Any]:
    keys = ("id", "name", "description", "startDate", "releaseDate", "released", "archived")
    return {k: version[k] for k in (*keys, "overdue") if version.get(k) is not None}


def _component(component: dict[str, Any]) -> dict[str, Any]:
    out = {k: component.get(k) for k in ("id", "name", "description") if component.get(k)}
    if component.get("lead"):
        out["lead"] = simplify(component["lead"])
    return out

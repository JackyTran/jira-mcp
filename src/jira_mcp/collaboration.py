"""Tools for links, worklogs, attachments and watchers."""

import asyncio
from typing import Annotated, Any

from pydantic import Field

from .adf import from_markdown
from .client import JiraError
from .common import (
    IssueKey,
    Kit,
    Limit,
    Markdown,
    NumericId,
    Offset,
    Overwrite,
    guard_rich_text,
    page_info,
)
from .files import create_download, read_upload
from .output import render, simplify
from .policy import Access
from .resolve import API, format_moment

Duration = Annotated[
    str,
    Field(
        pattern=r"^\d+(\.\d+)?[wdhm]( \d+(\.\d+)?[wdhm])*$",
        description="Time such as 45m, 3h or 1d 4h",
    ),
]
Started = Annotated[
    str,
    Field(
        description="When the work began: a date-time, in the user's time zone unless it "
        "has an offset"
    ),
]
Remaining = Annotated[
    str,
    Field(
        pattern=r"^(auto|leave|\d+(\.\d+)?[wdhm]( \d+(\.\d+)?[wdhm])*)$",
        description="Remaining estimate: auto adjusts it, leave keeps it, or give a new "
        "value such as 2h",
    ),
]
People = Annotated[list[str], Field(max_length=50, description="Names, emails, account IDs or me")]


def register(kit: Kit) -> None:
    config, jira, resolver, tool = kit.config, kit.jira, kit.resolver, kit.tool

    # --- Links ---------------------------------------------------------------

    @tool(Access.WRITE, additive=True, idempotent=True)
    async def jira_link_issues(
        issue: IssueKey,
        relation: Annotated[
            str,
            Field(
                min_length=1,
                description='How issue relates to other_issue, such as "blocks", '
                '"is blocked by" or "relates to"',
            ),
        ],
        other_issue: IssueKey,
    ) -> str:
        """Link two issues. Reads as a sentence: issue, relation, other_issue."""
        types = (await jira.get(f"{API}/issueLinkType"))["issueLinkTypes"]
        wanted = " ".join(relation.casefold().split())
        # (type, whether ``issue`` is on the outward side), unless both sides read the same.
        found = [(t, True) for t in types if t["outward"].casefold() == wanted]
        found += [
            (t, False)
            for t in types
            if t["inward"].casefold() == wanted and t["inward"] != t["outward"]
        ]
        if len(found) != 1:
            options = "; ".join(
                t["outward"] if t["inward"] == t["outward"] else f"{t['outward']} / {t['inward']}"
                for t in types
            )
            problem = "Several link types match" if found else "No link type matches"
            raise JiraError(f"{problem} {relation!r}. Available relations: {options}")
        link_type, outward = found[0]
        # In a create request, inwardIssue is the issue the outward phrase describes.
        first, second = (issue, other_issue) if outward else (other_issue, issue)
        await jira.request(
            "POST",
            f"{API}/issueLink",
            Access.WRITE,
            json={
                "type": {"id": link_type["id"]},
                "inwardIssue": _reference(first),
                "outwardIssue": _reference(second),
            },
            idempotent=True,
        )
        result: dict[str, Any] = {"issue": issue, "relation": relation, "other_issue": other_issue}
        # Creating a link returns nothing, so read it back for its ID and actual direction.
        try:
            data = await jira.get(f"{API}/issue/{issue}", {"fields": "issuelinks"})
        except JiraError as exc:
            return render({**result, "note": f"Link created, but reading it back failed: {exc}"})
        symmetric = link_type["inward"] == link_type["outward"]
        reversed_id = None
        for link in data["fields"].get("issuelinks", []):
            side = "outwardIssue" if "outwardIssue" in link else "inwardIssue"
            target = link.get(side) or {}
            if link["type"]["id"] != link_type["id"] or other_issue.upper() not in (
                target.get("key"),
                target.get("id"),
            ):
                continue
            if symmetric or (side == "outwardIssue") == outward:
                return render({**result, "link_id": link["id"]})
            reversed_id = link["id"]
        if reversed_id:
            raise JiraError(
                f"Jira shows only a link in the opposite direction (link {reversed_id}). "
                "Check both issues in Jira before changing anything else."
            )
        return render({**result, "note": "Jira accepted the link but does not list it yet."})

    @tool(Access.DESTRUCTIVE)
    async def jira_unlink_issues(
        link_id: Annotated[
            NumericId, Field(description="Link ID, from issuelinks in jira_get_issue")
        ],
    ) -> str:
        """Remove a link between two issues. The issues themselves are kept."""
        link = await jira.get(f"{API}/issueLink/{link_id}")
        await jira.request("DELETE", f"{API}/issueLink/{link_id}", Access.DESTRUCTIVE)
        return render(
            {
                "removed_link": link_id,
                "type": link["type"]["name"],
                "issues": [link["inwardIssue"].get("key"), link["outwardIssue"].get("key")],
            }
        )

    @tool(Access.WRITE, additive=True)
    async def jira_add_web_link(
        issue: IssueKey,
        url: Annotated[str, Field(pattern=r"^https?://\S+$")],
        title: Annotated[str, Field(min_length=1, max_length=255)],
    ) -> str:
        """Add a link from an issue to a web page."""
        data = await jira.request(
            "POST",
            f"{API}/issue/{issue}/remotelink",
            Access.WRITE,
            json={"object": {"url": url, "title": title}},
        )
        return render({"issue": issue, "web_link_id": data["id"]})

    # --- Worklogs ------------------------------------------------------------

    @tool(Access.READ)
    async def jira_list_worklogs(issue: IssueKey, offset: Offset = 0, limit: Limit = 50) -> str:
        """List the time logged on an issue."""
        data = await jira.get(
            f"{API}/issue/{issue}/worklog", {"startAt": offset, "maxResults": limit}
        )
        worklogs = [
            {
                "id": w["id"],
                "author": simplify(w.get("author")),
                "started": w.get("started"),
                "time_spent": w.get("timeSpent"),
                "seconds": w.get("timeSpentSeconds"),
                "comment": simplify(w.get("comment")),
            }
            for w in data.get("worklogs", [])
        ]
        return render({"worklogs": worklogs, **page_info(data, offset, len(worklogs))})

    @tool(Access.WRITE, additive=True)
    async def jira_add_worklog(
        issue: IssueKey,
        time_spent: Duration,
        started: Started | None = None,
        comment: Markdown | None = None,
        remaining_estimate: Remaining = "auto",
    ) -> str:
        """Log time spent on an issue, as the current user. Starts now if started is omitted."""
        body: dict[str, Any] = {"timeSpent": time_spent}
        if started is not None:
            body["started"] = format_moment(await resolver.moment(started), colon=False)
        if comment:
            body["comment"] = from_markdown(comment)
        data = await jira.request(
            "POST",
            f"{API}/issue/{issue}/worklog",
            Access.WRITE,
            params=_estimate(remaining_estimate),
            json=body,
        )
        return render(
            {"issue": issue, "worklog_id": data["id"], "time_spent": data.get("timeSpent")}
        )

    @tool(Access.WRITE)
    async def jira_update_worklog(
        issue: IssueKey,
        worklog_id: NumericId,
        time_spent: Duration | None = None,
        started: Started | None = None,
        comment: Markdown | None = None,
        remaining_estimate: Remaining = "auto",
        overwrite_rich_content: Overwrite = False,
    ) -> str:
        """Change a worklog. Only the values given are changed."""
        if time_spent is None and started is None and comment is None:
            raise JiraError("Nothing to update: give time_spent, started or comment.")
        path = f"{API}/issue/{issue}/worklog/{worklog_id}"
        current = await jira.get(path)
        # Send every value back, so that nothing omitted can be reset.
        body = {k: current[k] for k in ("started", "comment", "visibility") if current.get(k)}
        if time_spent is not None:
            body["timeSpent"] = time_spent
        else:
            body["timeSpentSeconds"] = current["timeSpentSeconds"]
        if started is not None:
            body["started"] = format_moment(await resolver.moment(started), colon=False)
        if comment is not None:
            if not overwrite_rich_content:
                guard_rich_text({"comment": current.get("comment")}, {})
            body["comment"] = from_markdown(comment)
        data = await jira.request(
            "PUT", path, Access.WRITE, params=_estimate(remaining_estimate), json=body
        )
        return render(
            {"issue": issue, "updated_worklog": worklog_id, "time_spent": data.get("timeSpent")}
        )

    @tool(Access.DESTRUCTIVE)
    async def jira_delete_worklog(
        issue: IssueKey, worklog_id: NumericId, remaining_estimate: Remaining = "auto"
    ) -> str:
        """Permanently delete a worklog. This cannot be undone."""
        await jira.request(
            "DELETE",
            f"{API}/issue/{issue}/worklog/{worklog_id}",
            Access.DESTRUCTIVE,
            params=_estimate(remaining_estimate),
        )
        return render({"issue": issue, "deleted_worklog": worklog_id})

    # --- Attachments ---------------------------------------------------------

    if root := config.file_root:

        @tool(Access.WRITE, additive=True)
        async def jira_upload_attachment(
            issue: IssueKey,
            file: Annotated[
                str, Field(min_length=1, description="Path of a file in the allowed folder")
            ],
        ) -> str:
            """Attach a local file to an issue. Everyone who can see the issue can open it."""
            name, data = await asyncio.to_thread(read_upload, root, file)
            added = await jira.request(
                "POST", f"{API}/issue/{issue}/attachments", Access.WRITE, file=(name, data)
            )
            return render({"issue": issue, "attached": [simplify(a) for a in added]})

        @tool(Access.READ, writes_file=True)
        async def jira_download_attachment(
            attachment_id: Annotated[
                NumericId, Field(description="ID from attachment in jira_get_issue")
            ],
        ) -> str:
            """Save an attachment into the allowed local folder, without replacing any file.
            Do not open or run it unless the user asks."""
            info = await jira.get(f"{API}/attachment/{attachment_id}")
            path, handle = create_download(root, info["filename"])
            done = False
            try:
                with handle:
                    # redirect=false makes Jira send the file itself, not another host.
                    await jira.request(
                        "GET",
                        f"{API}/attachment/content/{attachment_id}",
                        Access.READ,
                        params={"redirect": "false"},
                        save_to=handle,
                        idempotent=True,
                    )
                    size = handle.tell()
                if size != info["size"]:
                    raise JiraError(
                        f"The download is incomplete: got {size} of {info['size']} bytes."
                    )
                done = True
            finally:
                if not done:
                    path.unlink(missing_ok=True)
            return render({"saved_to": str(path), "bytes": size, "original_name": info["filename"]})

    @tool(Access.DESTRUCTIVE)
    async def jira_delete_attachment(attachment_id: NumericId) -> str:
        """Permanently delete an attachment. This cannot be undone."""
        info = await jira.get(f"{API}/attachment/{attachment_id}")
        await jira.request("DELETE", f"{API}/attachment/{attachment_id}", Access.DESTRUCTIVE)
        return render({"deleted_attachment": attachment_id, "filename": info.get("filename")})

    # --- Watchers ------------------------------------------------------------

    @tool(Access.WRITE, idempotent=True)
    async def jira_update_watchers(
        issue: IssueKey, add: People | None = None, remove: People | None = None
    ) -> str:
        """Add or remove watchers of an issue, and return who watches it now."""
        if not add and not remove:
            raise JiraError("Nothing to change: give add or remove.")
        # Resolve every name first, so that a wrong name changes nothing.
        adding = [(who, await resolver.user(who)) for who in add or []]
        removing = [(who, await resolver.user(who)) for who in remove or []]
        if {i for _, i in adding} & {i for _, i in removing}:
            raise JiraError("The same person is in both add and remove.")
        path = f"{API}/issue/{issue}/watchers"
        done: list[str] = []
        try:
            for who, account_id in adding:
                await jira.request("POST", path, Access.WRITE, json=account_id, idempotent=True)
                done.append(f"added {who}")
            for who, account_id in removing:
                await jira.request(
                    "DELETE",
                    path,
                    Access.WRITE,
                    params={"accountId": account_id},
                    idempotent=True,
                )
                done.append(f"removed {who}")
        except JiraError as exc:
            applied = ", ".join(done) or "nothing"
            raise JiraError(f"{exc} Already applied: {applied}.", exc.status) from None
        data = await jira.get(path)
        return render(
            {
                "issue": issue,
                "changes": done,
                "watch_count": data.get("watchCount"),
                "watchers": simplify(data.get("watchers", [])),
            }
        )


def _reference(issue: str) -> dict[str, str]:
    return {"id": issue} if issue.isdecimal() else {"key": issue.upper()}


def _estimate(remaining: str) -> dict[str, Any]:
    if remaining in ("auto", "leave"):
        return {"adjustEstimate": remaining}
    return {"adjustEstimate": "new", "newEstimate": remaining}

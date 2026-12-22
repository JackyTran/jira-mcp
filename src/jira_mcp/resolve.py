"""Turn names people use into the identifiers Jira needs."""

import re
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .adf import from_markdown
from .client import JiraClient, JiraError

API = "/rest/api/3"
_ACCOUNT_ID = re.compile(r"\d+:[0-9a-fA-F-]{36}|[0-9a-f]{24}|(?:qm|ug|712020):\S+")
_NAMED_TYPES = {"priority", "version", "component", "resolution", "group"}


class Resolver:
    def __init__(self, client: JiraClient) -> None:
        self._client = client
        self._fields: list[dict[str, Any]] | None = None

    # --- Fields ---

    async def fields(self) -> list[dict[str, Any]]:
        if self._fields is None:
            self._fields = await self._client.get(f"{API}/field")
        return self._fields

    async def field(self, name: str) -> dict[str, Any]:
        """Find a field by ID or display name. Never guess between several."""
        found = _match(await self.fields(), name)
        if not found:
            # The field may have been added since the list was cached.
            self._fields = None
            found = _match(await self.fields(), name)
        if not found:
            raise JiraError(f"No field is named {name!r}. Use jira_find_fields to search.")
        if len(found) > 1:
            options = ", ".join(f"{f['id']} ({f['name']})" for f in found)
            raise JiraError(f"Several fields are named {name!r}. Use one of these IDs: {options}")
        return found[0]

    async def field_names(self) -> dict[str, str]:
        return {f["id"]: f["name"] for f in await self.fields()}

    async def field_values(self, values: dict[str, Any]) -> dict[str, Any]:
        """Convert ``{name or ID: simple value}`` to what the Jira API expects."""
        out: dict[str, Any] = {}
        for name, value in values.items():
            field = await self.field(name)
            if field["id"] in out:
                raise JiraError(f"Field {field['name']!r} was given more than once.")
            out[field["id"]] = await self._coerce(field, value)
        return out

    async def _coerce(self, field: dict[str, Any], value: Any) -> Any:
        schema = field.get("schema") or {}
        if value is None:
            return None
        if is_rich_text(field):
            return from_markdown(value) if isinstance(value, str) else value
        kind = schema.get("type")
        if kind == "array" and isinstance(value, list):
            return [await self._scalar(schema.get("items"), item) for item in value]
        return await self._scalar(kind, value)

    async def _scalar(self, kind: str | None, value: Any) -> Any:
        if not isinstance(value, str):
            return value
        if kind == "option":
            return {"value": value}
        if kind == "user":
            return {"accountId": await self.user(value)}
        if kind in _NAMED_TYPES:
            return {"name": value}
        return value

    # --- Users ---

    async def user(self, who: str, *, issue: str | None = None, project: str | None = None) -> str:
        """Return the account ID for a name, email, account ID or ``me``."""
        who = who.strip()
        if who.lower() == "me":
            return str((await self._client.get(f"{API}/myself"))["accountId"])
        if _ACCOUNT_ID.fullmatch(who):
            return who
        users = await self.find_users(who, issue=issue, project=project)
        wanted = who.casefold()
        exact = [
            u
            for u in users
            if wanted in (u.get("displayName", "").casefold(), u.get("emailAddress", "").casefold())
        ]
        matches = exact or users
        if len(matches) == 1:
            return str(matches[0]["accountId"])
        if not matches:
            scope = " who can be assigned here" if issue or project else ""
            raise JiraError(f"No user{scope} matches {who!r}.")
        options = "; ".join(f"{u.get('displayName')} = {u['accountId']}" for u in matches[:10])
        raise JiraError(f"Several users match {who!r}. Use an account ID: {options}")

    async def find_users(
        self,
        query: str,
        *,
        issue: str | None = None,
        project: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"query": query, "maxResults": limit}
        path = f"{API}/user/search"
        if issue or project:
            path = f"{API}/user/assignable/search"
            params |= {"issueKey": issue} if issue else {"project": project}
        users: list[dict[str, Any]] = await self._client.get(path, params)
        return [
            u
            for u in users
            if u.get("active", True) and u.get("accountType", "atlassian") == "atlassian"
        ]

    # --- Times ---

    async def moment(self, text: str) -> datetime:
        """Parse a time, using the user's Jira time zone when it has no offset."""
        try:
            moment = datetime.fromisoformat(text.strip())
        except ValueError:
            return parse_moment(text, None)
        if moment.tzinfo is not None:
            return moment
        me = await self._client.get(f"{API}/myself")
        return parse_moment(text, me.get("timeZone"))

    # --- Projects ---

    async def project_id(self, project: str) -> int:
        if project.isdecimal():
            return int(project)
        return int((await self._client.get(f"{API}/project/{project}"))["id"])

    async def project_key(self, project: str) -> str:
        if not project.isdecimal():
            return project
        return str((await self._client.get(f"{API}/project/{project}"))["key"])

    # --- Transitions ---

    async def transition(self, issue: str, wanted: str) -> dict[str, Any]:
        """Find an available transition by ID, name or target status."""
        data = await self._client.get(f"{API}/issue/{issue}/transitions")
        available: list[dict[str, Any]] = data.get("transitions", [])
        target = wanted.strip().casefold()
        by_id = [t for t in available if t["id"] == wanted.strip()]
        by_name = [t for t in available if t["name"].casefold() == target]
        by_status = [t for t in available if t["to"]["name"].casefold() == target]
        matches = by_id or by_name or by_status
        if len(matches) == 1:
            return matches[0]
        options = ", ".join(
            f"{t['id']} = {t['name']} (to {t['to']['name']})" for t in matches or available
        )
        if matches:
            raise JiraError(f"Several transitions match {wanted!r}. Use an ID: {options}")
        raise JiraError(
            f"Transition {wanted!r} is not available for {issue}. Available: {options or 'none'}"
        )


def is_rich_text(field: dict[str, Any]) -> bool:
    if field["id"] in ("description", "environment"):
        return True
    return str((field.get("schema") or {}).get("custom", "")).endswith(":textarea")


def _match(fields: list[dict[str, Any]], name: str) -> list[dict[str, Any]]:
    by_id = [f for f in fields if f["id"] == name]
    return by_id or [f for f in fields if f["name"].casefold() == name.strip().casefold()]


def parse_moment(text: str, zone_name: str | None) -> datetime:
    """Parse a date or date-time. Without an offset, it is read in the given time zone."""
    try:
        moment = datetime.fromisoformat(text.strip())
    except ValueError:
        raise JiraError(
            f"{text!r} is not a valid date or time. Use 2026-01-31 or 2026-01-31T09:00+01:00."
        ) from None
    if moment.tzinfo is None:
        try:
            moment = moment.replace(tzinfo=ZoneInfo(zone_name or ""))
        except (ZoneInfoNotFoundError, ValueError, OSError):
            raise JiraError(
                f"The time zone for {text!r} is unknown. Add an offset, such as T09:00+01:00."
            ) from None
    return moment


def format_moment(moment: datetime, *, colon: bool) -> str:
    """Format for Jira: sprints use an offset like +01:00, worklogs one like +0100."""
    offset = moment.strftime("%z")[:5]
    if colon:
        offset = f"{offset[:3]}:{offset[3:]}"
    return moment.strftime("%Y-%m-%dT%H:%M:%S.") + f"{moment.microsecond // 1000:03d}{offset}"

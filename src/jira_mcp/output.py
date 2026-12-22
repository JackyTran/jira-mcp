"""Shape Jira responses into compact text for the model."""

import json
from typing import Any

from .adf import is_adf, to_markdown
from .client import JiraError

MAX_CHARS = 60_000
_TEXT_LIMITS = (8_000, 2_000, 500)
_NOISE = {"self", "avatarUrls", "iconUrl", "expand", "avatarId", "entityId", "hierarchyLevel"}


def simplify(value: Any) -> Any:
    """Reduce Jira objects to the parts a reader needs."""
    if is_adf(value):
        return to_markdown(value)[0]
    if isinstance(value, list):
        return [simplify(item) for item in value]
    if not isinstance(value, dict):
        return value
    if "accountId" in value:
        return {"name": value.get("displayName"), "accountId": value["accountId"]}
    if "key" in value and isinstance(value.get("fields"), dict):
        inner = value["fields"]
        return {
            "key": value["key"],
            "summary": inner.get("summary"),
            "status": simplify(inner.get("status")),
        }
    if "inwardIssue" in value or "outwardIssue" in value:
        side = "inward" if "inwardIssue" in value else "outward"
        return {
            "id": value.get("id"),
            "relation": (value.get("type") or {}).get(side),
            "issue": simplify(value[f"{side}Issue"]),
        }
    if "filename" in value and "mimeType" in value:
        return {k: value.get(k) for k in ("id", "filename", "size", "mimeType", "created")}
    if "projectTypeKey" in value:
        return {"key": value.get("key"), "name": value.get("name")}
    if "value" in value and "id" in value:
        child = value.get("child")
        return f"{value['value']} > {child['value']}" if child else value["value"]
    if "name" in value and "id" in value:
        return value["name"]
    return {k: simplify(v) for k, v in value.items() if k not in _NOISE}


def issue_view(
    issue: dict[str, Any], names: dict[str, str], requested: set[str], site_url: str
) -> dict[str, Any]:
    out: dict[str, Any] = {"key": issue.get("key"), "url": f"{site_url}/browse/{issue.get('key')}"}
    for field_id, value in issue.get("fields", {}).items():
        if value in (None, [], {}) and field_id not in requested:
            continue
        label = field_id
        if field_id.startswith("customfield_") and field_id in names:
            label = f"{names[field_id]} ({field_id})"
        out[label] = simplify(value)
    return out


def render(data: dict[str, Any]) -> str:
    """Serialise a result, shortening long text if it is over the size cap."""
    text = _dump(data)
    if len(text) <= MAX_CHARS:
        return text
    for limit in _TEXT_LIMITS:
        shortened = _shorten(data, limit)
        shortened["truncated"] = (
            f"Text longer than {limit} characters was cut and marked. To read it in full, "
            "request fewer items, or one issue with only the field you need."
        )
        text = _dump(shortened)
        if len(text) <= MAX_CHARS:
            return text
    raise JiraError("The result is too large. Request fewer fields or a lower limit.")


def _dump(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def _shorten(value: Any, limit: int) -> Any:
    if isinstance(value, str) and len(value) > limit:
        return f"{value[:limit]}… [cut: {len(value) - limit} more characters]"
    if isinstance(value, list):
        return [_shorten(item, limit) for item in value]
    if isinstance(value, dict):
        return {k: _shorten(v, limit) for k, v in value.items()}
    return value

"""Safety policy: which kinds of operation each mode permits."""

from enum import StrEnum

from mcp.server.mcpserver.exceptions import ToolError


class Access(StrEnum):
    READ = "read"
    WRITE = "write"
    DESTRUCTIVE = "destructive"


class Mode(StrEnum):
    READ_ONLY = "read-only"
    READ_WRITE = "read-write"
    FULL = "full"


_ALLOWED = {
    Mode.READ_ONLY: {Access.READ},
    Mode.READ_WRITE: {Access.READ, Access.WRITE},
    Mode.FULL: {Access.READ, Access.WRITE, Access.DESTRUCTIVE},
}


def allows(mode: Mode, access: Access) -> bool:
    return access in _ALLOWED[mode]


def enforce(mode: Mode, access: Access, method: str) -> None:
    """Raise unless ``mode`` permits the call. Runs before every Jira request."""
    if method != "GET" and access is Access.READ and method != "POST":
        raise ValueError(f"{method} cannot be classified as a read")
    if method == "DELETE" and access is not Access.DESTRUCTIVE:
        raise ValueError("DELETE must be classified as destructive")
    if not allows(mode, access):
        needed = Mode.FULL if access is Access.DESTRUCTIVE else Mode.READ_WRITE
        raise ToolError(
            f"Blocked: this is a {access} operation and the server runs in {mode} mode. "
            f"The user can allow it by setting JIRA_MODE={needed} and restarting the server."
        )

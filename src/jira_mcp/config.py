"""Settings, read from environment variables."""

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import TypeVar
from urllib.parse import urlsplit

from .policy import Mode


class ConfigError(Exception):
    """A setting is missing or invalid. Messages never contain the token."""


class TokenType(StrEnum):
    CLASSIC = "classic"
    SCOPED = "scoped"


E = TypeVar("E", bound=StrEnum)
_LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR")


@dataclass(frozen=True)
class Config:
    site_url: str
    email: str = field(repr=False)
    api_token: str = field(repr=False)
    token_type: TokenType = TokenType.CLASSIC
    cloud_id: str | None = None
    mode: Mode = Mode.READ_WRITE
    file_root: Path | None = None
    max_retry_wait: float = 30.0
    log_level: str = "INFO"

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "Config":
        source = os.environ if env is None else env

        def get(name: str) -> str:
            return source.get(name, "").strip()

        required = ("JIRA_SITE_URL", "JIRA_EMAIL", "JIRA_API_TOKEN")
        missing = [name for name in required if not get(name)]
        if missing:
            raise ConfigError(f"missing required setting(s): {', '.join(missing)}")

        if get("JIRA_PROJECTS"):
            # Refuse to start: silently ignoring a restriction would be unsafe.
            raise ConfigError("JIRA_PROJECTS is not supported yet; unset it to continue")

        token = get("JIRA_API_TOKEN")
        if not token.isascii() or not token.isprintable() or " " in token:
            raise ConfigError("JIRA_API_TOKEN contains characters that are not valid in a token")

        cloud_id = get("JIRA_CLOUD_ID") or None
        if cloud_id and not re.fullmatch(r"[A-Za-z0-9-]+", cloud_id):
            raise ConfigError("JIRA_CLOUD_ID must contain only letters, digits and hyphens")

        raw_wait = get("JIRA_MAX_RETRY_WAIT") or "30"
        if not raw_wait.isdecimal() or int(raw_wait) > 600:
            raise ConfigError("JIRA_MAX_RETRY_WAIT must be a whole number from 0 to 600")

        log_level = (get("JIRA_LOG_LEVEL") or "INFO").upper()
        if log_level not in _LOG_LEVELS:
            raise ConfigError(f"JIRA_LOG_LEVEL must be one of: {', '.join(_LOG_LEVELS).lower()}")

        return cls(
            site_url=_site_url(get("JIRA_SITE_URL")),
            email=get("JIRA_EMAIL"),
            api_token=token,
            token_type=_choice(TokenType, "JIRA_TOKEN_TYPE", get("JIRA_TOKEN_TYPE") or "classic"),
            cloud_id=cloud_id,
            mode=_choice(Mode, "JIRA_MODE", get("JIRA_MODE") or "read-write"),
            file_root=_file_root(get("JIRA_FILE_ROOT")),
            max_retry_wait=float(raw_wait),
            log_level=log_level,
        )


def _choice(enum: type[E], name: str, value: str) -> E:
    try:
        return enum(value.lower())
    except ValueError:
        raise ConfigError(f"{name} must be one of: {', '.join(enum)}") from None


def _file_root(value: str) -> Path | None:
    if not value:
        return None
    path = Path(value).expanduser()
    if not path.is_absolute() or not path.is_dir():
        raise ConfigError("JIRA_FILE_ROOT must be the absolute path of an existing folder")
    resolved = path.resolve()
    if resolved == Path(resolved.anchor):
        raise ConfigError("JIRA_FILE_ROOT must not be the root of a drive")
    return resolved


def _site_url(value: str) -> str:
    problem = "JIRA_SITE_URL must look like https://example.atlassian.net"
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError:
        raise ConfigError(problem) from None
    if (
        parts.scheme != "https"
        or not parts.hostname
        or parts.username is not None
        or parts.path not in ("", "/")
        or parts.query
        or parts.fragment
    ):
        raise ConfigError(problem)
    return f"https://{parts.hostname}" + (f":{port}" if port else "")

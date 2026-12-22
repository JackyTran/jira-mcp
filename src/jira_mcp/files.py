"""Local file access, confined to JIRA_FILE_ROOT."""

import os
import re
from pathlib import Path
from typing import BinaryIO

from .client import JiraError

MAX_UPLOAD_BYTES = 100 * 1024 * 1024
_RESERVED = re.compile(r"(?i)(con|prn|aux|nul|com\d|lpt\d)(\..*)?")


def read_upload(root: Path, name: str) -> tuple[str, bytes]:
    """Read a file inside ``root``. Links that lead outside it are refused."""
    try:
        path = (root / name).resolve(strict=True)
    except (OSError, ValueError, RuntimeError):
        raise JiraError(f"No file {name!r} in the allowed folder {root}.") from None
    if not path.is_relative_to(root):
        raise JiraError(f"Refused: {name!r} is outside the allowed folder {root}.")
    if not path.is_file():
        raise JiraError(f"{name!r} is not a regular file.")
    try:
        with path.open("rb") as handle:
            data = handle.read(MAX_UPLOAD_BYTES + 1)
    except OSError as exc:
        raise JiraError(f"Could not read {name!r}: {exc.strerror}.") from None
    if len(data) > MAX_UPLOAD_BYTES:
        raise JiraError(f"{name!r} is over the {MAX_UPLOAD_BYTES // 1024**2} MB upload limit.")
    return path.name, data


def create_download(root: Path, wanted: str) -> tuple[Path, BinaryIO]:
    """Create a new file directly inside ``root``, never replacing an existing one.

    ``wanted`` may come from Jira, so it is reduced to a harmless file name.
    """
    name = safe_name(wanted)
    stem, dot, extension = name.partition(".")
    for number in range(1000):
        path = root / (name if number == 0 else f"{stem} ({number}){dot}{extension}")
        try:
            # O_EXCL fails if the name exists, including as a dangling link.
            descriptor = os.open(
                path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0), 0o600
            )
        except FileExistsError:
            continue
        except OSError as exc:
            raise JiraError(f"Could not create {name!r}: {exc.strerror}.") from None
        return path, os.fdopen(descriptor, "wb")
    raise JiraError(f"Too many files are already named like {name!r}.")


def safe_name(wanted: str) -> str:
    name = re.split(r"[/\\]", wanted)[-1]
    name = re.sub(r'[\x00-\x1f\x7f<>:"|?*\u202a-\u202e\u2066-\u2069]', "_", name)
    # No hidden files: names such as .mcp.json can configure other programs.
    name = name.strip(" .")
    if not name or _RESERVED.fullmatch(name):
        name = f"attachment_{name}".rstrip("_")
    if len(name.encode()) > 200:
        stem, dot, extension = name.rpartition(".")
        extension = extension if dot and len(extension) <= 10 else ""
        name = (stem or name).encode()[:180].decode(errors="ignore")
        name += f".{extension}" if extension else ""
    return name

"""Command-line entry point: serve MCP over stdio."""

import logging
import sys

from .config import Config, ConfigError
from .server import build_server


def main() -> None:
    try:
        config = Config.from_env()
    except ConfigError as exc:
        print(f"jira-mcp: {exc}", file=sys.stderr)
        raise SystemExit(2) from None
    # stdout carries the MCP protocol, so logs must go to stderr.
    logging.basicConfig(
        stream=sys.stderr,
        level=config.log_level,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    # httpx logs full URLs, which can contain search text.
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)
    build_server(config).run("stdio")


if __name__ == "__main__":
    main()

"""The `fabrouter` command: `add` / `remove` configure an agent; `ci` checks a repository's
parts and writes a report (the GitHub Action runs it); anything else runs the MCP server."""

from __future__ import annotations

import sys


def main(argv: list[str] | None = None) -> None:
    args = sys.argv[1:] if argv is None else argv
    if args and args[0] in ("add", "remove"):
        from fabrouter import install

        raise SystemExit(install.main(args))
    if args and args[0] == "ci":
        from fabrouter import ci

        raise SystemExit(ci.main(args[1:]))
    from fabrouter import server

    server.main()

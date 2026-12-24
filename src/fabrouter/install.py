"""`fabrouter add` / `fabrouter remove`: connect FabRouter to an AI agent's MCP config.

Clients with their own CLI (Claude Code, Codex, Gemini CLI) are configured through it. The others get their JSON
config file edited in place: other servers and keys are kept, the old file is backed up next to it, and a file that
does not parse is left alone. Running it twice changes nothing.

Imports nothing heavy, so it works even where CadQuery is slow to load.
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

NAME = "fabrouter"
HOSTED_URL = "https://fabrouter.vbottechnologies.com/mcp"


class InstallError(Exception):
    """A problem the user must fix; the message says how."""


def home() -> pathlib.Path:
    return pathlib.Path(os.environ.get("HOME") or pathlib.Path.home())


def appdata() -> pathlib.Path:
    return pathlib.Path(os.environ.get("APPDATA") or home() / "AppData" / "Roaming")


def local_command() -> str:
    """Absolute path to the `fabrouter` command: desktop apps do not inherit the shell's PATH."""
    found = shutil.which(NAME)
    if found:
        return str(pathlib.Path(found).resolve())
    sibling = pathlib.Path(sys.executable).with_name(
        NAME + (".exe" if os.name == "nt" else "")
    )
    return str(sibling) if sibling.exists() else NAME


@dataclass(frozen=True)
class Client:
    id: str
    label: str
    config: Callable[[pathlib.Path | None], pathlib.Path] | None = (
        None  # JSON clients: (project dir) -> file
    )
    section: str = "mcpServers"  # top-level key that holds the servers
    entry: Callable[[bool], dict[str, Any]] | None = (
        None  # JSON clients: (local) -> server entry
    )
    cli: str | None = None  # CLI clients: the program to run
    add_args: Callable[[bool], list[str]] | None = None
    remove_args: list[str] | None = None
    hosted_only_note: str | None = (
        None  # clients that cannot take a remote server in their config file
    )
    project_ok: bool = False

    def detected(self) -> bool:
        if self.cli:
            return shutil.which(self.cli) is not None
        assert self.config is not None
        return self.config(None).parent.exists()


def _vscode_user() -> pathlib.Path:
    if sys.platform == "darwin":
        return home() / "Library" / "Application Support" / "Code" / "User"
    if os.name == "nt":
        return appdata() / "Code" / "User"
    return (
        pathlib.Path(os.environ.get("XDG_CONFIG_HOME") or home() / ".config")
        / "Code"
        / "User"
    )


def _claude_desktop() -> pathlib.Path:
    if sys.platform == "darwin":
        return home() / "Library" / "Application Support" / "Claude"
    if os.name == "nt":
        return appdata() / "Claude"
    return (
        pathlib.Path(os.environ.get("XDG_CONFIG_HOME") or home() / ".config") / "Claude"
    )


def _stdio(local: bool) -> dict[str, Any]:
    return {"command": local_command(), "args": []}


# Cursor was renamed Grok Build in November 2026; it still reads ~/.cursor/mcp.json
ALIASES = {"grok-build": "cursor"}

CLIENTS: dict[str, Client] = {
    c.id: c
    for c in (
        Client(
            "claude-code",
            "Claude Code",
            cli="claude",
            add_args=lambda local: (
                ["mcp", "add", "-s", "user", NAME, "--", local_command()]
                if local
                else [
                    "mcp",
                    "add",
                    "--transport",
                    "http",
                    "-s",
                    "user",
                    NAME,
                    HOSTED_URL,
                ]
            ),
            remove_args=["mcp", "remove", "-s", "user", NAME],
        ),
        Client(
            "codex",
            "Codex",
            cli="codex",
            add_args=lambda local: (
                ["mcp", "add", NAME, "--", local_command()]
                if local
                else ["mcp", "add", NAME, "--url", HOSTED_URL]
            ),
            remove_args=["mcp", "remove", NAME],
        ),
        Client(
            "gemini",
            "Gemini CLI",
            cli="gemini",
            add_args=lambda local: (
                ["mcp", "add", "-s", "user", NAME, local_command()]
                if local
                else ["mcp", "add", "-s", "user", "-t", "http", NAME, HOSTED_URL]
            ),
            remove_args=["mcp", "remove", "-s", "user", NAME],
        ),
        Client(
            "cursor",
            "Grok Build (formerly Cursor)",
            config=lambda p: (p or home()) / ".cursor" / "mcp.json",
            entry=lambda local: _stdio(local) if local else {"url": HOSTED_URL},
            project_ok=True,
        ),
        Client(
            "windsurf",
            "Windsurf",
            config=lambda p: home() / ".codeium" / "windsurf" / "mcp_config.json",
            entry=lambda local: _stdio(local) if local else {"serverUrl": HOSTED_URL},
        ),
        Client(
            "vscode",
            "VS Code (Copilot)",
            config=lambda p: (
                (p / ".vscode" / "mcp.json") if p else _vscode_user() / "mcp.json"
            ),
            section="servers",
            entry=lambda local: (
                {"type": "stdio", **_stdio(local)}
                if local
                else {"type": "http", "url": HOSTED_URL}
            ),
            project_ok=True,
        ),
        Client(
            "claude-desktop",
            "Claude Desktop",
            config=lambda p: _claude_desktop() / "claude_desktop_config.json",
            entry=lambda local: _stdio(True),
            hosted_only_note=(
                "Claude Desktop takes remote servers in the app, not its config file: Settings -> "
                f"Connectors -> Add custom connector -> {HOSTED_URL} (no sign-in). Or add the local "
                "server with --local (needs `pip install fabrouter`)."
            ),
        ),
        Client(
            "opencode",
            "opencode",
            config=lambda p: (
                (p / "opencode.json")
                if p
                else pathlib.Path(
                    os.environ.get("XDG_CONFIG_HOME") or home() / ".config"
                )
                / "opencode"
                / "opencode.json"
            ),
            section="mcp",
            entry=lambda local: (
                {"type": "local", "command": [local_command()]}
                if local
                else {"type": "remote", "url": HOSTED_URL}
            ),
            project_ok=True,
        ),
    )
}


def _read(path: pathlib.Path) -> dict[str, Any]:
    if not path.exists() or not path.read_text().strip():
        return {}
    try:
        data = json.loads(path.read_text())
    except json.JSONDecodeError as e:
        raise InstallError(
            f"{path} is not plain JSON ({e.msg}, line {e.lineno}); left unchanged. "
            "Remove comments or trailing commas, or add the server by hand."
        ) from None
    if not isinstance(data, dict):
        raise InstallError(f"{path} does not hold a JSON object; left unchanged.")
    return data


def _write(path: pathlib.Path, data: dict[str, Any]) -> pathlib.Path | None:
    backup = None
    if path.exists():
        backup = path.with_name(f"{path.name}.bak-{time.strftime('%Y%m%d%H%M%S')}")
        shutil.copy2(path, backup)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n")
    return backup


def add(
    client: Client,
    local: bool = False,
    project: pathlib.Path | None = None,
    dry_run: bool = False,
) -> str:
    """Connect FabRouter to one client. Returns what was done, for the user."""
    where = "the local server" if local else HOSTED_URL
    if project is not None and not client.project_ok:
        raise InstallError(f"{client.label} has no per-project config; drop --project.")
    if client.hosted_only_note and not local:
        return client.hosted_only_note
    if client.cli:
        assert client.add_args is not None
        cmd = [client.cli, *client.add_args(local)]
        if dry_run:
            return "would run: " + " ".join(cmd)
        if not shutil.which(client.cli):
            raise InstallError(
                f"`{client.cli}` is not on PATH. Install {client.label}, or run: {' '.join(cmd)}"
            )
        run = subprocess.run(cmd, capture_output=True, text=True)
        out = (run.stderr or run.stdout).strip()
        if run.returncode != 0 and "already exists" in out.lower():
            return f"{client.label} already has a `{NAME}` server. To replace it: fabrouter remove --client {client.id}"
        if run.returncode != 0:
            raise InstallError(f"{' '.join(cmd)} failed: {out}")
        return f"Added {where} to {client.label}."
    assert client.config is not None and client.entry is not None
    path = client.config(project)
    data = _read(path)
    servers = data.setdefault(client.section, {})
    if not isinstance(servers, dict):
        raise InstallError(
            f'"{client.section}" in {path} is not an object; left unchanged.'
        )
    entry = client.entry(local)
    if servers.get(NAME) == entry:
        return f"{client.label} already connects to {where} ({path}). Nothing changed."
    if dry_run:
        return f"would write to {path}:\n" + json.dumps(
            {client.section: {NAME: entry}}, indent=2
        )
    servers[NAME] = entry
    backup = _write(path, data)
    note = f" Backup: {backup}." if backup else ""
    return f"Added {where} to {client.label} ({path}).{note} Restart {client.label} to load it."


def remove(
    client: Client, project: pathlib.Path | None = None, dry_run: bool = False
) -> str:
    if client.cli:
        assert client.remove_args is not None
        cmd = [client.cli, *client.remove_args]
        if dry_run:
            return "would run: " + " ".join(cmd)
        if not shutil.which(client.cli):
            raise InstallError(f"`{client.cli}` is not on PATH.")
        run = subprocess.run(cmd, capture_output=True, text=True)
        if run.returncode != 0:
            raise InstallError(
                f"{' '.join(cmd)} failed: {(run.stderr or run.stdout).strip()}"
            )
        return f"Removed FabRouter from {client.label}."
    assert client.config is not None
    path = client.config(project)
    data = _read(path)
    servers = data.get(client.section)
    if not isinstance(servers, dict) or NAME not in servers:
        return f"{client.label} has no `{NAME}` server ({path}). Nothing changed."
    if dry_run:
        return f"would remove `{NAME}` from {path}"
    del servers[NAME]
    backup = _write(path, data)
    return f"Removed FabRouter from {client.label} ({path}). Backup: {backup}."


def listing() -> str:
    rows = [
        f"  {c.id:<15} {c.label:<28} {'found' if c.detected() else '-'}"
        for c in CLIENTS.values()
    ]
    return "Clients (found = installed on this machine):\n" + "\n".join(rows)


def _pick(action: str) -> Client:
    found = [c for c in CLIENTS.values() if c.detected()]
    if not sys.stdin.isatty() or not found:
        raise InstallError(
            f"Name a client: fabrouter {action} --client <id>\n" + listing()
        )
    for i, c in enumerate(found, 1):
        print(f"  {i}. {c.label}")
    choice = input(
        f"Which client should FabRouter be {'added to' if action == 'add' else 'removed from'}? "
    )
    try:
        return found[int(choice) - 1]
    except (ValueError, IndexError):
        raise InstallError("No client chosen.") from None


def main(argv: list[str]) -> int:
    """`argv` starts with "add" or "remove"."""
    ap = argparse.ArgumentParser(
        prog=f"fabrouter {argv[0]}",
        description=f"{'Connect' if argv[0] == 'add' else 'Disconnect'} FabRouter "
        "and an AI agent.",
    )
    ap.add_argument(
        "--client",
        choices=sorted(CLIENTS),
        type=lambda c: ALIASES.get(c, c),
        help="the agent to configure (see --list); grok-build is the same as cursor",
    )
    ap.add_argument(
        "--list", action="store_true", help="list clients and which are installed"
    )
    ap.add_argument(
        "--project",
        type=pathlib.Path,
        help="write the project's config in this folder instead of the user's (cursor, vscode, opencode)",
    )
    ap.add_argument(
        "--dry-run", action="store_true", help="show what would change, change nothing"
    )
    if argv[0] == "add":
        ap.add_argument(
            "--local",
            action="store_true",
            help="use the local server (runs your CAD code) instead of the hosted one",
        )
    a = ap.parse_args(argv[1:])
    if a.list:
        print(listing())
        return 0
    try:
        client = CLIENTS[a.client] if a.client else _pick(argv[0])
        project = a.project.resolve() if a.project else None
        if argv[0] == "add":
            print(add(client, local=a.local, project=project, dry_run=a.dry_run))
        else:
            print(remove(client, project=project, dry_run=a.dry_run))
    except InstallError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0

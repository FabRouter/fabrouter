"""`fabrouter add` / `remove`: config files are merged, backed up and never clobbered; CLI clients get the right command."""

from __future__ import annotations

import json
import pathlib
import subprocess
import sys

import pytest

from fabrouter import cli, install
from fabrouter.install import CLIENTS, HOSTED_URL, InstallError


@pytest.fixture
def fake_home(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> pathlib.Path:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("APPDATA", str(tmp_path / "AppData"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / ".config"))
    monkeypatch.setattr(install, "local_command", lambda: "/opt/bin/fabrouter")
    return tmp_path


JSON_CLIENTS = [c for c in CLIENTS.values() if c.config and not c.hosted_only_note]


@pytest.mark.parametrize("client", JSON_CLIENTS, ids=lambda c: c.id)
def test_add_hosted_writes_the_url(
    fake_home: pathlib.Path, client: install.Client
) -> None:
    msg = install.add(client)
    path = client.config(None)
    entry = json.loads(path.read_text())[client.section]["fabrouter"]
    assert HOSTED_URL in json.dumps(entry)
    assert str(path) in msg


@pytest.mark.parametrize("client", JSON_CLIENTS, ids=lambda c: c.id)
def test_add_keeps_other_servers_and_backs_up(
    fake_home: pathlib.Path, client: install.Client
) -> None:
    path = client.config(None)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "theme": "dark",
                client.section: {"other": {"url": "https://x.example/mcp"}},
            }
        )
    )
    install.add(client)
    data = json.loads(path.read_text())
    assert data["theme"] == "dark"
    assert data[client.section]["other"] == {"url": "https://x.example/mcp"}
    assert "fabrouter" in data[client.section]
    assert list(path.parent.glob(path.name + ".bak-*"))


@pytest.mark.parametrize("client", JSON_CLIENTS, ids=lambda c: c.id)
def test_add_twice_changes_nothing(
    fake_home: pathlib.Path, client: install.Client
) -> None:
    install.add(client)
    before = client.config(None).read_text()
    assert "Nothing changed" in install.add(client)
    assert client.config(None).read_text() == before


@pytest.mark.parametrize("client", JSON_CLIENTS, ids=lambda c: c.id)
def test_unparseable_config_is_left_alone(
    fake_home: pathlib.Path, client: install.Client
) -> None:
    path = client.config(None)
    path.parent.mkdir(parents=True, exist_ok=True)
    text = '{\n  // my servers\n  "mcpServers": {},\n}\n'
    path.write_text(text)
    with pytest.raises(InstallError, match="not plain JSON"):
        install.add(client)
    assert path.read_text() == text


def test_local_uses_the_absolute_command(fake_home: pathlib.Path) -> None:
    install.add(CLIENTS["cursor"], local=True)
    entry = json.loads((fake_home / ".cursor" / "mcp.json").read_text())["mcpServers"][
        "fabrouter"
    ]
    assert entry == {"command": "/opt/bin/fabrouter", "args": []}


def test_client_specific_shapes(fake_home: pathlib.Path) -> None:
    for cid in ("windsurf", "vscode", "opencode"):
        install.add(CLIENTS[cid])
    ws = json.loads((fake_home / ".codeium/windsurf/mcp_config.json").read_text())
    assert ws["mcpServers"]["fabrouter"] == {"serverUrl": HOSTED_URL}
    vs = json.loads(CLIENTS["vscode"].config(None).read_text())
    assert vs["servers"]["fabrouter"] == {"type": "http", "url": HOSTED_URL}
    oc = json.loads((fake_home / ".config/opencode/opencode.json").read_text())
    assert oc["mcp"]["fabrouter"] == {"type": "remote", "url": HOSTED_URL}


def test_project_config(fake_home: pathlib.Path, tmp_path: pathlib.Path) -> None:
    proj = tmp_path / "proj"
    install.add(CLIENTS["vscode"], project=proj)
    assert (
        json.loads((proj / ".vscode" / "mcp.json").read_text())["servers"]["fabrouter"][
            "url"
        ]
        == HOSTED_URL
    )
    with pytest.raises(InstallError, match="no per-project config"):
        install.add(CLIENTS["windsurf"], project=proj)


def test_claude_desktop_hosted_points_to_connectors_local_writes_stdio(
    fake_home: pathlib.Path,
) -> None:
    c = CLIENTS["claude-desktop"]
    assert "Add custom connector" in install.add(c)
    assert not c.config(None).exists()
    install.add(c, local=True)
    entry = json.loads(c.config(None).read_text())["mcpServers"]["fabrouter"]
    assert entry["command"] == "/opt/bin/fabrouter"


def test_dry_run_writes_nothing(fake_home: pathlib.Path) -> None:
    msg = install.add(CLIENTS["cursor"], dry_run=True)
    assert "would write" in msg and HOSTED_URL in msg
    assert not (fake_home / ".cursor" / "mcp.json").exists()


def test_remove(fake_home: pathlib.Path) -> None:
    c = CLIENTS["cursor"]
    path = c.config(None)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"mcpServers": {"other": {"url": "u"}}}))
    install.add(c)
    install.remove(c)
    assert json.loads(path.read_text())["mcpServers"] == {"other": {"url": "u"}}
    assert "Nothing changed" in install.remove(c)


@pytest.mark.parametrize(
    ("cid", "local", "expected"),
    [
        (
            "claude-code",
            False,
            [
                "claude",
                "mcp",
                "add",
                "--transport",
                "http",
                "-s",
                "user",
                "fabrouter",
                HOSTED_URL,
            ],
        ),
        (
            "claude-code",
            True,
            [
                "claude",
                "mcp",
                "add",
                "-s",
                "user",
                "fabrouter",
                "--",
                "/opt/bin/fabrouter",
            ],
        ),
        ("codex", False, ["codex", "mcp", "add", "fabrouter", "--url", HOSTED_URL]),
        (
            "gemini",
            False,
            [
                "gemini",
                "mcp",
                "add",
                "-s",
                "user",
                "-t",
                "http",
                "fabrouter",
                HOSTED_URL,
            ],
        ),
    ],
)
def test_cli_clients_run_their_own_cli(
    fake_home: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    cid: str,
    local: bool,
    expected: list[str],
) -> None:
    calls: list[list[str]] = []

    def fake_run(cmd: list[str], **kw: object) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(install.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(install.subprocess, "run", fake_run)
    assert "Added" in install.add(CLIENTS[cid], local=local)
    assert calls == [expected]


def test_cli_client_already_there_is_not_an_error(
    fake_home: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(install.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(
        install.subprocess,
        "run",
        lambda cmd, **kw: subprocess.CompletedProcess(
            cmd, 1, "", "MCP server fabrouter already exists in user config"
        ),
    )
    assert "already has" in install.add(CLIENTS["claude-code"])


def test_missing_cli_says_what_to_run(
    fake_home: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(install.shutil, "which", lambda name: None)
    with pytest.raises(InstallError, match="codex mcp add fabrouter"):
        install.add(CLIENTS["codex"])


def test_cli_dispatch_list(
    fake_home: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as e:
        cli.main(["add", "--list"])
    assert e.value.code == 0
    out = capsys.readouterr().out
    assert all(cid in out for cid in CLIENTS)


def test_cli_add_and_remove_need_no_cadquery(fake_home: pathlib.Path) -> None:
    code = (
        "import sys; from fabrouter import cli\n"
        "try:\n    cli.main(['add', '--client', 'cursor', '--dry-run'])\n"
        "except SystemExit: pass\n"
        "assert 'cadquery' not in sys.modules and 'fabrouter.server' not in sys.modules"
    )
    run = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert run.returncode == 0, run.stderr
    assert "would write" in run.stdout


@pytest.mark.parametrize("name", ["cursor", "grok-build"])
def test_grok_build_is_cursor_renamed(name, fake_home, capsys):
    assert install.main(["add", "--client", name]) == 0
    assert "Grok Build (formerly Cursor)" in capsys.readouterr().out
    assert "fabrouter" in json.loads((fake_home / ".cursor" / "mcp.json").read_text())["mcpServers"]

import pathlib

from fabrouter import checker, server

ROOT = pathlib.Path(__file__).parent.parent


def test_llms_txt_lists_every_template_default_and_process():
    text = (ROOT / "llms.txt").read_text()
    for name, mod in server.TEMPLATES.items():
        line = next((ln for ln in text.splitlines() if ln.startswith(f"- `{name}`")), None)
        assert line, f"{name} missing from llms.txt"
        for param in mod.DEFAULTS:
            assert f" {param} " in line, f"{name}.{param} missing from llms.txt"
    for process in checker.PROCESS_RULES:
        assert f"`{process}`" in text


def test_readme_lists_every_template():
    text = (ROOT / "README.md").read_text()
    for name in server.TEMPLATES:
        assert f"`{name}`" in text


def test_server_json_matches_package():
    import json

    from fabrouter import __version__

    d = json.loads((ROOT / "server.json").read_text())
    assert d["version"] == __version__ == d["packages"][0]["version"]
    assert f"mcp-name: {d['name']}" in (ROOT / "README.md").read_text()


def test_every_tool_is_documented():
    import asyncio

    tools = {t.name for t in asyncio.run(server.server.list_tools())}
    llms, readme = (ROOT / "llms.txt").read_text(), (ROOT / "README.md").read_text()
    for name in tools:
        assert f"`{name}(" in llms, f"{name} missing from llms.txt"
        assert f"| `{name}` |" in readme, f"{name} missing from README"


def test_plugin_manifests_match_package_and_skills_exist():
    import json
    import re

    from fabrouter import __version__

    market = json.loads((ROOT / ".claude-plugin/marketplace.json").read_text())
    assert market["version"] == __version__
    plugin_dir = ROOT / market["plugins"][0]["source"]
    for manifest in (".claude-plugin/plugin.json", ".codex-plugin/plugin.json", ".cursor-plugin/plugin.json"):
        assert json.loads((plugin_dir / manifest).read_text())["version"] == __version__
    assert json.loads((ROOT / "gemini-extension.json").read_text())["version"] == __version__
    cursor = json.loads((ROOT / ".cursor-plugin/marketplace.json").read_text())
    assert cursor["metadata"]["version"] == __version__
    assert (ROOT / cursor["plugins"][0]["source"] / ".cursor-plugin/plugin.json").is_file()
    for skill in market["plugins"][0]["skills"]:
        text = (plugin_dir / skill / "SKILL.md").read_text()
        front = text.split("---")[1]
        assert re.search(rf"^name: {pathlib.Path(skill).name}$", front, re.M), skill
        assert "description:" in front, skill
        assert f'version: "{__version__}"' in front, skill
    hosted = json.loads((plugin_dir / ".mcp.json").read_text())["mcpServers"]["fabrouter"]["url"]
    assert json.loads((ROOT / "gemini-extension.json").read_text())["mcpServers"]["fabrouter"]["httpUrl"] == hosted
    gem_ctx = json.loads((ROOT / "gemini-extension.json").read_text())["contextFileName"]
    assert (ROOT / gem_ctx).exists()


def test_dfm_skill_quotes_the_checker_limits():
    from fabrouter import dfm

    text = (ROOT / "plugins/fabrouter/skills/fabrouter-dfm/SKILL.md").read_text()
    for process, rules in checker.PROCESS_RULES.items():
        row = next(ln for ln in text.splitlines() if ln.startswith(f"| `{process}`"))
        assert " x ".join(str(v) for v in rules["envelope"]) in row, process
        assert str(rules["min_tol"]) in row, process
        if rules["min_hole"] is not None:
            assert str(rules["min_hole"]) in row, process
    for lim in dfm.WALL_LIMITS.values():
        assert f"| {lim['warn']} | {lim['error']} |" in text
    assert f"{dfm.MAX_SHEET:g} mm" in text and f"{dfm.MIN_MILL_RADIUS:g} mm" in text

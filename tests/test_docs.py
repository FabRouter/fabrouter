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

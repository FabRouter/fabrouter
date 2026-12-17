"""Every part in the web app's 'Make one here' gallery builds, at its defaults, at the ends of every size range and
with every choice. The combinations come from the page's own MAKE table and derive() code (run with node), so
the test cannot drift from what visitors can actually pick."""

from __future__ import annotations

import json
import pathlib
import shutil
import subprocess

import pytest

from fabrouter import server

HTML = pathlib.Path(server.__file__).with_name("web") / "app.html"
NODE = shutil.which("node")

SCRIPT = r"""
const N = (label, def, min, max) => ({def, min, max});
const S = (label, def, choices) => ({def, choices: choices.map((c) => c[0])});
%s
const out = [];
for (const [key, m] of Object.entries(MAKE)) {
  const fields = Object.entries(m.fields);
  const base = Object.fromEntries(fields.map(([k, f]) => [k, f.def]));
  const sets = [base];
  for (const [k, f] of fields) {
    for (const v of (f.choices || [f.min, f.max])) sets.push({...base, [k]: v});
  }
  sets.push(Object.fromEntries(fields.map(([k, f]) => [k, f.choices ? f.choices[0] : f.min])));
  sets.push(Object.fromEntries(fields.map(([k, f]) => [k, f.choices ? f.choices[f.choices.length - 1] : f.max])));
  for (const v of sets) out.push({key, template: m.template, fields: Object.keys(m.fields),
                                  parameters: {...m.fixed, ...(m.derive ? m.derive(v) : v)}});
}
console.log(JSON.stringify(out));
"""


def _combos() -> list[dict]:
    html = HTML.read_text(encoding="utf-8")
    block = html[html.index("  const MAKE = {"):html.index("  let cfgKey")]
    r = subprocess.run([NODE, "-e", SCRIPT % block], capture_output=True, text=True, timeout=30, check=True)
    return json.loads(r.stdout)


@pytest.mark.skipif(not NODE, reason="node is needed to run the page's own configurator code")
def test_every_configuration_builds(tmp_path, monkeypatch):
    monkeypatch.setenv("FABROUTER_DEMAND_LOG", str(tmp_path / "d.jsonl"))
    combos = _combos()
    assert len({c["key"] for c in combos}) >= 8
    templates = {t["name"]: t["parameters"] for t in server.list_templates()}
    failures = []
    seen = set()
    for c in combos:
        assert set(c["parameters"]) <= set(templates[c["template"]]), (c["key"], set(c["parameters"]) - set(templates[c["template"]]))
        sig = (c["template"], json.dumps(c["parameters"], sort_keys=True))
        if sig in seen:
            continue
        seen.add(sig)
        r = server.plan_project([{"name": c["key"], "template": c["template"], "parameters": c["parameters"],
                                  "quantity": 1}], country="IN")
        if r["parts"][0].get("status") == "error":
            msg = next((b["message"] for b in r.get("blocking", []) if b["code"] == "BUILD_FAILED"), "?")
            failures.append(f"{c['key']} {c['parameters']}: {msg[:160]}")
    assert not failures, "\n".join(failures)


def test_the_configurator_never_reads_fields_as_form_properties() -> None:
    # A field named "length" (the spacer) is shadowed by form.elements.length, so fields are looked up with
    # namedItem(); this broke the spacer in 0.3.18.
    html = HTML.read_text(encoding="utf-8")
    assert ".elements[" not in html

"""The project directory (scripts/directory): which parts it picks and what its pages say; and the STEP files with
an empty group in them that it turned up."""

import hashlib
import importlib.util
import json
import pathlib
import shutil
import subprocess
import sys

import cadquery as cq
import pytest

from fabrouter import checker, server

HERE = pathlib.Path(__file__).parent.parent / "scripts" / "directory"


def _script(name):
    spec = importlib.util.spec_from_file_location(name, HERE / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_an_empty_group_beside_the_part_is_dropped():
    empty, box = cq.Compound.makeCompound([]), cq.Workplane().box(20, 20, 5).val()
    with pytest.raises(StopIteration):  # what cadquery does with it
        cq.Compound.makeCompound([empty, box]).Volume()
    shape = server._without_empty_groups(cq.Compound.makeCompound([empty, cq.Compound.makeCompound([empty, box])]))
    assert shape.Volume() == pytest.approx(2000)
    assert checker.check(shape, "fdm")["ok"]
    assert server._without_empty_groups(empty) is None
    two = cq.Compound.makeCompound([box, box.translate(cq.Vector(40, 0, 0))])
    assert server._without_empty_groups(two) is two  # nothing to drop: the same object, not a copy


def test_choose_takes_each_design_once_from_the_right_folder():
    def blob(path, size=1000):
        return {"path": path, "size": size, "type": "blob", "sha": path}

    files = [blob("cad/Arm.step"), blob("stl/arm.stl"), blob("stl/foot.STL"), blob("sim/link.stl"), blob("cad/robot assembly.step"),
             blob("cad/M3x8 socket head cap screw.step"), blob("cad/huge.step", 9_000_000), blob("old/arm2.step"), blob("README.md")]
    m = _script("measure")
    picked, total = m.choose(files)
    assert [f["path"] for f in picked] == ["cad/Arm.step", "stl/foot.STL"]
    assert total == 7
    assert [f["path"] for f in m.choose(files, r"^stl/")[0]] == ["stl/arm.stl", "stl/foot.STL"]


def test_each_country_gets_its_own_cheapest_process():
    shape = cq.Workplane().cylinder(4, 18).faces(">Z").workplane().hole(20).val()
    ranked, prices = _script("measure").best_ways(shape)
    for c, p in prices.items():
        alone = server._rank_processes(shape, None, None, None, 1, c)
        assert p["process"] == alone["recommended"], c
        assert p["1"] == [round(x, 2) for x in alone["table"][p["process"]]["estimate"]["unit_price"]], c
    assert set(prices) == set(_script("measure").COUNTRIES) and ranked["recommended"]
    assert len({p["process"] for p in prices.values()}) > 1  # the reason this is done per country


def _row(path, **over):
    price = {"US": {"process": "sls_mjf", "currency": "USD", "1": [15, 22.5], "10": [2.5, 7.66]}}
    return {"path": path, "sha": hashlib.sha1(path.encode()).hexdigest(), "ok": True, "ready": True, "process": "sls_mjf", "size": [20, 10, 5.5],
            "prices": price, "ways": ["sls_mjf", "fdm"], "issues": [], "mesh": False} | over


def test_pages(tmp_path):
    out, site = tmp_path / "out", tmp_path / "site"
    out.mkdir()
    bad = [{"code": "THIN_WALL", "severity": "error", "message": "Wall 0.2 mm < 1 mm.", "fix": "Thicken it."}]
    rows = [_row("cad/[a]_left_arm_x2.step"), _row("cad/<b>.stl", ready=False, prices={}, issues=bad, ways=[])]
    plan = [{"repo": "Owner/Bot", "title": "Bot", "about": "A robot.", "licence": "MIT", "sha": "1", "total": 9, "checked": "2026-12-28",
             "files": [{"path": r["path"], "sha": r["sha"], "size": 1} for r in rows]},
            {"repo": "other/mill", "title": "Mill", "about": "A mill.", "licence": None, "sha": "1", "total": 1, "checked": "2026-12-28",
             "files": [{"path": rows[0]["path"], "sha": rows[0]["sha"], "size": 1}]}]
    (out / "plan.json").write_text(json.dumps(plan))
    for r in rows:
        (out / f"{r['sha']}.json").write_text(json.dumps(r))
        (out / f"{r['sha']}.webp").write_bytes(b"x")
    subprocess.run([sys.executable, HERE / "pages.py", out, site], check=True, capture_output=True)
    bot = (site / "projects/owner/bot/index.html").read_text()
    assert "<h3>Left arm x2</h3>" in bot and "$15–$22 for one" in bot and "$2.5–$7.66 each for 10" in bot
    assert "<b>.stl" not in bot and "Wall 0.2 mm &lt; 1 mm. Thicken it." in bot
    assert "#github/Owner/Bot/blob/HEAD/cad/%5Ba%5D_left_arm_x2.step" in bot
    assert "1 of 2" in bot and "Licence: <b>MIT</b>" in bot
    mill = (site / "projects/other/mill/index.html").read_text()  # no licence stated: no pictures of its parts
    assert "<img" not in mill and not list((site / "projects/other/mill").glob("*.webp"))
    assert 'content="noindex"' in (site / "projects/any/project/index.html").read_text()
    sitemap = (site / "sitemap.xml").read_text()
    assert "/projects/owner/bot/</loc>" in sitemap and "any/project" not in sitemap


def test_warnings_are_said_plainly():
    """The real checker's wording, so a change there that pages.py no longer recognises fails here."""
    plain = _script("pages").plain
    thin = cq.Workplane().box(40, 40, 0.9).val()
    note = next(f"{i['message']} {i['fix']}" for i in checker.check(thin, "fdm")["issues"] if i["code"] == "THIN_WALL")
    assert plain(note).startswith("the thinnest wall is 0.9") and "usual 1.2 mm" in plain(note)
    edge = cq.Workplane().box(40, 40, 5).faces(">Z").workplane().center(16.1, 0).hole(6).val()
    note = next(f"{i['message']} {i['fix']}" for i in checker.check(edge, "fdm")["issues"] if i["code"] == "HOLE_NEAR_EDGE")
    assert plain(note).startswith("there is only 0.9") and "usual 1.2 mm" in plain(note)
    assert plain("Something else.") == "Something else."


def test_every_listed_project_is_complete():
    rows = json.loads((HERE / "projects.json").read_text())
    assert len({r["repo"].lower() for r in rows}) == len(rows)
    for r in rows:
        assert r["title"] and r["about"].endswith(".") and "licence" in r
        # licences that forbid commercial use or changes would not allow our pictures
        assert r["licence"] is None or not any(x in r["licence"] for x in ("-NC", "-ND")), r["repo"]


def test_robots_txt_names_the_sitemap():
    assert "Sitemap: https://fabrouter.vbottechnologies.com/sitemap.xml" in server._CRAWLER_FILES["/robots.txt"][1]


@pytest.mark.skipif(not shutil.which("node"), reason="needs node")
def test_the_general_page_reads_plan_project_results(tmp_path):
    """A part that fails its check must not be called ready: the script reads the real tool's answer."""
    ok = server.plan_project([{"name": "plate", "template": "motor_plate"}], "US", out_dir=str(tmp_path / "a"))["parts"][0]
    step = cq.Workplane().box(20, 20, 0.05).val()
    path = tmp_path / "foil.step"
    cq.exporters.export(cq.Workplane(step), str(path))
    bad = server.plan_project([{"name": "foil", "step_path": str(path), "process": "fdm"}], "US", out_dir=str(tmp_path / "b"))["parts"][0]
    assert bad["status"] != "error" and not bad["check"]["ok"]
    js = (HERE / "site" / "projects.js").read_text()
    helpers = js[js.index("  const esc ="):js.index("  const live =")]
    code = helpers + js[js.index("  function found("):js.index("  // end of found")]
    run = subprocess.run(["node", "-e", code + f"console.log(JSON.stringify([{json.dumps(ok, default=str)}, {json.dumps(bad, default=str)}].map(found)))"],
                         capture_output=True, text=True, check=True)
    good, failed = json.loads(run.stdout)
    assert "Ready to make" in good and "for one" in good
    assert "Needs a change first" in failed and "Ready to make" not in failed and "for one" not in failed

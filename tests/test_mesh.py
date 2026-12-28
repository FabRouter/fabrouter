"""STL and 3MF meshes: read as solids, checked for 3D printing, refused where exact geometry is needed."""

import base64
import struct
import zipfile

import cadquery as cq
import pytest

from fabrouter import checker, mesh, server
from fabrouter.parts import enclosure

BOX = cq.Workplane().box(40, 30, 20)


def _stl(tmp_path, shape, name="part.stl", **kw):
    p = tmp_path / name
    cq.exporters.export(shape, str(p), **kw)
    return p


def _ascii_stl(tmp_path, binary_path):
    tris = mesh._read_stl(str(binary_path))
    lines = ["solid part"]
    for t in tris:
        lines += [
            "facet normal 0 0 0",
            "outer loop",
            *[f"vertex {x} {y} {z}" for x, y, z in t],
            "endloop",
            "endfacet",
        ]
    p = tmp_path / "ascii.stl"
    p.write_text("\n".join(lines + ["endsolid part"]))
    return p


def _3mf(tmp_path, tris, unit="millimeter", transform=None):
    pts, idx = {}, []
    for t in tris:
        idx.append([pts.setdefault(tuple(v), len(pts)) for v in t])
    verts = "".join(f'<vertex x="{x}" y="{y}" z="{z}"/>' for x, y, z in pts)
    faces = "".join(f'<triangle v1="{a}" v2="{b}" v3="{c}"/>' for a, b, c in idx)
    tf = f' transform="{transform}"' if transform else ""
    model = (
        f'<?xml version="1.0"?><model unit="{unit}" '
        'xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02"><resources>'
        f'<object id="1" type="model"><mesh><vertices>{verts}</vertices><triangles>{faces}</triangles></mesh>'
        f'</object></resources><build><item objectid="1"{tf}/></build></model>'
    )
    p = tmp_path / "part.3mf"
    with zipfile.ZipFile(p, "w") as z:
        z.writestr("3D/3dmodel.model", model)
    return p


def test_sniff(tmp_path):
    stl = _stl(tmp_path, BOX)
    step = tmp_path / "p.step"
    cq.exporters.export(BOX, str(step))
    assert mesh.sniff(str(stl)) == "stl" and mesh.sniff(str(step)) == "step"
    assert mesh.sniff(str(_ascii_stl(tmp_path, stl))) == "stl"
    assert mesh.sniff(str(_3mf(tmp_path, mesh._read_stl(str(stl))))) == "3mf"


@pytest.mark.parametrize("kind", ["binary", "ascii", "3mf"])
def test_mesh_volume_matches(tmp_path, kind):
    stl = _stl(tmp_path, BOX)
    path = {
        "binary": stl,
        "ascii": _ascii_stl(tmp_path, stl),
        "3mf": _3mf(tmp_path, mesh._read_stl(str(stl))),
    }[kind]
    solid, err = mesh.load(str(path))
    assert err is None and abs(solid.Volume() - 40 * 30 * 20) < 1


def test_3mf_units_and_transform(tmp_path):
    tris = mesh._read_stl(str(_stl(tmp_path, BOX)))
    p = _3mf(
        tmp_path, tris / 10, unit="centimeter", transform="1 0 0 0 1 0 0 0 1 10 0 0"
    )
    solid, _ = mesh.load(str(p))
    bb = solid.BoundingBox()
    assert (
        abs(solid.Volume() - 24000) < 1 and abs(bb.xmin - 80) < 1e-3
    )  # moved 10 cm, read in mm


def test_enclosure_mesh_checks_like_step(tmp_path):
    part = enclosure.make().val()
    shape, err = mesh.load(
        str(_stl(tmp_path, part, tolerance=0.05, angularTolerance=0.1))
    )
    assert err is None
    m = checker.check(shape, "fdm", expects_hollow=True)
    s = checker.check(part, "fdm", expects_hollow=True)
    assert m["ok"] and m["facts"]["mesh"] == {
        "format": "stl",
        "triangles": m["facts"]["mesh"]["triangles"],
        "open_edges": 0,
    }
    assert abs(m["facts"]["min_wall_mm"] - s["facts"]["min_wall_mm"]) < 0.1
    assert (
        abs(m["facts"]["volume_mm3"] - s["facts"]["volume_mm3"])
        < 0.01 * s["facts"]["volume_mm3"]
    )


def test_thin_wall_found_on_mesh(tmp_path):
    thin = cq.Workplane().box(40, 40, 20).faces(">Z").shell(-0.5)
    shape, _ = mesh.load(str(_stl(tmp_path, thin)))
    r = checker.check(shape, "fdm")
    assert any(
        i["code"] == "THIN_WALL" and i["severity"] == "error" for i in r["issues"]
    )


def test_inner_void_kept(tmp_path):
    hollow = cq.Workplane().box(30, 30, 30).cut(cq.Workplane().box(10, 10, 10))
    shape, _ = mesh.load(str(_stl(tmp_path, hollow)))
    assert abs(shape.Volume() - (27000 - 1000)) < 1
    r = checker.check(shape, "sls_mjf")
    assert any(i["code"] == "INTERNAL_VOID" for i in r["issues"])


def test_two_bodies_are_two_solids(tmp_path):
    two = (
        cq.Workplane()
        .box(10, 10, 10)
        .union(cq.Workplane().box(10, 10, 10).translate((30, 0, 0)))
    )
    shape, _ = mesh.load(str(_stl(tmp_path, two)))
    r = checker.check(shape, "fdm")
    assert any(i["code"] == "SOLID_COUNT" for i in r["issues"])


def test_open_mesh_flagged(tmp_path):
    tris = mesh._read_stl(str(_stl(tmp_path, BOX)))[
        :-1
    ]  # drop a triangle: a hole in the surface
    p = tmp_path / "open.stl"
    mesh._write_stl(tris, str(p))
    shape, err = mesh.load(str(p))
    if shape is None:  # nothing closed left to build: also an acceptable refusal
        assert "closed" in err["error"]
        return
    r = checker.check(shape, "fdm")
    assert not r["ok"] and any(i["code"] == "MESH_NOT_CLOSED" for i in r["issues"])


def test_machining_needs_step(tmp_path):
    r = server.check_part("cnc_milling", step_path=str(_stl(tmp_path, BOX)))
    assert not r["ok"] and r["issues"][0]["code"] == "MESH_NEEDS_STEP"


def test_tools_take_meshes(tmp_path):
    stl = _stl(tmp_path, BOX)
    assert server.check_part("fdm", step_path=str(stl))["ok"]
    b64 = base64.b64encode(stl.read_bytes()).decode()
    assert (
        server.check_part("sls_mjf", step_base64=b64)["facts"]["mesh"]["format"]
        == "stl"
    )
    est = server.estimate_cost(step_path=str(stl), process="fdm")
    assert "error" not in est, est
    cmp = server.compare_processes(step_path=str(stl))
    assert "error" not in cmp, cmp


def test_step_only_tools_refuse_meshes(tmp_path):
    r = server.make_drawing(step_path=str(_stl(tmp_path, BOX)))
    assert "STEP" in r["error"] and "check_part" in r["fix"]


def test_too_many_triangles(tmp_path, monkeypatch):
    monkeypatch.setattr(mesh, "MAX_TRIANGLES", 5)
    shape, err = mesh.load(str(_stl(tmp_path, BOX)))
    assert shape is None and "limit" in err["error"]


def test_garbage_is_not_a_mesh(tmp_path):
    p = tmp_path / "x.stl"
    p.write_bytes(bytes(84) + struct.pack("<I", 1))
    assert mesh.sniff(str(p)) == "unknown"


@pytest.mark.parametrize("kind", ["stl", "3mf"])
def test_a_plan_takes_a_mesh_and_gives_back_no_step_or_drawing(tmp_path, kind):
    path = _stl(tmp_path, BOX)
    if kind == "3mf":
        path = _3mf(tmp_path, mesh._read_stl(str(path)))
    data = base64.b64encode(path.read_bytes()).decode()
    r = server.plan_project([{"name": "box", "quantity": 5, "step_base64": data}], "US", out_dir=str(tmp_path / "o"))
    part = r["parts"][0]
    assert part["status"] == "ok" and part["process"] in ("fdm", "sls_mjf") and part["estimate"]["total"]
    assert sorted(part["files"]) == ["preview_png", "stl"]
    assert part["process_ranking"]["cnc_milling"]["errors"] == ["MESH_NEEDS_STEP"]
    again = server.plan_project(project_file=r["project_file"], out_dir=str(tmp_path / "again"))
    assert again["parts"][0]["estimate"]["total"] == part["estimate"]["total"]


def test_a_hosted_project_file_keeps_the_mesh_itself(tmp_path):
    shape, _ = mesh.load(str(_stl(tmp_path, BOX)))
    server.HOSTED["on"] = True
    try:
        part = server._project_part("box", {"quantity": 1, "step_url": "x"}, shape, tmp_path)
    finally:
        server.HOSTED["on"] = False
    kept, err = server._load_step(None, part["step_base64"], allow_mesh=True)
    assert err is None and kept.Volume() == pytest.approx(BOX.val().Volume(), rel=1e-4)


def test_a_mesh_cannot_take_cad_features(tmp_path):
    hole = [{"type": "hole", "dia": 5, "at": [0, 0]}]
    r = server.plan_project([{"name": "box", "step_path": str(_stl(tmp_path, BOX)), "features": hole}], "US",
                            out_dir=str(tmp_path / "o"))
    assert "export the part as STEP" in r["parts"][0]["error"]


def test_a_mesh_picture_outlines_edges_not_triangles(tmp_path):
    from fabrouter import preview

    ball = cq.Workplane().sphere(20)
    shape, _ = mesh.load(str(_stl(tmp_path, ball, tolerance=0.05, angularTolerance=0.1)))
    dark = (preview.render(shape) == preview.EDGE).all(axis=2).sum()
    assert 0 < dark < 3000  # the outline of the ball only; drawing every triangle's edges gives far more
    box, _ = mesh.load(str(_stl(tmp_path, BOX)))
    exact = (preview.render(BOX.val()) == preview.EDGE).all(axis=2).sum()
    assert (preview.render(box) == preview.EDGE).all(axis=2).sum() == pytest.approx(exact, rel=0.05)

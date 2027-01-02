"""STL to STEP: exact on CAD meshes, a second converter for free-form ones, and nothing handed over that does not
match the mesh."""

import base64
import subprocess
import sys

import cadquery as cq
import numpy as np
import pytest

from fabrouter import cli, mesh, server, stl_step
from fabrouter.stl_step import fit, ruled, solid, surfaces


def plate():
    return (cq.Workplane().box(60, 40, 8).edges("|Z").fillet(6).faces(">Z").workplane()
            .rect(40, 20, forConstruction=True).vertices().hole(4.5).faces(">Z").workplane().hole(16, 4))


def wavy():
    """A block with one free-form side: no plane, cylinder or cone fits it."""
    top = [(0, 10), (8, 13), (16, 9), (24, 14), (30, 10)]
    return cq.Workplane("XZ").lineTo(0, 10).spline(top[1:], includeCurrent=True).lineTo(30, 0).close().extrude(12)


def stl(tmp_path, shape, name="part.stl", tol=0.02, scale=1.0):
    p = tmp_path / name
    v = shape.val() if hasattr(shape, "val") else shape
    if scale != 1.0:
        v = v.scale(scale)
    cq.exporters.export(cq.Workplane(obj=v), str(p), tolerance=tol * scale, angularTolerance=0.2)
    return p


def test_a_cad_mesh_comes_back_exactly(tmp_path):
    part = plate()
    r = server.stl_to_step(stl_path=str(stl(tmp_path, part)), name="plate", out_dir=str(tmp_path / "o"))
    assert "error" not in r, r
    back = cq.importers.importStep(r["files"]["step"]).val()
    assert back.isValid() and len(back.Solids()) == 1
    assert back.Volume() == pytest.approx(part.val().Volume(), rel=1e-5)
    assert len(back.Faces()) == len(part.val().Faces())
    holes = sorted(round(f._geomAdaptor().Cylinder().Radius(), 3) for f in back.Faces() if f.geomType() == "CYLINDER")
    assert holes == [2.25] * 4 + [6.0] * 4 + [8.0]
    assert r["converter"] == "exact" and r["fit"]["corners_mm"] < 0.01
    assert "triangles became" in r["summary"] and "compare_processes" in r["next_step"]


def test_the_result_gets_the_same_answers_as_the_original(tmp_path):
    original = tmp_path / "original.step"
    cq.exporters.export(plate(), str(original))
    p = stl(tmp_path, plate())
    refused = server.make_drawing(step_path=str(p), out_dir=str(tmp_path / "d"))
    assert "stl_to_step" in refused["fix"]
    step = server.stl_to_step(stl_path=str(p), out_dir=str(tmp_path / "o"))["files"]["step"]
    a, b = (server.compare_processes(step_path=str(x), material_class="metal") for x in (original, step))
    assert a["recommended"] == b["recommended"] and a["processes"] == b["processes"]


@pytest.fixture
def exact_gives_up(monkeypatch):
    monkeypatch.setattr(stl_step, "_exact", lambda tris, out, seconds: (None, {"refused": "too much free form"}))


def test_a_wavy_side_comes_back_as_one_face(tmp_path):
    part = wavy()
    shape, r = stl_step.convert(str(stl(tmp_path, part, tol=0.01)), seconds=60)
    assert r["converter"] == "exact" and len(shape.Faces()) == len(part.val().Faces())
    assert shape.Volume() == pytest.approx(part.val().Volume(), rel=3e-4)


def test_what_the_first_refuses_goes_to_the_second_converter(tmp_path, exact_gives_up):
    part = wavy()
    shape, r = stl_step.convert(str(stl(tmp_path, part, tol=0.01)), seconds=300)
    assert shape is not None, r
    assert r["converter"] == "refit" and [t["converter"] for t in r["tried"]] == ["exact", "refit"]
    assert shape.Volume() == pytest.approx(part.val().Volume(), rel=3e-3)
    assert r["fit"]["corners_mm"] < 0.05


def test_out_of_time_says_what_to_do(tmp_path, monkeypatch, exact_gives_up):
    monkeypatch.setattr(stl_step, "_refit", lambda tris, out, seconds: (None, {"refused": "ran out of time"}))
    shape, r = stl_step.convert(str(stl(tmp_path, wavy())), seconds=60)
    assert shape is None and "stl-to-step" in r["fix"] and r["tried"][-1]["result"] == "ran out of time"


def test_a_rough_draft_kept_at_the_time_limit_gets_the_same_advice(tmp_path, monkeypatch, exact_gives_up):
    def draft(tris, out, seconds):
        cq.exporters.export(cq.Workplane().box(30, 12, 9), str(out))
        return out, {"stopped": True}

    monkeypatch.setattr(stl_step, "_refit", draft)
    shape, r = stl_step.convert(str(stl(tmp_path, wavy())), seconds=60)
    assert shape is None and "mm off" in r["tried"][-1]["result"] and "stl-to-step" in r["fix"]


def test_a_slow_run_is_really_stopped(tmp_path):
    out = tmp_path / "w" / "out.step"
    out.parent.mkdir()
    tris, _ = mesh.read_triangles(str(stl(tmp_path, wavy(), tol=0.001)))
    made, info = stl_step._refit(tris, out, 1.0)
    assert made is None and info["refused"] == "ran out of time"


@pytest.mark.skipif(sys.platform == "win32", reason="no such signal on Windows")
def test_running_out_of_memory_is_named(tmp_path, monkeypatch):
    killed = tmp_path / "killed.py"
    killed.write_text("import os; os.kill(os.getpid(), 9)")
    monkeypatch.setattr(stl_step, "REFIT", killed)
    tris, _ = mesh.read_triangles(str(stl(tmp_path, cq.Workplane().box(5, 5, 5))))
    assert stl_step._refit(tris, tmp_path / "out.step", 60) == (None, {"refused": "ran out of memory"})


@pytest.mark.parametrize("wrong, says", [
    (lambda: cq.Workplane().box(60, 40, 8.9), "mm off"),
    (lambda: cq.Workplane().box(60, 40, 8).faces(">Z").workplane().hole(3), "mm off"),
    (lambda: cq.Workplane().box(60, 40, 8).faces(">Z"), "not a valid solid"),
])
def test_a_wrong_result_is_never_handed_over(tmp_path, monkeypatch, wrong, says):
    def bad(tris, out, seconds):
        cq.exporters.export(cq.Workplane(obj=wrong().val()), str(out))
        return out, {}

    box = stl(tmp_path, cq.Workplane().box(60, 40, 8))
    tris, _ = mesh.read_triangles(str(box))
    assert says in fit.measure(wrong().val(), tris)[1]
    monkeypatch.setattr(stl_step, "_exact", bad)
    monkeypatch.setattr(stl_step, "_refit", bad)
    shape, r = stl_step.convert(str(box))
    assert shape is None and "error" in r and len(r["tried"]) == 2


def test_units(tmp_path):
    p = str(stl(tmp_path, cq.Workplane().box(60, 40, 8), scale=0.001))
    shape, r = stl_step.convert(p)
    assert shape is None and "units" in r["fix"] and "0.06" in r["error"]
    shape, r = stl_step.convert(p, units="m")
    assert r["size_mm"] == [60, 40, 8] and shape.Volume() == pytest.approx(60 * 40 * 8, rel=1e-5)
    assert "units" in stl_step.convert(p, units="feet")[1]["error"]


def test_separate_bodies_and_inside_out_meshes(tmp_path):
    two = cq.Workplane().box(10, 10, 10).union(cq.Workplane().center(30, 0).box(8, 8, 8))
    p = stl(tmp_path, cq.Compound.makeCompound(two.val().Solids()))
    r = server.stl_to_step(stl_path=str(p), out_dir=str(tmp_path / "o"))
    assert r["bodies"] == 2 and any("split_assembly" in n for n in r["notes"])
    tris, _ = mesh.read_triangles(str(p))
    mesh._write_stl(tris[:, ::-1], str(p))
    shape, _ = stl_step.convert(str(p))
    assert shape.Volume() == pytest.approx(1512, rel=1e-5)


def test_inputs_are_checked(tmp_path, monkeypatch):
    assert "error" in server.stl_to_step()
    assert "error" in server.stl_to_step(stl_path=str(tmp_path / "missing.stl"))
    assert "error" in server.stl_to_step(stl_base64="not base64!")
    assert "error" in server.stl_to_step(stl_url="https://example.com/part.stl")
    text = tmp_path / "x.stl"
    text.write_text("hello")
    assert "error" in server.stl_to_step(stl_path=str(text))
    data = base64.b64encode(stl(tmp_path, cq.Workplane().box(5, 5, 5)).read_bytes()).decode()
    assert "files" in server.stl_to_step(stl_base64=data, out_dir=str(tmp_path / "o"))
    monkeypatch.setitem(server.HOSTED, "on", True)
    assert "local paths" in server.stl_to_step(stl_path=str(text))["error"]


def test_command_line(tmp_path, capsys):
    p = stl(tmp_path, plate())
    with pytest.raises(SystemExit) as e:
        cli.main(["stl-to-step", str(p)])
    assert e.value.code == 0 and (tmp_path / "part.step").is_file()
    assert "CAD faces" in capsys.readouterr().out
    with pytest.raises(SystemExit) as e:
        cli.main(["stl-to-step", str(tmp_path / "nope.stl")])
    assert e.value.code == 2


def test_the_copy_of_refit_never_installs_anything():
    code = ("import sys; sys.path.insert(0, sys.argv[1]); import refit, inspect; from refit import deps; "
            "s = inspect.getsource(deps); assert 'pip' not in s and 'urllib' not in s and 'subprocess' not in s")
    subprocess.run([sys.executable, "-c", code, str(stl_step.REFIT.parent)], check=True, timeout=120)


def test_exact_converter_says_no_to_free_form():
    x, y = np.meshgrid(np.linspace(0, 40, 12), np.linspace(0, 30, 9), indexing="ij")
    bumps = np.random.default_rng(1).uniform(-1.2, 1.2, x.shape)  # a rock: nothing goes through these corners
    shape, info = solid.convert(closed_under(np.stack([x, y, 12 + bumps], -1), 0.0), 30)
    assert shape is None and "refused" in info


def test_converter_page_opens_on_the_converter():
    from starlette.testclient import TestClient

    with TestClient(server.http_app("0.0.0.0")) as c:
        page, app = c.get("/stl-to-step"), c.get("/app").text
    assert page.status_code == 200 and "<title>STL to STEP converter" in page.text
    assert "Will your part <em>" not in page.text and "Will your part <em>" in app
    for old, _ in server._STL_PAGE:
        assert old in app, old  # every replacement still finds its text


def test_sizes_come_back_exact_not_nearly():
    """A radius of 5 is 5, not 4.9996: the fit uses the corners at the precision of the file."""
    from fabrouter.stl_step import surfaces

    rng = np.random.default_rng(3)
    a = surfaces.unit(np.array([0.3, -0.8, 0.5]))
    u = surfaces.perp(a)
    v = np.cross(a, u)
    t, z = rng.uniform(0, 1.2, 30), rng.uniform(2, 12, 30)
    ring = np.cos(t)[:, None] * u + np.sin(t)[:, None] * v
    near = a + np.array([2e-3, 1e-3, 0])
    c = surfaces.Cylinder([0.02, 0.01, 0], near, 5.01).fit(z[:, None] * a + 5 * ring)
    assert c.r == pytest.approx(5, abs=1e-6) and abs(c.a @ a) == pytest.approx(1, abs=1e-10)
    k = surfaces.Cone([0.02, 0.01, 0], near, 0.41).fit(z[:, None] * (a + np.tan(0.4) * ring))
    assert k.h == pytest.approx(0.4, abs=1e-6) and np.abs(k.p).max() < 1e-5


def test_two_nearly_equal_rounds_stay_two(tmp_path):
    """Rounds whose sizes differ by less than the welding tolerance are not blended into one that fits neither."""
    part = cq.Workplane().box(40, 40, 6).faces(">Z").workplane().circle(8).extrude(5).faces(">Z").workplane()
    part = part.circle(7.9996).extrude(5)
    shape, _ = solid.convert(np.asarray(mesh.read_triangles(str(stl(tmp_path, part, tol=0.001)))[0], float))
    assert shape is not None
    r = sorted({round(f._geomAdaptor().Cylinder().Radius(), 4) for f in cq.Shape.cast(shape.wrapped).Faces()
                if f.geomType() == "CYLINDER"})
    assert r == [7.9996, 8.0]


@pytest.mark.skipif(sys.platform == "win32", reason="a shell script stands in for the process")
def test_a_crash_in_the_exact_step_does_not_reach_the_server(tmp_path, monkeypatch):
    fake = tmp_path / "crashes"
    fake.write_text("#!/bin/sh\nkill -11 $$\n")
    fake.chmod(0o755)
    (tmp_path / "w").mkdir()
    monkeypatch.setattr(stl_step.sys, "executable", str(fake))
    made, info = stl_step._exact(np.zeros((4, 3, 3)), tmp_path / "w" / "out.step", 5)
    assert made is None and info["refused"] == "stopped"


def test_a_partly_flat_result_is_the_last_resort_and_says_so(tmp_path, monkeypatch):
    box = cq.Workplane().box(60, 40, 8)

    def partly(tris, out, seconds):
        cq.exporters.export(box, str(out))
        return out, {"faceted": 0.031}

    def whole(tris, out, seconds):
        cq.exporters.export(box, str(out))
        return out, {}

    p = str(stl(tmp_path, box))
    monkeypatch.setattr(stl_step, "_exact", partly)
    monkeypatch.setattr(stl_step, "_refit", whole)
    assert stl_step.convert(p)[1]["converter"] == "refit"
    monkeypatch.setattr(stl_step, "_refit", lambda tris, out, seconds: (None, {"refused": "ran out of time"}))
    shape, r = stl_step.convert(p)
    assert shape is not None and r["faceted_pct"] == 3.1 and "3.1%" in stl_step.summary(r)


def closed_under(P, base):
    """Triangles of a grid of points P[i, j], closed off by straight walls down to z = base."""
    Q = P.copy()
    Q[:, :, 2] = base
    n, k = P.shape[:2]
    out = []
    for i in range(n - 1):
        for j in range(k - 1):
            a, b, c, d = (i, j), (i + 1, j), (i + 1, j + 1), (i, j + 1)
            out += [(P[a], P[b], P[c]), (P[a], P[c], P[d]), (Q[a], Q[c], Q[b]), (Q[a], Q[d], Q[c])]
    edge = [(i, 0) for i in range(n)] + [(n - 1, j) for j in range(1, k)]
    edge += [(i, k - 1) for i in range(n - 2, -1, -1)] + [(0, j) for j in range(k - 2, 0, -1)]
    for a, b in zip(edge, edge[1:] + edge[:1]):
        out += [(Q[a], Q[b], P[b]), (Q[a], P[b], P[a])]
    return np.array(out)


def blade(u, v):
    """Straight lines between two curves of degree 3, one twisted against the other."""
    a = np.stack([60 * u, 6 * u * (1 - u) + 4 * u**3, 20 + 9 * u * (1 - u)], -1)
    b = np.stack([5 + 50 * u, 30 + 8 * u**2, 26 - 7 * u**2 + 12 * u**3], -1)
    return a * (1 - v[..., None]) + b * v[..., None]


def test_a_lofted_face_is_found_from_a_coarse_mesh():
    u, v = np.meshgrid(np.linspace(0, 1, 11), np.linspace(0, 1, 6), indexing="ij")
    m = surfaces.Welded(closed_under(blade(u, v), 0.0))
    up = m.N[:, 2] > 0.3
    found = ruled.find(m, up, 1e-5, lambda: True)
    assert len(found) == 1 and set(found[0][0]) == set(np.where(up)[0])
    w, z = np.random.default_rng(1).random((2, 200))
    assert found[0][1].dist(blade(w, z)).max() < 1e-3  # between the corners too, where the mesh is far off
    assert found[0][1].geom() is not None


def test_a_row_of_triangles_between_two_arcs_is_one_face():
    def arcs(u, v):
        t = 1.5 * u
        a = np.stack([40 * np.cos(t), 40 * np.sin(t), 30 + 0 * t], -1)
        b = np.stack([8 * np.cos(t), 8 * np.sin(t) * 0.8, 60 + 8 * np.sin(t) * 0.6], -1)
        return a * (1 - v[..., None]) + b * v[..., None]

    grid = np.meshgrid(np.linspace(0, 1, 12), [0.0, 1.0], indexing="ij")
    P = arcs(*grid)
    m = surfaces.Welded(closed_under(P, 0.0))
    top = np.where(np.isin(m.F, [np.abs(m.V - p).sum(1).argmin() for p in P.reshape(-1, 3)]).all(1))[0]
    sf, _ = ruled.strip(m, top)
    w, z = np.random.default_rng(1).random((2, 200))
    assert sf.dist(arcs(w, z)).max() < 1e-4
    P[4, 1] += [0, 0, 0.05]  # one corner off its arc: no longer that face
    m = surfaces.Welded(closed_under(P, 0.0))
    assert ruled.strip(m, top) is None


def test_a_coarse_mesh_is_excused_only_as_far_as_it_is_explained():
    ball = cq.Workplane().sphere(20).val()
    v, t = ball.tessellate(1.5, 0.6)
    tris = np.array([p.toTuple() for p in v])[np.array(t)]
    ball = cq.Workplane().sphere(20).val()  # a new one, not drawn coarsely yet
    got, why = fit.measure(ball, tris)
    assert "mm off the mesh" in why or "volume differs" in why
    assert got["corners_mm"] < 0.011  # the corners are on the ball itself
    missing = ball.Volume() - abs(fit._volume(tris))
    assert fit.measure(ball, tris, (got["surface_mm"], missing))[1] is None
    assert fit.measure(ball, tris, (got["surface_mm"], -missing))[1] is not None


def true_volume(shape):
    """From a fine mesh: the CAD kernel's own figure is off by up to 0.3% for a wall along a closed spline."""
    v, t = cq.Shape.cast(shape.copy().wrapped).tessellate(0.002, 0.03)
    x = np.array([p.toTuple() for p in v])[np.array(t)]
    return np.einsum("ij,ij->i", x[:, 0], np.cross(x[:, 1], x[:, 2])).sum() / 6


def rebuilt(shape, tol=0.02, turn=0.2):
    """(the solid made from its mesh, the solid itself)."""
    s = shape.val() if hasattr(shape, "val") else shape
    s = cq.Shape.cast(s.copy().wrapped)
    v, t = s.tessellate(tol, turn)
    got, info = solid.convert(np.array([p.toTuple() for p in v])[np.array(t)], 60)
    assert got is not None, info
    return got, s


# The same shape meshed differently: where the triangles fall must not decide what comes back.
MESHES = [(0.02, 0.2), (0.012, 0.25), (0.03, 0.15), (0.04, 0.28)]


@pytest.mark.parametrize("mesh_as", MESHES)
def test_a_wall_along_a_curve_and_its_rounded_edge(mesh_as):
    part = (
        cq.Workplane()
        .moveTo(0, 0)
        .spline([(15, 6), (32, 2), (50, 9)], includeCurrent=True)
        .lineTo(50, 40)
        .lineTo(0, 40)
        .close()
        .extrude(12)
        .faces(">Z")
        .edges("%BSPLINE")
        .fillet(2)
    )
    got, s = rebuilt(part, *mesh_as)
    assert len(got.Faces()) <= len(s.Faces()) + 4  # not one flat for every triangle
    assert abs(true_volume(got) / true_volume(s) - 1) < 2e-4


@pytest.mark.parametrize("mesh_as", MESHES)
@pytest.mark.parametrize("top", ["fillet", "chamfer"])
def test_what_runs_round_a_closed_outline(top, mesh_as):
    a = np.linspace(0, 2 * np.pi, 17)[:-1]
    r = 20 + 2.5 * np.cos(3 * a)
    part = cq.Workplane().spline([(x * np.cos(t), y) for x, t, y in zip(r, a, r * np.sin(a))], periodic=True).close()
    part = getattr(part.extrude(10).faces(">Z").edges(), top)(1.5)
    got, s = rebuilt(part, *mesh_as)
    assert len(got.Faces()) <= 16  # 4 at best; a mesh this coarse can leave a few scraps, not a flat for every triangle
    assert abs(true_volume(got) / true_volume(s) - 1) < 1e-3  # the mesh is 0.55% off: it skips long stretches


def test_a_ring_finds_its_own_axis():
    t, p = np.meshgrid(np.linspace(0, 2, 12), np.linspace(0, 1.5, 7))
    true = surfaces.Torus([1, 2, 3], [0, 0, 1], 12, 2)
    rho = 12 + 2 * np.cos(p.ravel())
    x = np.c_[1 + rho * np.cos(t.ravel()), 2 + rho * np.sin(t.ravel()), 3 + 2 * np.sin(p.ravel())]
    assert np.abs(true.dist(x)).max() < 1e-9
    got = surfaces.Torus([1.004, 1.997, 3.002], [0.001, 0, 1], 12.01, 1.99).free_fit(x)
    assert np.abs(got.dist(x)).max() < 1e-7
    assert abs(got.R - 12) < 1e-5 and abs(got.r - 2) < 1e-5


def test_a_border_does_not_swing_out_where_corners_are_far_apart():
    """The mesh of a spline wall leaves out corners where it runs nearly straight."""
    a = np.linspace(0, 2 * np.pi, 17)[:-1]
    r = 20 + 2.5 * np.cos(3 * a)
    part = cq.Workplane().spline([(x * np.cos(t), y) for x, t, y in zip(r, a, r * np.sin(a))], periodic=True).close()
    got, s = rebuilt(part.extrude(10).faces(">Z").edges().fillet(1.5))
    side = [f for f in s.Faces() if f.geomType() != "PLANE"]
    for e in got.Edges():
        for p in e.positions(np.linspace(0.01, 0.99, 40)):
            if p.z < 0.01:
                assert min(f.distance(cq.Vertex.makeVertex(*p.toTuple())) for f in side) < 0.02


def test_a_long_straight_border_with_tiny_steps_at_its_ends_stays_straight():
    """A round along an edge: a curve through its few corners swung a millimetre out and took the volume along."""
    flat = ("plane", np.array([0, 0, 1.0]), np.array([0, 0, 1.0]))
    side = surfaces.Cylinder([0, 0, 0], [1, 0, 0], 1)
    x, w = np.array([-0.25, -0.12, 0, 100, 100.12, 100.25]), np.array([0.012, 0.003, 0, 0, 0.003, 0.012])
    X = np.c_[x, w, np.sqrt(1 - w**2)]
    for Y in (X, X[2:], X[1:4]):
        Q = solid._denser(Y, False, flat, side, 0.005)
        e = cq.Edge.makeSpline([cq.Vector(*q) for q in Q])
        away = np.array([e.positionAt(z).toTuple() for z in np.linspace(0, 1, 200)])
        assert np.hypot(away[:, 1], away[:, 2] - 1).max() < 0.02


def test_a_bent_pipe_is_still_valid_once_saved(tmp_path):
    """Its bend, one face all the way round, must not open up in the file."""
    bend = cq.Workplane("XZ").center(7.5, 0).circle(5).revolve(90, (-7.5, 0), (-7.5, 1))
    part = bend.union(cq.Workplane("XZ").center(7.5, 0).circle(5).extrude(12))
    got, report = stl_step.convert(str(stl(tmp_path, part, tol=0.005)), "mm", 80)
    assert got is not None and report["converter"] == "exact", report
    assert solid._saved(got).isValid()
    assert got.Volume() == pytest.approx(part.val().Volume(), rel=1e-3)


@pytest.mark.parametrize("tol, angle", [(0.05, 0.3), (0.01, 0.15), (0.01, 0.1)])
def test_bent_pipes_come_back_face_for_face(tol, angle):
    """Nothing but the straight parts tells where a bend turns; its sides are one flat strip from end to end."""
    way = cq.Workplane("XZ").lineTo(0, 20).radiusArc((10, 30), 10).lineTo(30, 30).radiusArc((40, 20), 10).lineTo(40, 5)
    pipe = cq.Workplane().circle(4).circle(3).sweep(way)
    elbow = cq.Workplane("XZ").center(12, 0).circle(5).circle(4).revolve(90, (-12, 0), (-12, 1))
    for part in (pipe, elbow):
        s = cq.Shape.cast(part.val().copy().wrapped)
        v, t = s.tessellate(tol, angle)
        got, info = solid.convert(np.array([p.toTuple() for p in v])[np.array(t)].astype(np.float32).astype(float), 60)
        assert got is not None, info
        assert sorted(f.geomType() for f in got.Faces()) == sorted(f.geomType() for f in s.Faces())
        assert got.Volume() == pytest.approx(s.Volume(), rel=1e-4)


def test_a_flat_across_two_diameters_stays_flat():
    """All its corners lie on the two round faces next to it, as those of a strip of a round face do."""
    shaft = cq.Workplane().circle(5).extrude(20).faces(">Z").workplane().circle(4).extrude(15)
    got, s = rebuilt(shaft.cut(cq.Workplane().box(20, 20, 60).translate((13.5, 0, 20))))
    assert len(got.Faces()) == len(s.Faces())


def test_the_step_of_a_curve_fit_is_not_made_of_rounding():
    """More points than unknowns and next to no damping: the plain equations have no answer there, only noise, which
    differed between processors, and so did the faces found."""
    r = np.random.default_rng(1)
    for _ in range(20):
        J = r.normal(size=(40, 9)) @ np.diag(np.logspace(0, -5, 9))
        off = r.normal(size=40)
        right = np.linalg.lstsq(J, off, rcond=None)[0]
        assert np.abs(ruled._stepper(J, off)(1e-16) - right).max() < 1e-3 * np.abs(right).max()


def test_quick_and_slow_ways_to_a_point_on_a_patch_agree():
    from fabrouter.stl_step import patches

    rng = np.random.default_rng(3)
    k = np.r_[[0.0] * 4, 0.3, 0.55, [1.0] * 4]
    s = patches.Free(k, k, rng.normal(size=(6, 6, 3)), rng.random((50, 2)), np.arange(48).reshape(-1, 3))
    uv = rng.random((40, 2))
    for way in ((0, 0), (1, 0), (0, 1)):
        a, b = (patches._basis(k, uv[:, i], way[i]).toarray() for i in (0, 1))
        slow = np.einsum("ni,nj,ijk->nk", a, b, s.C)
        assert np.abs(s._all(uv, [way])[0] - slow).max() < 1e-9


def test_a_coarse_ball_with_flats_and_a_hole(tmp_path):
    ball = cq.Workplane().sphere(12).intersect(cq.Workplane().box(40, 40, 16))
    part = ball.cut(cq.Workplane().circle(4).extrude(40, both=True))
    for tol, angle in ((0.1, 0.3), (0.01, 0.12)):  # one mesh is 1.5% short of the ball, the other fine
        path = tmp_path / f"ball{tol}.stl"
        cq.exporters.export(part, str(path), tolerance=tol, angularTolerance=angle)
        got, report = stl_step.convert(str(path), "mm", 60)
        assert got is not None, report
        assert len(got.Faces()) == 4
        assert abs(got.Volume() / part.val().Volume() - 1) < 1e-4


def test_round_faces_draw_at_every_fineness(tmp_path):
    part = cq.Workplane().circle(30).extrude(6).faces(">Z").workplane().circle(14).extrude(20)
    part = part.faces(">Z").workplane().hole(18).faces(">Z").edges().chamfer(1)
    got, _ = stl_step.convert(stl(tmp_path, part, tol=0.05), "mm", 60)
    out = tmp_path / "out.step"
    cq.exporters.export(cq.Workplane(obj=got), str(out))
    faces = cq.importers.importStep(str(out)).faces().vals()
    assert any(f.geomType() == "CONE" for f in faces)
    assert all(fit.draws(f) for f in faces)


def test_flats_in_a_row_stay_flats_when_the_mesh_draws_its_holes_finely(tmp_path):
    bar = cq.Workplane("XY").polyline([(0, 0), (40, 0), (40, 12), (38.66, 17), (35, 20.66), (30, 22), (0, 22)]).close()
    part = bar.extrude(30).faces("<Y").workplane(centerOption="CenterOfBoundBox").hole(5.5)
    path = tmp_path / "bar.stl"
    cq.exporters.export(part, str(path), tolerance=0.01, angularTolerance=0.1)
    shape, report = stl_step.convert(str(path), "mm", 60)
    assert shape is not None, report
    assert report["faces"] == {"flat": 9, "cylinder": 1}
    assert abs(shape.Volume() / part.val().Volume() - 1) < 1e-4


def _without(part, tmp_path, *lost):
    """The mesh of a part with some of its faces left out, as a failed export leaves it."""
    tris = []
    for k, f in enumerate(part.faces().vals()):
        if k not in lost:
            x, t = f.tessellate(0.01, 0.1)
            tris.append(np.array([p.toTuple() for p in x])[np.array(t)])
    return np.concatenate(tris)


def _volume(tris):
    return float(np.einsum("ij,ij->i", tris[:, 0], np.cross(tris[:, 1], tris[:, 2])).sum() / 6)


def _which(part, kind, area=None):
    return [k for k, f in enumerate(part.faces().vals())
            if f.geomType() == kind and (area is None or abs(f.Area() - area) < 0.5)]


PLATE = cq.Workplane("XY").box(40, 30, 8)
SUNK = PLATE.faces(">Z").workplane().cskHole(5, 10, 90)
BORED = PLATE.faces(">Z").workplane().cboreHole(5, 10, 3)
SHAFT = cq.Workplane("XY").circle(6).extrude(10)


@pytest.mark.parametrize("part,lost,kinds", [
    (SUNK, _which(SUNK, "CONE"), ["round"]),  # a countersink, not a plug
    (SUNK, _which(SUNK, "CYLINDER"), ["round"]),
    (BORED, _which(BORED, "PLANE", np.pi * (25 - 6.25)), ["flat"]),  # the ring at the bottom of a counterbore
    (PLATE, _which(PLATE, "PLANE", 1200)[:1], ["flat"]),
    (SHAFT, _which(SHAFT, "PLANE"), ["flat", "flat"]),  # both ends of a shaft whose side is there
])
def test_a_face_the_export_left_out_is_put_back(tmp_path, part, lost, kinds):
    from fabrouter.stl_step.repair import repair

    assert lost
    whole, holed = _without(part, tmp_path), _without(part, tmp_path, *lost)
    surfaces.Welded(whole)
    with pytest.raises(surfaces.NotConvertible):
        surfaces.Welded(holed)
    mended, put = repair(holed)
    surfaces.Welded(mended)
    assert [f["kind"] for f in put] == kinds
    assert _volume(mended) == pytest.approx(_volume(whole), rel=1e-4)


def test_a_hole_that_is_not_plain_stays_open_and_a_closed_mesh_is_left_alone(tmp_path):
    from fabrouter.stl_step.repair import repair

    bent = PLATE.edges("|Z and >X and >Y").fillet(8)
    whole = _without(bent, tmp_path)
    assert repair(whole)[0] is whole
    slot = PLATE.faces(">Z").workplane().slot2D(16, 6).cutThruAll()
    stepped = cq.Workplane("XY").circle(8).extrude(3).faces(">Z").workplane().circle(5).extrude(3)
    for part, lost in [
        (bent, [*_which(bent, "CYLINDER"), _which(bent, "PLANE", 30 * 8)[0]]),  # two faces side by side
        (slot, [k for k, f in enumerate(slot.faces().vals()) if f.BoundingBox().xlen < 17 and f.BoundingBox().ylen < 7]),
        (stepped, [_which(stepped, "PLANE", np.pi * 64)[0], _which(stepped, "PLANE", np.pi * 25)[0]]),  # or a lost cone?
    ]:
        holed = _without(part, tmp_path, *lost)
        mended, put = repair(holed)
        assert mended is holed and put == []


def test_a_countersink_lost_in_the_export_comes_back_in_the_step_and_is_said(tmp_path):
    path = tmp_path / "sunk.stl"
    mesh._write_stl(_without(SUNK, tmp_path, *_which(SUNK, "CONE")), str(path))
    shape, report = stl_step.convert(str(path), "mm", 60)
    assert shape is not None, report
    assert shape.Volume() == pytest.approx(SUNK.val().Volume(), rel=1e-4)
    assert report["faces"]["cone"] and report["faces"]["cylinder"]
    assert report["faces_put_back"][0]["kind"] == "round"
    assert "Check there" in stl_step.summary(report)


def test_a_long_straight_border_is_not_drawn_as_a_huge_arc():
    """A hair's noise at the two ends of a long border: a circle metres wide goes through every point, and left the
    faces by millimetres in between, so both were given up for flats."""
    from fabrouter.stl_step import solid

    part = cq.Workplane().box(355, 85, 3).edges(">Y and >Z").fillet(1.5).val()
    v, t = part.tessellate(0.02, 0.1)
    tris = np.array([p.toTuple() for p in v])[np.array(t)]
    a, b = np.array([-177.5, 41.0, 1.5]), np.array([177.5, 41.0, 1.5])  # where the flat top meets the rounding
    at = [a + [x, -0.005, 0] for x in (0.07, 354.93)]
    out = []
    for tri in tris:
        i = [k for k in range(3) if min(np.abs(tri[k] - a).max(), np.abs(tri[k] - b).max()) < 1e-6]
        if len(i) < 2:
            out.append(tri)
            continue
        k = next(k for k in range(3) if k not in i)
        p, q, top = tri[(k + 1) % 3], tri[(k + 2) % 3], tri[k]
        line = [p, *(at if p[0] < q[0] else at[::-1]), q]
        out += [np.array([top, x, y]) for x, y in zip(line, line[1:])]
    assert len(out) == len(tris) + 4
    shape, info = solid.convert(np.array(out), 30)
    assert shape is not None, info
    assert shape.isValid() and len(shape.Faces()) == 7
    assert abs(shape.Volume() / part.Volume() - 1) < 1e-4
    assert max(e.Length() for e in shape.Edges()) < 355.01


def test_a_result_has_to_last_through_both_saves(monkeypatch):
    """A face whose border was allowed an 11 mm gap was valid once saved, and fell apart the next time."""
    box = cq.Workplane().box(60, 40, 8).val()
    assert solid.lasts(box, 72) == 2
    saves, saved = [], solid._saved

    def second_fails(shape):
        saves.append(shape)
        bow_tie = cq.Wire.makePolygon([cq.Vector(*p) for p in ((0, 0), (9, 9), (9, 0), (0, 9))], close=True)
        return saved(shape) if len(saves) == 1 else cq.Face.makeFromWires(bow_tie)

    monkeypatch.setattr(solid, "_saved", second_fails)
    assert solid.lasts(box, 72) == 1 and len(saves) == 2


def test_the_face_with_the_loosest_border_is_the_one_to_rebuild():
    from OCP.BRep import BRep_Builder

    faces = cq.Workplane().box(60, 40, 8).val().Faces()
    BRep_Builder().UpdateEdge(faces[3].Edges()[0].wrapped, 2.0)
    shared = [i for i, f in enumerate(faces) if any(e.isSame(faces[3].Edges()[0]) for e in f.Edges())]
    assert solid._loosest(faces) == shared and 3 in shared and len(shared) == 2


def test_what_falls_apart_once_saved_goes_to_the_next_converter(tmp_path, monkeypatch):
    box = cq.Workplane().box(60, 40, 8)

    def made(tris, out, seconds):
        cq.exporters.export(box, str(out))
        return out, {}

    monkeypatch.setattr(stl_step, "_exact", made)
    monkeypatch.setattr(stl_step, "_refit", made)
    saves = stl_step._saves
    monkeypatch.setattr(stl_step, "_saves", lambda shape, path: path.parent.name != "exact" and saves(shape, path))
    shape, r = stl_step.convert(str(stl(tmp_path, box)))
    assert shape is not None and r["converter"] == "refit"
    assert "once saved" in r["tried"][0]["result"]
    open_box = cq.Shell.makeShell(box.val().Faces()[:5])
    assert not saves(open_box, tmp_path / "open.step")

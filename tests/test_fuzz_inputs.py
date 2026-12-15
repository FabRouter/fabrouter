"""Fuzz every way data gets into FabRouter. An agent (or an attacker, when hosted) controls all of these inputs:
whatever they send, the tools must answer with a result or {error, fix}, never crash, and never touch the
filesystem outside their own directory."""

import base64
import json
import math

from hypothesis import given, note, settings
from hypothesis import strategies as st

import pytest

from fabrouter import server


@pytest.fixture(autouse=True, scope="module")
def _no_demand_log():
    mp = pytest.MonkeyPatch()
    mp.setenv("FABROUTER_DEMAND_LOG", "off")
    yield
    mp.undo()

JSONISH = st.recursive(
    st.none()
    | st.booleans()
    | st.integers(-(10**9), 10**9)
    | st.floats(allow_nan=True, allow_infinity=True)
    | st.text(max_size=30),
    lambda kids: (
        st.lists(kids, max_size=4)
        | st.dictionaries(st.text(max_size=12), kids, max_size=4)
    ),
    max_leaves=12,
)
NUM = st.one_of(
    st.floats(allow_nan=True, allow_infinity=True),
    st.integers(-(10**6), 10**6),
    st.floats(-1e3, 1e3),
    st.text(max_size=5),
    st.none(),
    st.booleans(),
)


def answered(r) -> None:
    assert isinstance(r, dict)
    json.dumps(r, allow_nan=True)  # the MCP layer must be able to serialise it
    if "error" in r:
        assert isinstance(r["error"], str) and r["error"]


# ---- names become file names ----------------------------------------------------------------------------------


@given(st.text())
def test_any_name_becomes_a_safe_servable_file_name(name):
    n = server._safe_name(name)
    assert 1 <= len(n) <= 40 and all(
        c in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_" for c in n
    )
    for ext in (".step", ".stl", ".pdf", ".py", "_flat.dxf"):
        assert server._FILE_NAME.match(n + ext)


@given(st.text(max_size=80))
def test_route_patterns_reject_path_tricks(s):
    if server._FILE_NAME.match(s):
        assert (
            "/" not in s and "\\" not in s and chr(0) not in s and not s.startswith(".")
        )
        assert ".." not in s
    if server._FILE_ID.match(s):
        assert len(s) == 32 and set(s) <= set("0123456789abcdef")


# ---- template parameters --------------------------------------------------------------------------------------


@settings(max_examples=60)
@given(data=st.data(), template=st.sampled_from(sorted(server.TEMPLATES)))
def test_design_part_survives_any_parameters(data, template, tmp_path_factory):
    keys = sorted(server.TEMPLATES[template].DEFAULTS)
    params = data.draw(
        st.dictionaries(st.sampled_from(keys) | st.text(max_size=8), NUM, max_size=4)
    )
    note(f"params={params}")
    r = server.design_part(template, params, str(tmp_path_factory.mktemp("fz")))
    answered(r)
    if "error" not in r:
        assert r["check"]["ok"] in (True, False)
        for v in r["parameters"].values():
            if isinstance(v, float):
                assert math.isfinite(v), "a non-finite parameter produced a part"


# ---- STEP uploads ---------------------------------------------------------------------------------------------

STEP_HEAD = b"ISO-10303-21;\nHEADER;\nFILE_DESCRIPTION(('x'),'2;1');\nENDSEC;\nDATA;\n"


@settings(max_examples=60)
@given(
    raw=st.binary(max_size=4000)
    | st.builds(
        lambda b: STEP_HEAD + b + b"\nENDSEC;\nEND-ISO-10303-21;\n",
        st.binary(max_size=2000),
    ),
    process=st.sampled_from(sorted(server.checker.PROCESS_RULES)),
)
def test_check_part_survives_any_upload(raw, process):
    answered(server.check_part(process, step_base64=base64.b64encode(raw).decode()))


@given(s=st.text(max_size=200))
def test_check_part_survives_any_base64_string(s):
    answered(server.check_part("fdm", step_base64=s))


# ---- whole projects -------------------------------------------------------------------------------------------

part_spec = st.fixed_dictionaries(
    {},
    optional={
        "name": st.text(max_size=20) | JSONISH,
        "quantity": NUM,
        "template": st.sampled_from(sorted(server.TEMPLATES))
        | st.text(max_size=10)
        | JSONISH,
        "parameters": st.dictionaries(st.text(max_size=10), NUM, max_size=3) | JSONISH,
        "process": st.sampled_from(["auto", *server.checker.PROCESS_RULES]) | JSONISH,
        "step_base64": st.text(max_size=40) | JSONISH,
        "material_class": st.sampled_from(["metal", "plastic", "wood"]) | JSONISH,
        "tolerance_mm": NUM,
        "thickness_mm": NUM,
        "expects_hollow": JSONISH,
    },
)


@settings(max_examples=60)
@given(
    parts=st.lists(part_spec, min_size=1, max_size=4),
    country=st.text(max_size=5) | st.sampled_from(["IN", "US"]),
)
def test_plan_project_survives_any_part_list(parts, country, tmp_path_factory):
    r = server.plan_project(parts, country, out_dir=str(tmp_path_factory.mktemp("fz")))
    answered(r)
    if len(country.strip()) != 2 or not country.strip().isascii() or not country.strip().isalpha():
        assert "error" in r
        return
    assert len(r["parts"]) == len(parts)
    names = [p["name"] for p in r["parts"]]
    assert len(set(names)) == len(names), "two parts would overwrite each other's files"
    for p in r["parts"]:
        assert p["status"] in ("ok", "blocked", "error")
    assert r["ready"] == (not r["blocking"])


@st.composite
def plausible_part(draw):
    """Mostly-valid parts, so the fuzzer reaches the build, check, drawing and maker steps, with the occasional
    hostile value in one field."""
    t = draw(st.sampled_from(sorted(server.TEMPLATES)))
    defaults = server.TEMPLATES[t].DEFAULTS
    keys = draw(st.lists(st.sampled_from(sorted(defaults)), max_size=3, unique=True))
    params = {k: draw(st.floats(0.05, 3).map(lambda f, d=defaults[k]: round(d * f, 3) if d else f) | NUM)
              for k in keys}
    spec = dict(template=t, parameters=params, quantity=draw(st.integers(1, 500)))
    if draw(st.booleans()):
        spec["process"] = draw(st.sampled_from(["auto", *server.checker.PROCESS_RULES]))
    if draw(st.booleans()):
        spec["name"] = draw(st.sampled_from(["bracket", "bracket", "Bracket!", "../../etc/passwd", "x" * 90]))
    return spec


@settings(max_examples=40)
@given(parts=st.lists(plausible_part(), min_size=1, max_size=3), country=st.sampled_from(["IN", "US", "DE", "ZZ"]))
def test_plan_project_deep_paths(parts, country, tmp_path_factory):
    out = tmp_path_factory.mktemp("fz")
    r = server.plan_project(parts, country, out_dir=str(out))
    answered(r)
    assert len(r["parts"]) == len(parts)
    names = [p["name"] for p in r["parts"]]
    assert len(set(names)) == len(names)
    for p in r["parts"]:
        for path in (p.get("files") or {}).values():
            assert str(out) in path and ".." not in path  # files stay inside out_dir
        if p["status"] != "error":
            assert p["process"] in server.checker.PROCESS_RULES
    assert r["ready"] == (not r["blocking"])

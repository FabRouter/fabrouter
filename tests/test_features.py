"""No-code part edits (`features`): holes, slots and rectangular pockets/cutouts on design_part, edit_part
and plan_project, without running user code. Covers the agent-eval gap (proof/agent_eval/r3/hosted/
FINDINGS.md D3, MISSING FUNCTIONALITY #1): "a 100x60 plate with M4 corner holes and a slot in the middle" --
no template has a slot and, before this, there was no way to add one without code (refused when hosted)."""

import base64

import cadquery as cq
import pytest

from fabrouter import features, server
from fabrouter.drawing import find_cutouts, find_holes, find_slots

BASE = "https://fr.example.test"

MOTOR_PLATE_FEATURES = [
    dict(
        type="hole",
        face="top",
        x=44,
        y=24,
        kind="clearance",
        callout="M4",
        through=True,
    ),
    dict(
        type="hole",
        face="top",
        x=-44,
        y=24,
        kind="clearance",
        callout="M4",
        through=True,
    ),
    dict(
        type="hole",
        face="top",
        x=44,
        y=-24,
        kind="clearance",
        callout="M4",
        through=True,
    ),
    dict(
        type="hole",
        face="top",
        x=-44,
        y=-24,
        kind="clearance",
        callout="M4",
        through=True,
    ),
    dict(type="slot", face="top", x=0, y=0, length_mm=30, width_mm=8, through=True),
]


@pytest.fixture
def hosted(tmp_path, monkeypatch):
    monkeypatch.setitem(server.HOSTED, "on", True)
    monkeypatch.setitem(server.HOSTED, "files_dir", tmp_path)
    monkeypatch.setitem(server.HOSTED, "public_url", BASE)
    monkeypatch.setitem(server.HOSTED, "bucket", None)
    monkeypatch.setenv("FABROUTER_DEMAND_LOG", str(tmp_path / "demand.jsonl"))
    return tmp_path


def _motor_plate_params():
    return dict(frame=1, width=100, height=60, thickness=3)


def test_design_part_motor_plate_corner_holes_and_centre_slot():
    """The exact eval scenario: motor_plate frame=1 (100x60x3) + 4 M4 corner holes + a centre slot."""
    r = server.design_part(
        "motor_plate", _motor_plate_params(), features=MOTOR_PLATE_FEATURES
    )
    assert r["check"]["ok"] is True
    assert r["features"]["errors"] == []
    assert len(r["features"]["applied"]) == 5
    shape = cq.importers.importStep(r["files"]["step"]).val()
    holes = find_holes(shape)
    assert len(holes) == 4
    assert all(abs(h.diameter - 4.5) < 0.01 for h in holes)
    slots = find_slots(shape)
    assert len(slots) == 1
    assert abs(slots[0].length - 30) < 0.01 and abs(slots[0].width - 8) < 0.01
    # the drawing was built from the edited shape too (make_pdf ran after features were applied)
    assert r["files"]["drawing_pdf"]


def test_design_part_without_features_is_unaffected():
    r = server.design_part("motor_plate", _motor_plate_params())
    assert "features" not in r
    assert r["check"]["ok"] is True


def test_edit_part_on_a_base64_step():
    base = server.design_part("motor_plate", _motor_plate_params())
    step_bytes = open(base["files"]["step"], "rb").read()
    b64 = base64.b64encode(step_bytes).decode()
    r = server.edit_part(
        features=MOTOR_PLATE_FEATURES,
        step_base64=b64,
        process="laser_cut_bend",
        material="aluminium 5052",
        thickness_mm=3.0,
        quantity=4,
        country="IN",
    )
    assert r["check"]["ok"] is True
    assert r["features"]["errors"] == []
    assert len(r["features"]["applied"]) == 5
    assert r["estimate"]["currency"] == "INR"
    shape = cq.importers.importStep(r["files"]["step"]).val()
    assert len(find_holes(shape)) == 4
    assert len(find_slots(shape)) == 1


def _motor_plate_step_base64(tmp_path) -> str:
    from fabrouter.parts import motor_plate

    p = tmp_path / "base.step"
    cq.exporters.export(motor_plate.make(**_motor_plate_params()), str(p))
    return base64.b64encode(p.read_bytes()).decode()


def test_edit_part_hosted_returns_urls(hosted):
    b64 = _motor_plate_step_base64(hosted)
    r = server.edit_part(
        features=MOTOR_PLATE_FEATURES, step_base64=b64, process="laser_cut_bend"
    )
    assert r["check"]["ok"] is True
    for url in r["files"].values():
        assert url.startswith(BASE + "/files/")


def test_design_part_features_hosted(hosted):
    r = server.design_part(
        "motor_plate", _motor_plate_params(), features=MOTOR_PLATE_FEATURES
    )
    assert r["check"]["ok"] is True
    assert len(r["features"]["applied"]) == 5
    for url in r["files"].values():
        assert url.startswith(BASE + "/files/")


def test_plan_project_part_features():
    r = server.plan_project(
        parts=[
            dict(
                name="plate",
                quantity=4,
                template="motor_plate",
                parameters=_motor_plate_params(),
                features=[
                    dict(
                        type="slot",
                        face="top",
                        x=0,
                        y=0,
                        length_mm=30,
                        width_mm=8,
                        through=True,
                    )
                ],
            )
        ],
        country="IN",
    )
    row = r["parts"][0]
    assert row["status"] == "ok"
    assert row["features"]["errors"] == []
    assert len(row["features"]["applied"]) == 1
    assert not r["blocking"]


def test_plan_project_rejects_too_many_features_per_part():
    r = server.plan_project(
        parts=[
            dict(
                name="plate",
                quantity=1,
                template="motor_plate",
                features=[
                    dict(type="hole", face="top", x=0, y=0, dia_mm=1, through=True)
                ]
                * (features.MAX_FEATURES + 1),
            )
        ],
        country="US",
    )
    assert r["parts"][0]["status"] == "error"
    assert "at most" in r["parts"][0]["error"]


@pytest.mark.parametrize(
    "bad,reason_substr",
    [
        (
            dict(type="hole", face="top", x=200, y=0, dia_mm=4.5, through=True),
            "does not fit on this face",
        ),
        (
            dict(type="hole", face="top", x=0, y=0, dia_mm=-4.5, through=True),
            "must be between",
        ),
        (
            dict(type="hole", face="top", x=0, y=0, dia_mm=4.5, depth_mm=-1),
            "must be between",
        ),
        (dict(type="bogus", face="top", x=0, y=0), "type must be one of"),
        (
            dict(type="hole", face="upside-down", x=0, y=0, dia_mm=4.5, through=True),
            "face must be one of",
        ),
        (dict(type="hole", face="top", x=0, y=0, dia_mm=4.5), "give depth_mm"),
        (
            dict(
                type="slot", face="top", x=0, y=0, length_mm=5, width_mm=8, through=True
            ),
            "must be smaller",
        ),
    ],
)
def test_invalid_feature_gives_a_per_feature_error_not_a_crash(bad, reason_substr):
    r = server.design_part("motor_plate", _motor_plate_params(), features=[bad])
    assert r["check"]["ok"] is True  # the part itself is unaffected; nothing was cut
    assert r["features"]["applied"] == []
    assert len(r["features"]["errors"]) == 1
    err = r["features"]["errors"][0]
    assert err["index"] == 0
    assert reason_substr in err["reason"]


def test_one_bad_feature_does_not_stop_the_others():
    feats = [
        dict(type="hole", face="top", x=44, y=24, dia_mm=4.5, through=True),
        dict(
            type="hole", face="top", x=9999, y=0, dia_mm=4.5, through=True
        ),  # invalid: off the face
        dict(type="hole", face="top", x=-44, y=24, dia_mm=4.5, through=True),
    ]
    r = server.design_part("motor_plate", _motor_plate_params(), features=feats)
    assert len(r["features"]["applied"]) == 2
    assert len(r["features"]["errors"]) == 1
    assert r["features"]["errors"][0]["index"] == 1


def test_too_many_features_is_a_top_level_error_not_a_crash():
    feats = [dict(type="hole", face="top", x=0, y=0, dia_mm=1, through=True)] * (
        features.MAX_FEATURES + 1
    )
    r = server.design_part("motor_plate", _motor_plate_params(), features=feats)
    assert "error" in r
    assert str(features.MAX_FEATURES) in r["error"]


def test_features_must_be_a_list():
    r = server.design_part(
        "motor_plate", _motor_plate_params(), features={"type": "hole"}
    )
    assert "error" in r


def test_tapped_hole_callout_adds_thread_callout_and_tap_drill_size():
    r = server.design_part(
        "motor_plate",
        _motor_plate_params(),
        features=[
            dict(
                type="hole",
                face="top",
                x=10,
                y=10,
                kind="tapped",
                callout="M4",
                depth_mm=2,
            )
        ],
    )
    assert r["check"]["ok"] is True
    applied = r["features"]["applied"][0]
    assert abs(applied["dia_mm"] - 3.3) < 0.01  # M4 tap-drill size
    shallow = [i for i in r["check"]["issues"] if i["code"] == "THREAD_SHALLOW"]
    assert shallow  # 2 mm blind depth on a Ø3.3 M4 tap is too shallow -- the checker caught it automatically


def test_clearance_callout_uses_standard_clearance_size():
    new_shape, applied, errors, extra = features.edit(
        cq.Workplane("XY").box(50, 50, 5, centered=(True, True, False)).val(),
        [
            dict(
                type="hole",
                face="top",
                x=0,
                y=0,
                kind="clearance",
                callout="M4",
                through=True,
            )
        ],
    )
    assert errors == []
    assert extra == []  # clearance callouts don't need a checker callout
    assert abs(applied[0]["dia_mm"] - 4.5) < 0.01


def test_counterbore_and_countersink():
    box = cq.Workplane("XY").box(100, 60, 10, centered=(True, True, False)).val()
    new_shape, applied, errors, extra = features.edit(
        box,
        [
            dict(
                type="hole",
                face="top",
                x=20,
                y=0,
                dia_mm=4.5,
                through=True,
                counterbore=dict(dia_mm=9, depth_mm=3),
            ),
            dict(
                type="hole",
                face="top",
                x=-20,
                y=0,
                dia_mm=4.5,
                through=True,
                countersink=dict(dia_mm=9, angle_deg=90),
            ),
        ],
    )
    assert errors == []
    assert len(applied) == 2
    assert new_shape.isValid()
    assert new_shape.Volume() < box.Volume()


@pytest.mark.parametrize(
    "pattern,expected_count",
    [
        (dict(kind="linear", count=4, pitch_mm=10), 4),
        (dict(kind="grid", count_x=2, count_y=3, pitch_x_mm=10, pitch_y_mm=8), 6),
        (dict(kind="bolt_circle", count=6, radius_mm=20), 6),
    ],
)
def test_hole_patterns(pattern, expected_count):
    box = cq.Workplane("XY").box(100, 100, 5, centered=(True, True, False)).val()
    new_shape, applied, errors, extra = features.edit(
        box,
        [
            dict(
                type="hole",
                face="top",
                x=0,
                y=0,
                dia_mm=3,
                through=True,
                pattern=pattern,
            )
        ],
    )
    assert errors == []
    assert applied[0]["count"] == expected_count
    assert len(find_holes(new_shape)) == expected_count


def test_pocket_through_is_a_rectangular_cutout():
    box = cq.Workplane("XY").box(100, 60, 5, centered=(True, True, False)).val()
    new_shape, applied, errors, extra = features.edit(
        box,
        [
            dict(
                type="pocket",
                face="top",
                x=0,
                y=0,
                w_mm=20,
                h_mm=10,
                corner_radius_mm=2,
                through=True,
            )
        ],
    )
    assert errors == []
    cutouts = find_cutouts(new_shape)
    assert len(cutouts) == 1
    assert {round(cutouts[0].width), round(cutouts[0].height)} == {20, 10}


def test_pocket_blind_does_not_go_through():
    box = cq.Workplane("XY").box(100, 60, 5, centered=(True, True, False)).val()
    new_shape, applied, errors, extra = features.edit(
        box, [dict(type="pocket", face="top", x=0, y=0, w_mm=20, h_mm=10, depth_mm=1.5)]
    )
    assert errors == []
    assert new_shape.Volume() == pytest.approx(box.Volume() - 20 * 10 * 1.5, rel=1e-3)
    assert not find_cutouts(new_shape)  # blind: no through-cutout


def test_every_face_cuts_a_through_hole_in_the_right_place():
    box = cq.Workplane("XY").box(40, 30, 10, centered=(True, True, False)).val()
    for face in ("top", "bottom", "front", "back", "left", "right"):
        new_shape, applied, errors, extra = features.edit(
            box, [dict(type="hole", face=face, x=0, y=0, dia_mm=4, through=True)]
        )
        assert errors == [], (face, errors)
        assert len(find_holes(new_shape)) == 1, face


def test_edit_with_no_features_returns_shape_unchanged():
    box = cq.Workplane("XY").box(40, 30, 10, centered=(True, True, False)).val()
    new_shape, applied, errors, extra = features.edit(box, None)
    assert applied == errors == extra == []
    assert new_shape.Volume() == pytest.approx(box.Volume())


def test_features_never_execute_a_string_as_code():
    """Every field is a plain number or an enumerated name; a code-like string in any field is just an
    invalid value, never evaluated."""
    box = cq.Workplane("XY").box(40, 30, 10, centered=(True, True, False)).val()
    new_shape, applied, errors, extra = features.edit(
        box,
        [
            dict(
                type="hole",
                face="top",
                x="__import__('os').system('true')",
                y=0,
                dia_mm=4,
                through=True,
            )
        ],
    )
    assert applied == []
    assert len(errors) == 1 and errors[0]["index"] == 0
    assert new_shape.Volume() == pytest.approx(box.Volume())


def test_features_on_a_sheet_template_reach_the_flat_dxf(tmp_path):
    import ezdxf

    feats = [{"type": "hole", "face": "top", "x": 30, "y": 0, "dia_mm": 10, "through": True}]
    r = server.design_part(template="sheet_flange_plate", features=feats, out_dir=str(tmp_path))
    assert r["features"]["errors"] == []
    circles = [e for e in ezdxf.readfile(r["files"]["flat_dxf"]).modelspace() if e.dxftype() == "CIRCLE"]
    assert len(circles) == 5

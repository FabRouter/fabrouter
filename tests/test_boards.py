"""pcb_enclosure board_id presets (Raspberry Pi 5/4B/Zero 2 W, see src/fabrouter/boards.json for sources)
and the matching pcb_enclosure_lid template. Each preset must build clean, land its bosses on the real
hole pattern, cut its connector(s) on the documented wall, and fit a lid with aligned screw holes; an
unknown board_id must error, and calls that predate board_id must be unaffected."""

from __future__ import annotations

import pytest

from fabrouter import checker, server
from fabrouter.drawing import find_cutouts, find_holes
from fabrouter.parts import pcb_enclosure as pe
from fabrouter.parts import pcb_enclosure_lid as lid

BOARD_IDS = sorted(pe.BOARDS)


@pytest.mark.parametrize("board_id", BOARD_IDS)
def test_known_board_builds_and_checks_clean(board_id):
    shape = pe.make(board_id=board_id).val()
    assert shape.isValid()
    report = checker.check(shape, "fdm", expects_hollow=True)
    assert report["ok"], report["issues"]


@pytest.mark.parametrize("board_id", BOARD_IDS)
def test_known_board_with_lid_builds_and_checks_clean(board_id):
    shape = pe.make(board_id=board_id, lid=1).val()
    assert shape.isValid()
    report = checker.check(shape, "fdm", expects_hollow=True)
    assert report["ok"], report["issues"]
    plate = lid.make(board_id=board_id).val()
    assert plate.isValid()
    plate_report = checker.check(plate, "fdm", expects_hollow=False)
    assert plate_report["ok"], plate_report["issues"]


def test_pi5_and_pi4b_bosses_land_on_the_real_hole_positions():
    # Raspberry Pi 5 / 4 B: 85 x 56 mm board, M2.5 holes (Ø2.7, pilot 2.1 self-tapping), 58 x 49 mm pitch,
    # 3.5 mm from one short edge (x = 3.5/61.5 relative to the board's own corner, i.e. -39/19 about the
    # 42.5 mm centre used here), centred across the 56 mm width (y = +-24.5). Verified against the official
    # mechanical drawing (see boards.json); same assertion as the hand-built call in
    # test_eval_fixes_r3_checks.test_pcb_enclosure_boss_offset_matches_a_raspberry_pi_hole_pattern.
    for board_id in (1, 2):
        shape = pe.make(board_id=board_id).val()
        pilots = [h for h in find_holes(shape) if abs(h.diameter - 2.1) < 0.1]
        xs = sorted({round(h.center[0], 1) for h in pilots})
        ys = sorted({round(h.center[1], 1) for h in pilots})
        assert xs == [-39.0, 19.0], board_id
        assert ys == [-24.5, 24.5], board_id


def test_pi_zero_2w_bosses_are_centred_at_its_real_pitch():
    # 65 x 30 mm board, 58 x 23 mm hole pitch, 3.5 mm inset on every side (a centred pattern, unlike Pi 4/5).
    shape = pe.make(board_id=3).val()
    pilots = [h for h in find_holes(shape) if abs(h.diameter - 2.1) < 0.1]
    xs = sorted({round(h.center[0], 1) for h in pilots})
    ys = sorted({round(h.center[1], 1) for h in pilots})
    assert xs == [-29.0, 29.0]
    assert ys == [-11.5, 11.5]


def test_pi5_and_pi4b_connectors_cut_on_the_documented_walls():
    for board_id in (1, 2):
        shape = pe.make(board_id=board_id).val()
        cutouts = find_cutouts(shape)
        axes = sorted(c.axis for c in cutouts)
        assert axes == ["X", "Y"], board_id
        x_cut = next(c for c in cutouts if c.axis == "X")
        y_cut = next(c for c in cutouts if c.axis == "Y")
        assert (
            x_cut.center[0] < 0
        )  # cutout_wall=1 is -X, the short edge nearest the 3.5 mm-inset holes
        assert y_cut.center[1] > 0  # cutout2_wall=2 is +Y


def test_pi_zero_2w_connector_cut_on_its_documented_wall():
    shape = pe.make(board_id=3).val()
    (cutout,) = find_cutouts(shape)
    assert cutout.axis == "Y"
    assert cutout.center[1] > 0


@pytest.mark.parametrize("board_id", BOARD_IDS)
def test_lid_fits_the_box(board_id):
    r = server.check_assembly(
        parts=[
            dict(
                name="box",
                template="pcb_enclosure",
                parameters={"board_id": board_id, "lid": 1},
            ),
            dict(
                name="lid",
                template="pcb_enclosure_lid",
                parameters={"board_id": board_id},
                placement={
                    "translate": [
                        0,
                        0,
                        pe.box_envelope(
                            {**pe.DEFAULTS, **pe.board_overrides(board_id)}
                        )[2],
                    ]
                },
            ),
        ]
    )
    assert "error" not in r, r
    assert r["ok"], r["issues"]
    codes = {i["code"] for i in r["issues"]}
    assert "COLLISION" not in codes
    assert "MISALIGNED_HOLES" not in codes
    assert "FLOATING_PART" not in codes


def test_lid_screw_holes_are_coaxial_with_the_box_bosses():
    from fabrouter import assembly

    board_id = 1
    box = pe.make(board_id=board_id, lid=1).val()
    plate = lid.make(board_id=board_id).val()
    h = pe.box_envelope({**pe.DEFAULTS, **pe.board_overrides(board_id)})[2]
    placed = assembly.place(plate, {"translate": [0, 0, h]})
    _, matched = assembly._hole_alignment("box", box, "lid", placed)
    assert len(matched) == 4
    for hole_a, hole_b, axis in matched:
        assert axis == "Z"
        assert hole_a.center[:2] == hole_b.center[:2]


def test_unknown_board_id_errors_listing_the_known_ids():
    with pytest.raises(ValueError) as exc:
        pe.make(board_id=99)
    msg = str(exc.value)
    assert "99" in msg
    for board_id in BOARD_IDS:
        assert str(board_id) in msg

    r = server.design_part("pcb_enclosure", parameters={"board_id": 99})
    assert "error" in r
    assert "99" in r["error"]


def test_old_calls_without_board_id_are_unaffected():
    # the exact call from before board_id existed (test_eval_fixes_r3_checks /
    # test_pcb_enclosure_fits_a_raspberry_pi_style_board) must still build the same way.
    old = pe.make(
        pcb_length=85,
        pcb_width=56,
        boss_spacing_x=58,
        boss_spacing_y=49,
        cutout_wall=2,
        cutout_offset=20,
        cutout_width=20,
        cutout_height=10,
    ).val()
    assert old.isValid()
    default = pe.make().val()
    assert default.isValid()
    report = checker.check(default, "fdm", expects_hollow=True)
    assert report["ok"]

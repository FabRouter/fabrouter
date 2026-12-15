"""Regressions for what the 2026-12-15 agent evaluation (round 2) found: drawing and RFQ output gaps across
design_part, build_part, plan_project and request_quotes. Reports: proof/agent_eval/r2/{hosted,students,
drone,electronics}/REPORT.md."""

import logging

import cadquery as cq
import pypdf
import pytest

from fabrouter import callouts, server
from fabrouter.drawing import DrawingInfo, boxes_overlap, find_slots, make_pdf

BOX = "import cadquery as cq\nresult = cq.Workplane().box(20, 20, 3)"


def _pdf_text(path) -> str:
    return "\n".join(pg.extract_text() for pg in pypdf.PdfReader(str(path)).pages)


# ---- 1. a thickness override must not leave a stale thickness in the material string -----------------


def test_design_part_relabels_material_for_a_thickness_override(tmp_path):
    r = server.design_part(
        "sheet_flange_plate",
        {"thickness": 4, "bend_radius": 4, "flange": 40},
        out_dir=str(tmp_path),
    )
    assert (
        r["material"] == "Mild steel CRCA 4 mm"
        and r["meta"]["material"] == "Mild steel CRCA 4 mm"
    )
    assert "Mild steel CRCA 4 mm" in r["summary"]
    text = _pdf_text(r["files"]["drawing_pdf"])
    assert "Mild steel CRCA 4 mm" in text and "CRCA 2 mm" not in text


def test_plan_project_relabels_material_for_a_thickness_override(tmp_path):
    p = server.plan_project(
        [
            dict(
                name="plate",
                template="sheet_flange_plate",
                parameters={"thickness": 4, "bend_radius": 4, "flange": 40},
            )
        ],
        "IN",
        out_dir=str(tmp_path),
    )
    assert p["parts"][0]["material"] == "Mild steel CRCA 4 mm"


def test_default_thickness_keeps_the_template_material_unchanged(tmp_path):
    r = server.design_part("motor_plate", out_dir=str(tmp_path))
    assert r["material"] == "Aluminium 5052 3 mm"


# ---- 2. the RFQ sheet must state the delivery city, not just the country ------------------------------


def test_rfq_sheet_states_delivery_city(tmp_path):
    r = server.request_quotes(
        [dict(name="spacer", template="standoff", quantity=5)],
        "IN",
        city="Hyderabad",
        out_dir=str(tmp_path),
    )
    rfq = open(r["files"]["rfq_sheet"]).read()
    assert "Delivery to: Hyderabad, IN" in rfq


def test_rfq_sheet_without_a_city_is_unchanged(tmp_path):
    r = server.request_quotes(
        [dict(name="spacer", template="standoff", quantity=5)],
        "IN",
        out_dir=str(tmp_path),
    )
    rfq = open(r["files"]["rfq_sheet"]).read()
    assert "Delivery to: IN" in rfq and "Delivery to: , IN" not in rfq


# ---- 3. a part priced without a stated material must show what it was actually priced as ---------------


def test_rfq_shows_the_assumed_fdm_material_instead_of_unspecified(tmp_path):
    p = server.plan_project(
        [dict(name="bracket", code=BOX, material_class="plastic", quantity=2)],
        "IN",
        out_dir=str(tmp_path),
    )
    assert p["parts"][0]["material"] == "PETG (assumed)"
    r = server.request_quotes(
        [dict(name="bracket", code=BOX, material_class="plastic", quantity=2)],
        "IN",
        out_dir=str(tmp_path / "rfq"),
    )
    rfq = open(r["files"]["rfq_sheet"]).read()
    assert "| bracket | 2 | fdm | PETG (assumed) |" in rfq
    assert "unspecified" not in rfq


def test_a_given_material_is_not_relabelled_as_assumed(tmp_path):
    p = server.plan_project(
        [dict(name="bracket", code=BOX, material="aluminium 6061", quantity=2)],
        "IN",
        out_dir=str(tmp_path),
    )
    assert p["parts"][0]["material"] == "aluminium 6061"


# ---- 4. a per-part finish must reach the drawing title block and the RFQ sheet, from every path ---------


def test_build_part_finish_reaches_the_drawing(tmp_path):
    r = server.build_part(
        BOX,
        name="spacer",
        material="aluminium 6061",
        finish="powder coat RAL 9005",
        out_dir=str(tmp_path),
    )
    assert "powder coat RAL 9005" in _pdf_text(r["files"]["drawing_pdf"])


def test_build_part_defaults_finish_to_a_dash(tmp_path):
    r = server.build_part(
        BOX, name="spacer2", material="aluminium 6061", out_dir=str(tmp_path)
    )
    text = _pdf_text(r["files"]["drawing_pdf"])
    assert "FINISH" in text  # still renders a title block; just no finish was asked for


def test_plan_project_and_request_quotes_carry_finish_to_drawing_and_rfq(tmp_path):
    spec = dict(
        name="bracket",
        code=BOX,
        material="aluminium 6061",
        finish="anodise black",
        quantity=2,
    )
    p = server.plan_project([spec], "IN", out_dir=str(tmp_path / "plan"))
    assert p["parts"][0]["finish"] == "anodise black"
    pdf = next(v for v in p["parts"][0]["files"].values() if str(v).endswith(".pdf"))
    assert "anodise black" in _pdf_text(pdf)

    r = server.request_quotes([spec], "IN", out_dir=str(tmp_path / "rfq"))
    rfq = open(r["files"]["rfq_sheet"]).read()
    assert "| anodise black |" in rfq
    assert "not priced" in rfq.lower()


def test_template_finish_still_flows_through_plan_project_unasked(tmp_path):
    """A template part that gets no explicit `finish` in the spec should still show ITS OWN finish
    (e.g. l_bracket's anodise), not a blank "-"."""
    p = server.plan_project(
        [dict(name="angle", template="l_bracket", quantity=1)],
        "IN",
        out_dir=str(tmp_path),
    )
    assert p["parts"][0]["finish"] == "Type II anodise, clear"


# ---- 5. slots (non-round holes) must appear on the drawing, dimensioned -------------------------------


def _plate_with_slot() -> cq.Shape:
    return (
        cq.Workplane("XY")
        .box(60, 30, 3)
        .cut(cq.Workplane("XY").workplane(offset=-5).slot2D(22, 4, 0).extrude(10))
        .val()
    )


def test_find_slots_sees_a_strap_slot_that_find_holes_cannot():
    from fabrouter.drawing import find_holes

    plate = _plate_with_slot()
    assert find_holes(plate) == []
    (slot,) = find_slots(plate)
    assert slot.width == 4.0 and slot.length == 22.0 and slot.thru is True


def test_slot_table_is_drawn_and_dimensioned(tmp_path):
    plate = _plate_with_slot()
    s = make_pdf(plate, str(tmp_path / "p.pdf"), DrawingInfo("p"))
    assert s["slots"] == 1
    text = _pdf_text(tmp_path / "p.pdf")
    assert "SLOT TABLE" in text and "4 x 22" in text
    L = s["layout"]
    for n1, b1 in L.items():
        for n2, b2 in L.items():
            if n1 != n2 and n1 != "border" and n2 != "border":
                assert not boxes_overlap(b1, b2), f"{n1} overlaps {n2}"


def test_templates_without_slots_render_no_slot_table(tmp_path):
    """Guards the find_slots integration against false positives (a filleted corner hole is not a slot)
    and against the make_pdf local-variable collision that caused one (`slots` is also used for the
    continuation-page column layout)."""
    for name in ("motor_plate", "shelf_bracket", "l_bracket"):
        m = server.TEMPLATES[name]
        s = make_pdf(m.make().val(), str(tmp_path / f"{name}.pdf"), DrawingInfo(name))
        assert s["slots"] == 0, name
        assert "SLOT TABLE" not in _pdf_text(tmp_path / f"{name}.pdf")


# ---- 6. a bend's flange length belongs on the drawing and the RFQ, next to its angle and radius ---------


def test_bend_note_states_flange_length():
    from fabrouter.drawing import sheet_summary

    shape = server.TEMPLATES["sheet_flange_plate"].make().val()
    info = sheet_summary(shape, 2.0)
    assert info["bends"][0]["flange_length_mm"] == pytest.approx(16.0, abs=0.1)


# ---- 7. a part's own name (case included) must survive into file names and the RFQ --------------------


def test_part_name_case_is_preserved_not_lowercased(tmp_path):
    assert server._safe_name("battery_tray_4S5000") == "battery_tray_4S5000"
    p = server.plan_project(
        [dict(name="battery_tray_4S5000", code=BOX, quantity=1)],
        "IN",
        out_dir=str(tmp_path),
    )
    assert p["parts"][0]["name"] == "battery_tray_4S5000"
    assert any("battery_tray_4S5000" in str(v) for v in p["parts"][0]["files"].values())


# ---- 8. a geometric (GD&T) callout is a zone, not a +/- tolerance ---------------------------------------


def test_flatness_callout_has_no_plus_minus():
    notes = callouts.drawing_notes(
        [{"feature": "contact face flatness 0.05", "tolerance_mm": 0.05}]
    )
    assert notes == ["CRITICAL: CONTACT FACE FLATNESS 0.05"]
    assert "±" not in notes[0]


def test_flatness_without_an_embedded_number_still_gets_one_and_no_sign():
    notes = callouts.drawing_notes([{"feature": "flatness", "tolerance_mm": 0.05}])
    assert notes == ["CRITICAL: FLATNESS 0.05"]


def test_a_plain_dimensional_tolerance_still_uses_plus_minus():
    notes = callouts.drawing_notes(
        [{"feature": "pocket depth 1.0", "tolerance_mm": 0.05}]
    )
    assert notes == ["CRITICAL: POCKET DEPTH 1.0 ±0.05"]


# ---- 9. ezdxf must not spam INFO logs onto stdout (it corrupts the MCP stdio JSON-RPC stream) -----------


def test_ezdxf_logger_is_pinned_to_warning_and_detached_from_root():
    log = logging.getLogger("ezdxf")
    assert log.getEffectiveLevel() >= logging.WARNING
    assert log.propagate is False
    assert any(isinstance(h, logging.StreamHandler) for h in log.handlers)


def test_a_dxf_producing_build_leaves_stdout_and_stderr_quiet(tmp_path, capsys):
    server.design_part("sheet_flange_plate", out_dir=str(tmp_path))
    captured = capsys.readouterr()
    assert "INFO" not in captured.out and "INFO" not in captured.err

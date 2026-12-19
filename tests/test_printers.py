"""check_part with a home printer: build volume and nozzle instead of a print service's limits."""

from __future__ import annotations

import cadquery as cq
import pytest

from fabrouter import checker, printers, server


def codes(report: dict) -> dict:
    return {i["code"]: i for i in report["issues"]}


def a1() -> dict:
    prn, err = printers.resolve({"name": "test printer", "bed_x_mm": 180, "bed_y_mm": 180, "height_mm": 180})
    assert err is None
    return prn


def test_resolve_numbers_and_defaults():
    prn = a1()
    assert prn["build_volume_mm"] == [180.0, 180.0, 180.0]
    assert prn["nozzle_mm"] == printers.DEFAULT_NOZZLE_MM
    assert prn["source"] == "given by the caller"


@pytest.mark.parametrize("bad, word", [
    ("no such printer 9000", "unknown printer"),
    ({"bed_x_mm": 200, "bed_y_mm": 200}, "height_mm"),
    ({"bed_x_mm": 200, "bed_y_mm": 200, "height_mm": 200, "nozzle_mm": 5}, "out of range"),
    (42, "printer must be"),
])
def test_resolve_errors_have_a_fix(bad, word):
    prn, err = printers.resolve(bad)
    assert prn is None and word in err["error"] and err["fix"]


def test_every_listed_printer_resolves_by_name_and_has_a_source():
    for name in printers.names():
        prn, err = printers.resolve(name.upper().replace(" ", "-"))
        assert err is None, name
        assert prn["name"] == name and len(prn["build_volume_mm"]) == 3 and 0.1 <= prn["nozzle_mm"] <= 1.0
        assert prn["source"].startswith("https://")


def test_wall_judged_against_the_nozzle_not_the_service_minimum():
    # a 0.9 mm wall: a print service's FDM minimum (1.2 mm warn, 0.8 mm error) warns; for a
    # 0.4 mm nozzle it is two lines wide and fine
    shell = cq.Workplane().box(40, 40, 20).faces(">Z").shell(-0.9).val()
    assert "THIN_WALL" in codes(checker.check(shell, "fdm"))
    home = checker.check(shell, "fdm", printer=a1())
    assert "THIN_WALL" not in codes(home)
    assert home["facts"]["printer"]["nozzle_mm"] == 0.4


def test_wall_under_two_nozzle_widths_warns_and_under_one_fails():
    shell = cq.Workplane().box(40, 40, 20).faces(">Z").shell(-0.6).val()
    warn = codes(checker.check(shell, "fdm", printer=a1()))["THIN_WALL"]
    assert warn["severity"] == "warning" and "0.4 mm nozzle needs >= 0.8 mm" in warn["message"]
    big_nozzle = dict(a1(), nozzle_mm=0.8)
    fail = codes(checker.check(shell, "fdm", printer=big_nozzle))["THIN_WALL"]
    assert fail["severity"] == "error" and "smaller nozzle" in fail["fix"]


def test_size_judged_against_the_printer_in_any_flat_orientation():
    bar = cq.Workplane().box(20, 170, 175).val()  # fits 180^3 standing or lying
    assert "TOO_BIG" not in codes(checker.check(bar, "fdm", printer=a1()))
    long_bar = cq.Workplane().box(200, 20, 20).val()  # fits a print service, not a 180 mm printer
    assert "TOO_BIG" not in codes(checker.check(long_bar, "fdm"))
    big = codes(checker.check(long_bar, "fdm", printer=a1()))["TOO_BIG"]
    assert "test printer" in big["message"] and "diagonally" in big["fix"]
    huge = cq.Workplane().box(300, 20, 20).val()  # over the service envelope, but the printer is the question
    report = checker.check(huge, "fdm", printer=dict(a1(), build_volume_mm=[350.0, 350.0, 350.0]))
    assert "TOO_BIG" not in codes(report)


def test_printer_is_ignored_by_the_checker_for_other_processes():
    shell = cq.Workplane().box(40, 40, 20).faces(">Z").shell(-0.9).val()
    report = checker.check(shell, "sls_mjf", printer=a1())
    assert "printer" not in report["facts"]


def test_check_part_tool_takes_a_printer(tmp_path):
    step = tmp_path / "bar.step"
    cq.exporters.export(cq.Workplane().box(200, 20, 20), str(step))
    out = server.check_part(process="fdm", step_path=str(step),
                            printer={"bed_x_mm": 180, "bed_y_mm": 180, "height_mm": 180, "nozzle_mm": 0.4})
    assert not out["ok"] and "TOO_BIG" in codes(out)
    err = server.check_part(process="cnc_milling", step_path=str(step), printer={"bed_x_mm": 180,
                            "bed_y_mm": 180, "height_mm": 180})
    assert "only applies to process fdm" in err["error"]
    assert "unknown printer" in server.check_part(process="fdm", step_path=str(step), printer="nope")["error"]


def test_start_here_lists_printers_and_home_printing():
    out = server.start_here()
    assert out["printers"] == printers.names()
    assert "the user prints at home" in out["start_with"]

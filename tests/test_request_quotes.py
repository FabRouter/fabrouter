"""request_quotes builds a quote pack and drafted messages, and never sends anything."""
import zipfile

from fabrouter import server


def test_quote_pack_for_a_two_process_order(tmp_path):
    r = server.request_quotes([dict(name="bracket", template="sheet_flange_plate", quantity=10, material="steel"),
                               dict(name="spacer", template="standoff", quantity=20, material="aluminium")],
                              "IN", city="Hyderabad", deadline="by 15 Jan", out_dir=str(tmp_path))
    assert r["ready"] and r["sent"] is False and "Nothing has been sent" in r["summary"]
    names = zipfile.ZipFile(r["files"]["rfq_zip"]).namelist()
    assert "RFQ.md" in names and "bracket/bracket.step" in names and "spacer/spacer.pdf" in names
    assert "8 x 8 x 12" in open(r["files"]["rfq_sheet"]).read()  # exact sizes, not tessellation-padded
    first = r["makers"][0]
    assert first["city"] == "Hyderabad" and set(first["parts"]) == {"bracket", "spacer"}
    assert first["url"].startswith("https://") and "by 15 Jan" in first["message"]


def test_blocked_order_is_not_packed(tmp_path):
    r = server.request_quotes([dict(name="bad", code="raise SystemExit(1)", quantity=1),
                               dict(name="ok", template="standoff", quantity=1)], "US", out_dir=str(tmp_path))
    assert r["ready"] is False and r["blocking"] and "files" not in r


def test_bad_arguments(tmp_path):
    parts = [dict(template="standoff")]
    assert "error" in server.request_quotes(parts, "IN", max_makers=0, out_dir=str(tmp_path))
    assert "error" in server.request_quotes(parts, "IN", note="x" * 700, out_dir=str(tmp_path))
    assert "error" in server.request_quotes(parts, "India", out_dir=str(tmp_path))


def test_rfq_sheet_states_sheet_thickness_and_bends(tmp_path):
    r = server.request_quotes([dict(name="bracket", template="sheet_flange_plate"),
                               dict(name="angle", template="l_bracket")], "IN", out_dir=str(tmp_path))
    rfq = open(r["files"]["rfq_sheet"]).read()
    assert "| Thickness (mm) | Finish |" in rfq
    assert "| bracket | 1 | laser_cut_bend | Mild steel CRCA 2 mm | 2 (1 x 90° bend, inside R2, flange 16) |" in rfq
    assert "| angle | 1 | cnc_milling | Al 6061-T6 | - |" in rfq


def test_unverified_maker_claims_are_not_made():
    inspray = next(m for m in server.MAKERS["makers"] if m["name"] == "Inspray Systems")
    assert "GST-registered" not in inspray["notes"] and "not verified" in inspray["notes"]

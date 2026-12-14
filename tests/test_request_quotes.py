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

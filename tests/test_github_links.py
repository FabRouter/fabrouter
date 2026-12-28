"""Opening a part from a public GitHub link: for agents (step_url) and in the web app."""

from __future__ import annotations

import json
import pathlib
import shutil
import subprocess
import urllib.error

import cadquery as cq
import pytest

from fabrouter import github, server

HTML = pathlib.Path(server.__file__).with_name("web") / "app.html"
NODE = shutil.which("node")
LINK = "https://github.com/acme/arm/blob/main/cad/Main%20plate%20(v2).step"


@pytest.fixture
def step(tmp_path) -> bytes:
    p = tmp_path / "plate.step"
    cq.exporters.export(cq.Workplane().box(60, 40, 3).faces(">Z").workplane().hole(5.5), str(p))
    return p.read_bytes()


@pytest.fixture
def served(monkeypatch):
    """GitHub, without the network: {address: bytes or status}. Records every address asked for."""
    files: dict[str, bytes | int] = {}
    asked: list[str] = []

    def get(url: str, limit: int) -> bytes:
        asked.append(url)
        got = files.get(url, 404)
        if isinstance(got, int):
            raise urllib.error.HTTPError(url, got, "no", None, None)  # type: ignore[arg-type]
        return got[:limit + 1]

    monkeypatch.setattr(github, "_get", get)
    monkeypatch.setenv("FABROUTER_DEMAND_LOG", "off")
    return files, asked


RAW = "https://raw.githubusercontent.com/acme/arm/main/cad/Main%20plate%20%28v2%29.step"


@pytest.mark.parametrize("link", [
    LINK,
    LINK + "?raw=true#L1",
    "https://www.github.com/acme/arm/raw/main/cad/Main plate (v2).step",
    "https://raw.githubusercontent.com/acme/arm/main/cad/Main%20plate%20(v2).step",
])
def test_every_form_of_a_file_link_reads_the_same_file(served, step, link, tmp_path):
    files, asked = served
    files[RAW] = step
    r = server.check_part("cnc_milling", step_url=link)
    assert r["ok"] is True and asked == [RAW]
    assert server.check_part("cnc_milling", step_path=link)["ok"] is True  # agents mix the two up


def test_a_project_and_a_comparison_take_github_links(served, step, tmp_path):
    files, _ = served
    files[RAW] = files[RAW.replace("/main/", "/v1/")] = step
    plan = server.plan_project([{"name": "plate", "quantity": 4, "step_url": LINK}], country="DE", out_dir=str(tmp_path))
    assert plan["parts"][0]["status"] == "ok" and plan["estimated_cost"]["currency"] == "EUR"
    r = server.compare_versions(before_step_url=LINK.replace("/main/", "/v1/"), after_step_url=LINK, out_dir=str(tmp_path))
    assert "error" not in r


def test_an_assembly_keeps_its_part_names(served, tmp_path):
    files, _ = served
    a = cq.Assembly()
    a.add(cq.Workplane().box(10, 10, 10), name="base_block")
    a.add(cq.Workplane().box(5, 5, 30), name="post", loc=cq.Location(cq.Vector(0, 0, 40)))
    a.export(str(tmp_path / "a.step"))
    files[RAW] = (tmp_path / "a.step").read_bytes()
    r = server.split_assembly(step_url=LINK, out_dir=str(tmp_path / "out"))
    assert {p["name"] for p in r["parts"]} == {"base_block", "post"}


def test_git_lfs_files_are_followed(served, step):
    files, asked = served
    files[RAW] = b"version https://git-lfs.github.com/spec/v1\noid sha256:0\nsize 9\n"
    files[RAW.replace("raw.githubusercontent.com", "media.githubusercontent.com/media")] = step
    assert server.check_part("cnc_milling", step_url=LINK)["ok"] is True and len(asked) == 2


@pytest.mark.parametrize("link", [
    "https://github.com/acme/arm",
    "https://github.com/acme/arm/tree/main/cad",
    "https://github.com/acme/arm/blob/main",
    "https://github.com/acme/arm/blob/main/../../../x/y/main/part.step",
    "https://github.com/acme/arm/blob/main/a%2F..%2Fpart.step",
    "https://github.com/acme/arm/blob/main/part%0a.step",
    "https://github.com/-bad/arm/blob/main/part.step",
    "https://github.com/acme/arm/blob/main/part.sldprt",
    "https://github.com/acme/arm/issues/12",
])
def test_other_github_links_say_what_to_pass_and_fetch_nothing(served, link):
    r = server.check_part("cnc_milling", step_url=link)
    assert "error" in r and r["fix"] and served[1] == []


@pytest.mark.parametrize("link", [
    "https://github.com.evil.example/acme/arm/blob/main/part.step",
    "https://evil.example/github.com/acme/arm/blob/main/part.step",
    "https://github.com@evil.example/acme/arm/blob/main/part.step",
    "http://169.254.169.254/latest/meta-data/part.step",
    "file:///etc/passwd",
])
def test_no_other_address_is_ever_fetched(served, link):
    assert not github.is_github(link)
    assert "error" in server.check_part("cnc_milling", step_url=link) and served[1] == []


def test_redirects_are_refused():
    assert github._NoRedirect().redirect_request(None, None, 302, "", {}, "http://169.254.169.254/") is None


def test_missing_and_oversized_files_have_a_fix(served, monkeypatch):
    r = server.check_part("cnc_milling", step_url=LINK)
    assert "no such public file" in r["error"] and "private" in r["fix"]
    served[0][RAW] = b"x" * 2000
    monkeypatch.setattr(server, "MAX_STEP_BYTES", 1000)
    assert "limit" in server.check_part("cnc_milling", step_url=LINK)["error"]


# ---- the web app: its own link code, run with node so the test can't drift from the page

def _js(start: str, end: str, call: str) -> object:
    html = HTML.read_text(encoding="utf-8")
    block = html[html.index(start):html.index(end)]
    r = subprocess.run([NODE, "-e", f"{block}\nconsole.log(JSON.stringify({call}));"], capture_output=True, text=True,
                       timeout=30, check=True)
    return json.loads(r.stdout)


needs_node = pytest.mark.skipif(not NODE, reason="node is needed to run the page's own code")


@needs_node
def test_the_page_reads_the_links_people_copy():
    cases = {
        "https://github.com/acme/arm": ["HEAD", ""],
        "github.com/acme/arm.git": ["HEAD", ""],
        "acme/arm": ["HEAD", ""],
        "https://github.com/acme/arm/issues/12": ["HEAD", ""],
        "https://github.com/acme/arm/tree/dev/cad": ["dev", "cad"],
        LINK: ["main", "cad/Main plate (v2).step"],
        "https://raw.githubusercontent.com/acme/arm/refs/heads/main/cad/a.step": ["main", "cad/a.step"],
        "https://github.com/acme/arm/blob/main/a.step?raw=true": ["main", "a.step"],
        "https://example.com/acme/arm": None,
        "https://github.com/acme/arm/blob/main/../../x.step": None,
        "javascript:alert(1)": None,
        "https://github.com/acme/%zz": None,
        "": None,
    }
    got = _js("  function ghParse(", "  // end of the GitHub link code", f"{json.dumps(list(cases))}.map(ghParse)")
    assert {k: g and [g["ref"], g["path"]] for k, g in zip(cases, got, strict=True)} == cases
    assert all(g is None or (g["owner"], g["repo"]) == ("acme", "arm") for g in got)


@needs_node
def test_a_project_lists_each_part_once():
    # an STL next to the STEP of the same part is a copy; an STL on its own is a part
    files = [{"path": f} for f in ("cad/Arm Left.STEP", "stl/arm_left.stl", "stl/knob.STL", "print/plate.3mf", "a.sldprt",
                                   "README.md")]
    got = _js("  function ghParse(", "  // end of the GitHub link code", f"ghParts({json.dumps(files)})")
    assert [f["path"] for f in got] == ["cad/Arm Left.STEP", "stl/knob.STL", "print/plate.3mf"]


@needs_node
def test_an_stl_link_opens_as_a_file():
    call = "ghLink(ghParse('https://github.com/acme/arm/blob/main/stl/knob.STL'))"
    assert _js("  function ghParse(", "  // end of the GitHub link code", call) == "#github/acme/arm/blob/main/stl/knob.STL"


@needs_node
def test_the_readme_button_opens_the_same_part():
    # through Markdown and back: the address in the button leads to the part it was made for
    code = _js("  function ghParse(", "  // end of the GitHub link code", f"readmeCode(ghParse({json.dumps(LINK)}))")
    address = str(code).rsplit("](", 1)[1].removesuffix(")")
    assert address.startswith("https://fabrouter.vbottechnologies.com/app?ref=readme#github/acme/arm/blob/main/")
    assert not set(address) & set(" ()<>\"'")
    again = _js("  function ghParse(", "  // end of the GitHub link code",
                f"ghParse('https://github.com/' + {json.dumps(address.split('#github/')[1])})")
    assert again == {"owner": "acme", "repo": "arm", "ref": "main", "path": "cad/Main plate (v2).step"}


@needs_node
@pytest.mark.parametrize(("zone", "language", "country"), [
    ("Asia/Kolkata", "en-US", "IN"), ("Europe/Berlin", "de-DE", "DE"), ("America/New_York", "en-US", "US"),
    ("America/Toronto", "en-US", "CA"), ("Australia/Perth", "en-GB", "AU"), ("Europe/Vienna", "de-AT", "US"),
    ("", "", "US"),
])
def test_the_country_starts_on_the_visitors_own(zone, language, country):
    call = f"homeCountry({json.dumps(zone)}, {json.dumps(language)})"
    assert _js("  function homeCountry(", "  // end of homeCountry", call) == country


def test_github_opens_are_counted_without_the_link():
    line = server._hit_line({"kind": "build", "src": "github", "ok": True, "ref": "readme", "path": "acme/arm"})
    assert line == {"event": "web", "kind": "build", "src": "github", "ref": "readme", "ok": True}

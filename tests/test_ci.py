"""`fabrouter ci`: what a change did to the parts in a repository, and the GitHub Action around it."""

import json
import os
import pathlib
import re
import shutil
import subprocess

import cadquery as cq
import pytest
from fabrouter import ci, cli

ROOT = pathlib.Path(__file__).resolve().parents[1]


def _plate(path: pathlib.Path, dia: float = 6.0) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    cq.exporters.export(cq.Workplane().box(60, 40, 10).faces(">Z").workplane().hole(dia), str(path))


def _tray(path: pathlib.Path, wall: float) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    cq.exporters.export(cq.Workplane().box(60, 40, 30).faces(">Z").shell(-wall), str(path))


def _project(folder: pathlib.Path, parts: list[dict], **kw) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "build.fabrouter.json").write_text(json.dumps(dict(fabrouter=1, country="IN", parts=parts) | kw))


def _run(tmp_path: pathlib.Path, *extra: str, base: bool = True) -> tuple[int, str, dict]:
    out = tmp_path / "out"
    code = ci.main(["--root", str(tmp_path / "new"), *(["--base", str(tmp_path / "old")] if base else []),
                    "--out", str(out), *extra])
    return code, (out / "report.md").read_text(), json.loads((out / "summary.json").read_text())


@pytest.fixture
def repo(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> pathlib.Path:
    monkeypatch.setenv("FABROUTER_DEMAND_LOG", "off")  # so that the value the command sets is undone after the test
    monkeypatch.delenv("FABROUTER_DEMAND_LOG")
    monkeypatch.chdir(tmp_path)
    for side in ("old", "new"):
        (tmp_path / side).mkdir()
    return tmp_path


def test_a_change_that_breaks_a_part_is_reported(repo: pathlib.Path) -> None:
    for side, wall in (("old", 2.0), ("new", 0.4)):
        _tray(repo / side / "cad/tray.step", wall)
        _project(repo / side, [dict(name="tray", step_path="cad/tray.step", process="fdm", quantity=5),
                               dict(name="spacer", template="standoff")])
    code, text, n = _run(repo, "--fail-on", "new")
    assert code == 1 and n == dict(parts=2, changed=1, failing=1, new_failures=1)
    assert text.startswith(ci.MARKER) and "1 part changed, 1 can't be made as drawn" in text
    assert "It could before" in text and "Fix before ordering" in text and "*Fix:*" in text
    assert "1 other part did not change" in text and "Whole order: ₹" in text and "(before: ₹" in text
    assert "| spacer |" not in text  # unchanged parts stay out of the table
    assert list((repo / "out").rglob("tray_changes.png"))
    assert not list(repo.rglob("demand.jsonl"))  # also the current folder: no log left in a repository


def test_a_fix_is_reported_and_passes(repo: pathlib.Path) -> None:
    for side, wall in (("old", 0.4), ("new", 2.0)):
        _tray(repo / side / "tray.step", wall)
        _project(repo / side, [dict(name="tray", step_path="tray.step", process="fdm")])
    code, text, n = _run(repo, "--fail-on", "new")
    assert code == 0 and n["failing"] == 0
    assert "Fixed by this change" in text and "all can be made" in text


def test_an_old_failure_is_not_a_new_one(repo: pathlib.Path) -> None:
    for side, qty in (("old", 1), ("new", 9)):
        _tray(repo / side / "tray.step", 0.4)
        shutil.copy(repo / "old/tray.step", repo / side / "tray.step") if side == "new" else None
        _project(repo / side, [dict(name="tray", step_path="tray.step", process="fdm", quantity=qty)])
    code, text, n = _run(repo, "--fail-on", "new")
    assert code == 0 and (n["changed"], n["failing"], n["new_failures"]) == (1, 1, 0)
    assert "quantity 1 → 9" in text
    assert _run(repo, "--fail-on", "any")[0] == 1


def test_added_removed_and_broken_parts(repo: pathlib.Path) -> None:
    _project(repo / "old", [dict(name="gone", template="standoff"), dict(name="plate", template="motor_plate")])
    _project(repo / "new", [dict(name="fresh", template="standoff"), dict(name="plate", template="no_such")])
    code, text, n = _run(repo)
    assert code == 0 and n == dict(parts=2, changed=3, failing=1, new_failures=1)
    assert re.search(r"\| fresh \|.*new part", text) and re.search(r"\| gone \| Removed", text)
    assert "**Could not be built**" in text and "unknown template" in text


def test_changed_settings_are_named(repo: pathlib.Path) -> None:
    for side, t in (("old", 3), ("new", 4)):
        params = dict(thickness=t) | ({"mount_hole_inset": 6.25} if side == "new" else {})
        _project(repo / side, [dict(name="ok", template="motor_plate", parameters=params),
                               dict(name="bad", template="motor_plate", parameters=dict(thickness=t))])
    _, text, n = _run(repo)
    assert n["new_failures"] == 1
    assert re.search(r"\| ok \| Yes.*thickness 3 → 4; mount\\_hole\\_inset default → 6.25", text)
    assert re.search(r"\| bad \| \*\*Could not be built\*\*\. It could before.*thickness 3 → 4 \|", text)


def test_step_files_need_no_project(repo: pathlib.Path) -> None:
    for side, dia in (("old", 6.0), ("new", 8.0)):
        _plate(repo / side / "bracket.STEP", dia)
    _plate(repo / "old/same.step")
    shutil.copy(repo / "old/same.step", repo / "new/same.step")
    code, text, n = _run(repo, "--country", "DE", "--quantity", "10", "--material", "aluminium 6061")
    assert code == 0 and n["changed"] == 1
    assert "1 hole resized" in text and "€" in text and "for 10" in text and "same.step" not in text


def test_a_step_file_in_a_project_is_checked_once(repo: pathlib.Path) -> None:
    for side, dia in (("old", 6.0), ("new", 8.0)):
        _plate(repo / side / "cad/a.step", dia)
        _project(repo / side, [dict(name="a", step_path="cad/a.step")])
    _, text, n = _run(repo)
    assert n["changed"] == 1 and "STEP files" not in text


def test_nothing_changed(repo: pathlib.Path) -> None:
    for side in ("old", "new"):
        _project(repo / side, [dict(name="a", template="standoff")])
    code, text, n = _run(repo)
    assert code == 0 and n["changed"] == 0 and "0 parts changed" in text and "| a |" not in text and "\n1 part did not change" in text


def test_without_a_base_everything_is_listed(repo: pathlib.Path) -> None:
    _project(repo / "new", [dict(name="a", template="standoff")])
    code, text, n = _run(repo, base=False)
    assert code == 0 and n["parts"] == 1 and "1 part checked" in text and "| a |" in text
    assert "What changed" not in text


def test_a_broken_project_file_is_said_and_fails(repo: pathlib.Path) -> None:
    (repo / "new/build.fabrouter.json").write_text("{not json")
    code, text, n = _run(repo, "--fail-on", "new")
    assert code == 1 and n["failing"] == 1 and "not valid JSON" in text


def test_git_lfs_pointer_says_how_to_fix_it(repo: pathlib.Path) -> None:
    (repo / "new/part.step").write_bytes(ci.LFS_POINTER + b"/spec/v1\noid sha256:0\nsize 1\n")
    _, text, _ = _run(repo)
    assert "Git LFS pointer" in text and "lfs: true" in text


def test_names_cannot_put_markup_or_mentions_in_the_comment(repo: pathlib.Path) -> None:
    _project(repo / "new", [dict(name="x", template="@someone <img src=x> [a](http://evil.example) | `b`")])
    _, text, _ = _run(repo)
    assert "@someone" not in text and "<img" not in text and "[a](" not in text and "http://evil" not in text


def test_long_reports_fit_in_a_comment() -> None:
    row = dict(name="p", quantity=1, status="error", error="x" * 399, process=None, check=None, estimate=None)
    groups = [ci.Group("f" * 200, [ci.Part("p" * 120, None, row, True) for _ in range(40)], compared=True)
              for _ in range(30)]
    text = ci.markdown(groups)
    assert len(text) < 65_536


def test_the_command_and_bad_options(repo: pathlib.Path) -> None:
    with pytest.raises(SystemExit) as e:
        cli.main(["ci", "--root", str(repo / "new"), "--out", str(repo / "out")])
    assert e.value.code == 0 and "no parts changed" in (repo / "out/report.md").read_text()
    for bad in (["--process", "magic"], ["--country", "Germany"], ["--quantity", "0"], ["--base", "/no/such"]):
        with pytest.raises(SystemExit) as e:
            ci.main(["--root", str(repo / "new"), "--out", str(repo / "out"), *bad])
        assert e.value.code == 2


# ---------- the action's scripts ----------
def _git(folder: pathlib.Path, *args: str) -> str:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false",
                           *args], cwd=folder, env=env, check=True, capture_output=True, text=True).stdout.strip()


def test_the_action_compares_with_the_merge_commits_base(tmp_path: pathlib.Path) -> None:
    """In a shallow checkout like actions/checkout makes, after the base branch moved on by itself."""
    origin = tmp_path / "origin"
    origin.mkdir()
    _git(origin, "init", "-q", "-b", "main")
    _git(origin, "config", "uploadpack.allowAnySHA1InWant", "true")

    def commit(folder: str, text: str) -> str:
        (origin / folder).mkdir(exist_ok=True)
        (origin / folder / "f.txt").write_text(text)
        _git(origin, "add", ".")
        _git(origin, "commit", "-qm", text)
        return _git(origin, "rev-parse", "HEAD")

    old_base = commit("a", "one")
    _git(origin, "checkout", "-qb", "change")
    commit("b", "the change")
    _git(origin, "checkout", "-q", "main")
    new_base = commit("a", "two")
    _git(origin, "checkout", "-q", "--detach")
    _git(origin, "merge", "-q", "--no-ff", "-m", "merge", "change")
    merge = _git(origin, "rev-parse", "HEAD")
    _git(origin, "branch", "pr", merge)

    work, temp = tmp_path / "work", tmp_path / "temp"
    _git(tmp_path, "clone", "-q", "--depth=1", "--branch", "pr", origin.as_uri(), str(work))
    venv = temp / "fabrouter-venv/bin"
    venv.mkdir(parents=True)
    # stands in for the installed command: records the options and what the base folder held
    (venv / "fabrouter").write_text(
        '#!/usr/bin/env bash\nset -e\nprintf "%s\\n" "$@" > "$RUNNER_TEMP/args"\n'
        'while [ $# -gt 0 ]; do case $1 in --out) out=$2;; --base) cat "$2/a/f.txt" > "$RUNNER_TEMP/base"; '
        'ls "$2" > "$RUNNER_TEMP/base_ls";; esac; shift; done\n'
        'echo \'{"changed": 1, "failing": 0}\' > "$out/summary.json"\n')
    (venv / "python").write_text('#!/usr/bin/env bash\nexec python3 "$@"\n')
    for f in venv.iterdir():
        f.chmod(0o755)
    env = {**{k: v for k, v in os.environ.items() if not k.startswith("GIT_")}, "GITHUB_WORKSPACE": str(work),
           "RUNNER_TEMP": str(temp), "GITHUB_OUTPUT": str(temp / "output"), "GITHUB_SHA": merge, "PR_BASE": old_base,
           "IN_COUNTRY": "US", "IN_QUANTITY": "1", "IN_PROCESS": "auto", "IN_MATERIAL": "$(touch pwned); x",
           "IN_FAIL_ON": "never"}
    r = subprocess.run(["bash", str(ROOT / "scripts/action/check.sh")], env=env, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr + r.stdout
    assert old_base != new_base and (temp / "base").read_text() == "two"
    assert (temp / "base_ls").read_text().split() == ["a"]  # the change itself is not in the base
    assert "$(touch pwned); x" in (temp / "args").read_text() and not (work / "pwned").exists()
    assert "changed=1" in (temp / "output").read_text() and "result=0" in (temp / "output").read_text()
    assert _git(work, "status", "--short") == "" and len(_git(work, "worktree", "list").splitlines()) == 1


def test_action_inputs_reach_scripts_only_as_variables() -> None:
    """An expression inside `run:` would let a pull request's text run as code."""
    text = (ROOT / "action.yml").read_text()
    assert all("${{" not in line for line in text.splitlines() if line.strip().startswith("run:"))
    for name in ("install", "check", "report"):
        assert f"scripts/action/{name}.sh" in text and "${{" not in (ROOT / f"scripts/action/{name}.sh").read_text()

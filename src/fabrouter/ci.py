"""`fabrouter ci`: check the parts in a repository and say what a change did to them. The GitHub Action (action.yml)
runs it on every pull request and posts the report as a comment.

It reads FabRouter project files (*.fabrouter.json) and, with --base, any STEP file that differs from the base
folder. Everything runs on this machine: no design is sent anywhere."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import pathlib
import re
import sys
from dataclasses import dataclass, field
from typing import Any

MARKER = "<!-- fabrouter-ci -->"  # how the action finds its own earlier comment
SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", "site-packages", "fabrouter-ci"}
MAX_LOOSE = 20  # STEP files outside a project checked per run
MAX_ROWS = 40
MAX_LISTED = 25
MAX_CHARS = 60_000  # GitHub refuses comments over 65,536 characters
LFS_POINTER = b"version https://git-lfs"
PROCESS_LABEL = {"cnc_milling": "CNC milling", "cnc_turning": "CNC turning", "laser_cut_bend": "laser cutting",
                 "sls_mjf": "SLS/MJF printing", "fdm": "FDM printing", "injection_moulding": "injection moulding"}


@dataclass
class Part:
    """One part as the report shows it: `before`/`after` are plan_project rows, None when it did not exist."""

    label: str
    before: dict | None
    after: dict | None
    changed: bool
    issues: dict[str, list[dict]] = field(default_factory=lambda: dict(fixed=[], new=[], remaining=[]))
    shape: dict | None = None
    notes: list[str] = field(default_factory=list)
    settings: list[str] = field(default_factory=list)  # what changed in the project file, e.g. "thickness 3 → 2"


@dataclass
class Group:
    """A project file, or the loose STEP files."""

    title: str
    parts: list[Part] = field(default_factory=list)
    error: str | None = None
    compared: bool = False


# ---------- finding what to check ----------
def _find(root: pathlib.Path, suffixes: tuple[str, ...]) -> list[pathlib.Path]:
    """Files under root by ending, as sorted paths relative to it. Links are not followed."""
    found = []
    for folder, dirs, names in os.walk(root):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        found += [pathlib.Path(folder, n).relative_to(root) for n in names if n.lower().endswith(suffixes)]
    return sorted(found)


def _digest(path: pathlib.Path) -> str | None:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def _is_lfs_pointer(path: pathlib.Path) -> bool:
    try:
        with open(path, "rb") as fh:
            return fh.read(len(LFS_POINTER)) == LFS_POINTER
    except OSError:
        return False


def _fingerprint(spec: Any, project: dict) -> str:
    """Changes when anything that decides the part's check or price changes, including the STEP file's contents."""
    step = spec.get("step_path") if isinstance(spec, dict) else None
    rest = {k: v for k, v in spec.items() if k != "step_path"} if isinstance(spec, dict) else spec
    return json.dumps([rest, _digest(pathlib.Path(step)) if isinstance(step, str) else None, project.get("country"),
                       project.get("material_class")], sort_keys=True, default=str)


def _keys(specs: list[Any]) -> list[tuple[str, int]]:
    """(name, how many times the name came before), so two parts with one name still pair up in order."""
    seen: dict[str, int] = {}
    out = []
    for i, s in enumerate(specs):
        raw = s.get("name") if isinstance(s, dict) else None
        name = raw if isinstance(raw, str) and raw else f"part_{i + 1}"
        out.append((name, seen.get(name, 0)))
        seen[name] = seen.get(name, 0) + 1
    return out


def _settings(old: Any, new: Any) -> list[str]:
    """What the project file changed about a part, beyond what the table already says (quantity, material)."""
    if not isinstance(old, dict) or not isinstance(new, dict):
        return []
    out = []
    if old.get("template") != new.get("template") and old.get("template") and new.get("template"):
        out.append(f"template {_text(old['template'], 40)} → {_text(new['template'], 40)}")
    a, b = (s.get("parameters") if isinstance(s.get("parameters"), dict) else {} for s in (old, new))
    out += [f"{_text(k, 40)} {_text(a.get(k, 'default'), 40)} → {_text(b.get(k, 'default'), 40)}"
            for k in dict.fromkeys([*a, *b]) if a.get(k) != b.get(k)]
    out += [f"{_text(k, 40)} changed" for k in ("code", "spec", "features", "callouts") if old.get(k) != new.get(k)]
    return out if len(out) <= 6 else [*out[:6], f"{len(out) - 6} more settings"]


# ---------- checking ----------
def _plan(specs: list[Any], project: dict, out: pathlib.Path) -> tuple[list[dict], str | None]:
    """plan_project rows, one per spec and in the same order."""
    from fabrouter import server

    if not specs:
        return [], None
    specs = list(specs)
    broken: dict[int, str] = {}
    for i, s in enumerate(specs):
        p = s.get("step_path") if isinstance(s, dict) else None
        if isinstance(p, str) and _is_lfs_pointer(pathlib.Path(p)):
            broken[i] = "the STEP file is a Git LFS pointer, not the file itself; set `lfs: true` on actions/checkout"
    r = server.plan_project(parts=specs, country=project.get("country"), city=project.get("city"),
                            material_class=project.get("material_class"), out_dir=str(out))
    if "error" in r:
        return [], f"{r['error']}. {r.get('fix', '')}".strip()
    for i, why in broken.items():
        r["parts"][i].update(status="error", error=why)
    return r["parts"], None


def _load(path: pathlib.Path) -> tuple[dict, str | None]:
    from fabrouter import server

    project, err = server.load_project(str(path))
    return project, f"{err['error']}. {err.get('fix', '')}".strip() if err else None


def _compare(label: str, before: dict | None, after: dict | None, changed: bool, out: pathlib.Path) -> Part:
    import cadquery as cq

    from fabrouter import compare, server

    part = Part(label, before, after, changed)
    if not after or not after.get("check"):
        return part
    if not changed or not before or not before.get("check"):
        part.issues["remaining" if not changed else "new"] = after["check"]["issues"]
        return part
    shift = [0.0, 0.0, 0.0]
    try:
        old, new = (cq.importers.importStep(r["files"]["step"]).val() for r in (before, after))
    except Exception as e:  # noqa: BLE001 -- the checks and prices still stand
        part.notes.append(f"The shape change could not be worked out ({type(e).__name__}).")
    else:
        png = out / f"{server._safe_name(label)}_changes.png"
        part.shape, shift, _, part.notes = compare.describe(old, new, str(png))
    part.issues = compare.issue_changes(before["check"]["issues"], after["check"]["issues"], shift)
    return part


def _group(title: str, head: dict, base: dict | None, out: pathlib.Path, labels: list[str] | None = None) -> Group:
    """Check every part of `head`, and the old version of each part that changed since `base`."""
    group = Group(title, compared=base is not None)
    specs, keys = head["parts"], _keys(head["parts"])
    rows, group.error = _plan(specs, head, out / "after")
    if group.error:
        return group
    old = dict(zip(_keys(base["parts"]), base["parts"])) if base else {}
    changed = [k not in old or _fingerprint(s, head) != _fingerprint(old[k], base or {})
               for k, s in zip(keys, specs)]
    gone = [k for k in old if k not in keys]
    redo = [k for k, c in zip(keys, changed) if c and k in old] + gone
    old_rows, err = _plan([old[k] for k in redo], base or {}, out / "before")
    if err:  # the old version could not be planned at all: show the new one alone
        group.compared, redo, gone = False, [], []
    was = dict(zip(redo, old_rows))
    for i, (k, row, c) in enumerate(zip(keys, rows, changed)):
        label = labels[i] if labels else row["name"]
        part = _compare(label, was.get(k) if c else row, row, c, out)
        if c and k in was:
            part.settings = _settings(old[k], specs[i])
        group.parts.append(part)
    group.parts += [Part(was[k]["name"], was[k], None, True) for k in gone]
    return group


def run(root: pathlib.Path, base: pathlib.Path | None, out: pathlib.Path, *, country: str = "US",
        quantity: int = 1, process: str = "auto", material: str | None = None) -> list[Group]:
    """Every project file and changed STEP file under `root`, checked and compared with `base`."""
    root, base = root.resolve(), base.resolve() if base else None
    groups: list[Group] = []
    in_project: set[pathlib.Path] = set()
    for n, rel in enumerate(_find(root, (".fabrouter.json",)), start=1):
        head, err = _load(root / rel)
        if err:
            groups.append(Group(str(rel), error=err))
            continue
        in_project |= {pathlib.Path(s["step_path"]).resolve() for s in head["parts"]
                       if isinstance(s, dict) and isinstance(s.get("step_path"), str)}
        old = None
        if base and (base / rel).is_file():
            old, err = _load(base / rel)
            old = None if err else old
        elif base:
            old = {"parts": []}
        groups.append(_group(str(rel), head, old, out / f"project_{n}"))
    if base:
        loose = [rel for rel in _find(root, (".step", ".stp")) if (root / rel).resolve() not in in_project
                 and _digest(root / rel) != _digest(base / rel)]
        if loose:
            groups.append(_loose(root, base, loose, out, country, quantity, process, material))
    return groups


def _loose(root: pathlib.Path, base: pathlib.Path, files: list[pathlib.Path], out: pathlib.Path, country: str,
           quantity: int, process: str, material: str | None) -> Group:
    def project(folder: pathlib.Path, rels: list[pathlib.Path]) -> dict:
        return dict(country=country, parts=[dict(name=str(r), step_path=str(folder / r), quantity=quantity,
                                                 process=process, material=material) for r in rels])

    shown = files[:MAX_LOOSE]
    group = _group("STEP files", project(root, shown), project(base, [r for r in shown if (base / r).is_file()]),
                   out / "step_files", labels=[str(r) for r in shown])
    if len(files) > MAX_LOOSE:
        group.title += f" (first {MAX_LOOSE} of {len(files)} changed)"
    return group


# ---------- the report ----------
def _text(s: Any, limit: int = 400) -> str:
    """Text from the repository, made safe for a comment: one line, no markup, no @mentions, no links or images."""
    s = " ".join(str(s).split())
    s = s if len(s) <= limit else s[:limit - 1] + "…"
    s = s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    s = re.sub(r"([\\`*_\[\]|#~])", r"\\\1", s)
    return re.sub(r"(?i)@|(?<=http)(?=s?:)|(?<=www)(?=\.)", lambda m: m.group() + "\u200b", s)


def _money(currency: str, pair: list[float]) -> str:
    from fabrouter import server

    return server._money(currency, *pair).replace("-", "–")


def _pct(before: list[float], after: list[float]) -> str:
    a, b = sum(before), sum(after)
    if not a:
        return ""
    c = 100 * (b - a) / a
    return "no change" if abs(c) < 0.5 else f"{'up' if c > 0 else 'down'} {abs(c):.0f}%"


def _failed(row: dict | None) -> bool:
    return row is not None and row["status"] != "ok"


def _verdict(p: Part) -> str:
    if p.after is None:
        return "Removed"
    if p.after["status"] == "error":
        return "**Could not be built**" + (". It could before" if p.before and p.before["status"] != "error" else "")
    now = f"**No** ({PROCESS_LABEL[p.after['process']]})" if _failed(p.after) \
        else f"Yes, {PROCESS_LABEL[p.after['process']]}"
    if p.before is None or not p.changed:
        return now
    if _failed(p.before) and not _failed(p.after):
        return now + ". Fixed by this change"
    if _failed(p.after) and not _failed(p.before):
        return now + ". It could before"
    return now


def _price(p: Part) -> str:
    est = (p.after or {}).get("estimate")
    if not est:
        return "–"
    now = f"{_money(est['currency'], est['unit_price'])} each for {est['quantity']}"
    old = (p.before or {}).get("estimate") if p.changed else None
    if old and old["currency"] == est["currency"]:
        moved = _pct(old["unit_price"], est["unit_price"])
        if moved and moved != "no change":
            now += f", {moved}"
    return now


def _what_changed(p: Part) -> str:
    if p.after is None:
        return "–"
    if p.before is None:
        return "new part"
    bits = list(p.settings)
    if not p.before.get("check") or not p.after.get("check"):  # one of them could not be built
        return "; ".join(bits) or "–"
    if p.before.get("process") and p.after.get("process") and p.before["process"] != p.after["process"]:
        bits.append(f"{PROCESS_LABEL[p.before['process']]} → {PROCESS_LABEL[p.after['process']]}")
    if p.before["quantity"] != p.after["quantity"]:
        bits.append(f"quantity {p.before['quantity']} → {p.after['quantity']}")
    if p.before.get("material") != p.after.get("material"):
        bits.append(f"{_text(p.before.get('material'), 60)} → {_text(p.after.get('material'), 60)}")
    if p.shape and not p.shape["identical"]:
        a, b = p.shape["size_mm"]["before"], p.shape["size_mm"]["after"]
        if a != b:
            bits.append(f"size {' × '.join(f'{x:g}' for x in a)} → {' × '.join(f'{x:g}' for x in b)} mm")
        holes = p.shape["holes"]
        bits += [f"{len(holes[k])} hole{'s' if len(holes[k]) > 1 else ''} {k}" for k in ("added", "removed", "resized")
                 if holes[k]]
        if a == b and not any(holes.values()):
            v = p.shape["volume_mm3"]["change_pct"]
            bits.append(f"volume {v:+g}%" if v else "shape changed")
    return "; ".join(bits) or "settings only"


def _issue_line(p: Part, i: dict) -> str:
    where = i.get("location_mm")
    at = f" At ({', '.join(f'{x:g}' for x in where)}) mm." if isinstance(where, (list, tuple)) and len(where) == 3 else ""
    fix = f" *Fix:* {_text(i['fix'])}" if i.get("fix") else ""
    return f"- **{_text(p.label, 120)}**: {_text(i['message'])}{at}{fix}"


def _listed(lines: list[str]) -> list[str]:
    return lines if len(lines) <= MAX_LISTED else lines[:MAX_LISTED] + [f"- … and {len(lines) - MAX_LISTED} more"]


def _order_line(g: Group) -> str | None:
    now = [p for p in g.parts if p.after]
    if not now or any(not p.after.get("estimate") for p in now) or len(g.parts) < 2:
        return None
    cur = now[0].after["estimate"]["currency"]

    def total(rows: list[dict]) -> list[float]:
        return [sum(r["estimate"]["total"][k] for r in rows) for k in (0, 1)]

    after = total([p.after for p in now])
    line = f"Whole order: {_money(cur, after)}"
    was = [p.before for p in g.parts if p.before]
    if g.compared and was and any(p.changed for p in g.parts) \
            and all(r.get("estimate") and r["estimate"]["currency"] == cur for r in was):
        before = total(was)
        line += f" (before: {_money(cur, before)}, {_pct(before, after)})"
    return line + "."


def summarise(groups: list[Group]) -> dict[str, int]:
    parts = [p for g in groups for p in g.parts]
    broken = sum(g.error is not None for g in groups)
    failing = [p for p in parts if _failed(p.after)]
    return dict(parts=sum(p.after is not None for p in parts), changed=sum(p.changed for p in parts) + broken,
                failing=len(failing) + broken,
                # a part that already failed counts as new only when this change adds another error to it
                new_failures=broken + sum(p.changed and (not _failed(p.before) or any(
                    i["severity"] == "error" for i in p.issues["new"])) for p in failing))


def markdown(groups: list[Group], files_url: str | None = None) -> str:
    n = summarise(groups)
    compared = any(g.compared for g in groups)
    if not groups:
        head = "no parts changed"
    elif compared:
        head = f"{n['changed']} part{'s' if n['changed'] != 1 else ''} changed"
    else:
        head = f"{n['parts']} part{'s' if n['parts'] != 1 else ''} checked"
    if groups:
        head += f", {n['failing']} can't be made as drawn" if n["failing"] else ", all can be made"
    out = [MARKER, f"### FabRouter: {head}", ""]
    for g in groups:
        out += [f"**{_text(g.title, 200)}**", ""]
        if g.error:
            out += [f"This project could not be checked: {_text(g.error)}", ""]
            continue
        rows = [p for p in g.parts if p.changed] if g.compared else g.parts
        if rows:
            out += ["| Part | Can it be made? | Price | What changed |", "|---|---|---|---|"] if g.compared \
                else ["| Part | Can it be made? | Price |", "|---|---|---|"]
            for p in rows[:MAX_ROWS]:
                cells = [_text(p.label, 120), _verdict(p), _price(p)] + ([_what_changed(p)] if g.compared else [])
                out.append(f"| {' | '.join(cells)} |")
            if len(rows) > MAX_ROWS:
                out += ["", f"… and {len(rows) - MAX_ROWS} more parts."]
            out.append("")
        same = len(g.parts) - len(rows)
        if same:
            out += [f"{same}{' other' if rows else ''} part{'s' if same > 1 else ''} did not change.", ""]
        total = _order_line(g)
        if total:
            out += [total, ""]
    parts = [p for g in groups for p in g.parts]
    must = [f"- **{_text(p.label, 120)}**: {_text(p.after['error'])}" for p in parts
            if p.after and p.after["status"] == "error"]
    must += [_issue_line(p, i) for p in parts for k in ("new", "remaining") for i in p.issues[k]
             if i["severity"] == "error"]
    if must:
        out += ["#### Fix before ordering", *_listed(must), ""]
    fixed = [f"- **{_text(p.label, 120)}**: {_text(i['message'])}" for p in parts for i in p.issues["fixed"]]
    if fixed:
        out += ["#### Fixed by this change", *_listed(fixed), ""]
    minor = [_issue_line(p, i) for p in parts if p.changed or not compared for i in p.issues["new"] + p.issues["remaining"]
             if i["severity"] != "error"]
    if minor:
        out += [f"<details><summary>{len(minor)} suggestion{'s' if len(minor) > 1 else ''}</summary>", "",
                *_listed(minor), "", "</details>", ""]
    notes = [f"- **{_text(p.label, 120)}**: {_text(x)}" for p in parts for x in p.notes]
    if notes:
        out += ["<details><summary>Notes</summary>", "", *_listed(notes), "", "</details>", ""]
    if files_url and parts:
        out += [f"[Download the files]({files_url}): STEP, STL, drawings and pictures of what changed "
                "(added material green, removed red).", ""]
    out.append("<sub>Checks are advice, and prices are rough estimates, not quotes. Checked by "
               "[FabRouter](https://github.com/FabRouter/fabrouter) inside this job; the design was not sent "
               "anywhere.</sub>")
    text = "\n".join(out)
    if len(text) > MAX_CHARS:
        text = text[:MAX_CHARS].rsplit("\n", 1)[0] + "\n\n… report cut short."
    return text + "\n"


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="fabrouter ci", description=(
        "Check the parts in a repository (FabRouter project files and changed STEP files) and write a report."))
    ap.add_argument("--root", default=".", help="folder to check (default: this one)")
    ap.add_argument("--base", help="the same folder before the change, to say what changed")
    ap.add_argument("--out", default="fabrouter-ci", help="where the report and files go (default: fabrouter-ci)")
    ap.add_argument("--country", default="US", help="for STEP files outside a project: where the parts are needed")
    ap.add_argument("--quantity", type=int, default=1, help="for STEP files outside a project")
    ap.add_argument("--process", default="auto", help="for STEP files outside a project (default: auto)")
    ap.add_argument("--material", help="for STEP files outside a project")
    ap.add_argument("--files-url", type=str.strip, help="link to the files, added to the report")
    ap.add_argument("--fail-on", choices=("never", "new", "any"), default="never",
                    help="exit with 1 for parts that can't be made: never (default), only new ones, or any")
    a = ap.parse_args(argv)
    from fabrouter import checker

    if a.process != "auto" and a.process not in checker.PROCESS_RULES:
        ap.error(f"--process must be auto or one of {', '.join(sorted(checker.PROCESS_RULES))}")
    if not re.fullmatch(r"[A-Za-z]{2}", a.country):
        ap.error("--country must be a 2-letter code such as US or IN")
    if not 1 <= a.quantity <= 1_000_000:
        ap.error("--quantity must be from 1 to 1000000")
    root, base, out = pathlib.Path(a.root), pathlib.Path(a.base) if a.base else None, pathlib.Path(a.out)
    for folder in (root, base):
        if folder is not None and not folder.is_dir():
            ap.error(f"{folder} is not a folder")
    os.environ.setdefault("FABROUTER_DEMAND_LOG", "off")  # leave no log file in the repository
    out.mkdir(parents=True, exist_ok=True)
    groups = run(root, base, out / "files", country=a.country, quantity=a.quantity, process=a.process,
                 material=a.material or None)
    n = summarise(groups)
    report = markdown(groups, a.files_url)
    (out / "report.md").write_text(report, encoding="utf-8")
    (out / "summary.json").write_text(json.dumps(n) + "\n")
    print(report)
    fail = a.fail_on == "any" and n["failing"] or a.fail_on == "new" and n["new_failures"]
    if fail:
        print(f"fabrouter: failing because of --fail-on {a.fail_on}", file=sys.stderr)
    return 1 if fail else 0

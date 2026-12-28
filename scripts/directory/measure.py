"""Step 1 of the project directory: check, price and picture the parts of each project in projects.json.

    python scripts/directory/measure.py OUT [--shard I/N]     run the shards side by side, then:
    python scripts/directory/pages.py OUT SITE                write the pages

OUT holds one JSON per part, keyed by the file's Git hash, so a second run only reads what changed. Reads public
files from GitHub; the listings go through the gh command, logged in to any account. Needs Pillow."""

from __future__ import annotations

import argparse
import json
import pathlib
import re
import subprocess
import tempfile
import time
import urllib.parse
import urllib.request

HERE = pathlib.Path(__file__).parent
COUNTRIES = ("US", "IN", "GB", "DE", "FR", "NL", "CA", "AU")
MAX_BYTES, PER_PROJECT = 3 * 1024 * 1024, 12
EXACT, MESH = (".step", ".stp"), (".stl", ".3mf")
# folders that hold simulation copies, old versions or whole assemblies rather than the parts to make
SKIP = re.compile(r"(^|/)(sim|simulation|urdf|mjcf|mujoco|meshes|collision|old|archive[ds]?|deprecated|legacy|obsolete|"
                  r"tests?|fixtures|node_modules|assembl(y|ies)|references?|\.[^/]+)(/|$)|assembl(y|ed)|full[ _-]?arm|"
                  r"complete", re.I)


def listing(repo: str) -> dict:
    def api(path: str, *args: str) -> str:
        return subprocess.run(["gh", "api", f"repos/{repo}/{path}", *args], capture_output=True, text=True,
                              check=True).stdout

    sha = api("commits/HEAD", "--jq", ".sha").strip()
    return json.loads(api(f"git/trees/{sha}?recursive=1")) | {"sha": sha}


def stem(path: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", path.rsplit("/", 1)[-1].rsplit(".", 1)[0].lower())


def choose(files: list[dict], only: str | None = None) -> tuple[list[dict], int]:
    """Up to PER_PROJECT parts, one per design, taken in turn from each folder; and how many there are in all."""
    from fabrouter.split import BOUGHT

    parts = [f for f in files if f["type"] == "blob" and f["path"].lower().endswith(EXACT + MESH)
             and (not only or re.search(only, f["path"]))]
    exact = {stem(f["path"]) for f in parts if f["path"].lower().endswith(EXACT)}
    seen: set[str] = set()
    folders: dict[str, list[dict]] = {}
    total = 0
    for f in sorted(parts, key=lambda f: re.sub(r"\d+", lambda m: m.group().zfill(6), f["path"].lower())):
        s = stem(f["path"])
        if s in seen or (f["path"].lower().endswith(MESH) and s in exact):
            continue
        seen.add(s)
        total += 1
        name = f["path"].rsplit("/", 1)[-1]
        if f["size"] > MAX_BYTES or SKIP.search(f["path"]) or BOUGHT.search(name):
            continue
        folders.setdefault(f["path"].rpartition("/")[0], []).append(f)
    picked: list[dict] = []
    while folders and len(picked) < 2 * PER_PROJECT:  # spares, for files that turn out to be assemblies
        for d in list(folders):
            picked.append(folders[d].pop(0))
            if not folders[d]:
                del folders[d]
    return picked, total


def best_ways(shape) -> tuple[dict, dict[str, dict]]:
    """The app's own ranking (US), and the process it picks and its price in each country: what is cheapest in one
    country is not in another. Each process is checked once and that report reused for every country."""
    from fabrouter import checker, server

    check, reports = checker.check, {}

    def once(s, proc, *args, **kw):
        if proc not in reports:
            reports[proc] = check(s, proc, *args, **kw)
        return reports[proc]

    checker.check = once
    try:
        ranked = {c: server._rank_processes(shape, None, None, None, 1, c) for c in COUNTRIES}
    finally:
        checker.check = check
    prices = {}
    for c, r in ranked.items():
        proc = r["recommended"]
        est = {q: proc and server._price(shape, proc, q, c, None, reports[proc], None) for q in (1, 10)}
        if all(est.values()):
            prices[c] = {"process": proc, "currency": est[1]["currency"]} | {
                str(q): [round(x, 2) for x in e["unit_price"]] for q, e in est.items()}
            note = next((i for i in reports[proc]["issues"] if i["severity"] == "warning" and i["code"] in server.CAPABILITY), None)
            if note:
                prices[c]["note"] = f"{note['message']} {note['fix']}"
    return ranked["US"], prices


def measure(repo: str, sha: str, f: dict, out: pathlib.Path, picture: bool) -> dict:
    from PIL import Image

    from fabrouter import preview, server

    row = {"path": f["path"], "sha": f["sha"], "ok": False}
    url = f"https://raw.githubusercontent.com/{repo}/{sha}/" + urllib.parse.quote(f["path"])
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "fabrouter-directory"}), timeout=40) as r:
        data = r.read(MAX_BYTES + 1)
    with tempfile.TemporaryDirectory() as td:
        p = pathlib.Path(td) / "part.step"
        p.write_bytes(data)
        shape, err = server._load_step(str(p), None, allow_mesh=True)
    if err or shape is None:
        return row | {"why": (err or {}).get("error", "unreadable")}
    solids = len(shape.Solids())
    if solids != 1:
        return row | {"why": f"{solids} solids"}
    ranked, prices = best_ways(shape)
    proc = ranked["recommended"] or ranked["closest"]
    report = ranked["table"][proc]["report"]
    bb = report["facts"].get("bbox_mm")
    if not bb or max(bb) < 1:
        return row | {"why": "no size, or modelled in other units"}
    row |= dict(ok=True, ready=bool(ranked["recommended"]), process=proc, size=[round(x, 1) for x in bb], prices=prices,
                ways=[p for p, t in ranked["table"].items() if t["ok"]],
                issues=[dict(code=i["code"], severity=i["severity"], message=i["message"], fix=i["fix"])
                        for i in report["issues"] if i["severity"] in ("error", "warning")][:4],
                mesh=bool(report["facts"].get("mesh")))
    if picture and not (out / f"{f['sha']}.webp").exists():
        img = Image.fromarray(preview.render(shape)).resize((480, 360), Image.LANCZOS)
        img.save(out / f"{f['sha']}.webp", quality=82, method=6)
    return row


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("out", type=pathlib.Path)
    ap.add_argument("--shard", default="0/1")
    ap.add_argument("--list", action="store_true", help="only read the listings and choose the parts")
    a = ap.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    plan = a.out / "plan.json"
    if a.list or not plan.exists():
        projects = []
        for p in json.loads((HERE / "projects.json").read_text()):
            tree = listing(p["repo"])
            picked, total = choose(tree["tree"], p.get("only"))
            projects.append(p | {"sha": tree["sha"], "total": total, "checked": time.strftime("%Y-%m-%d"),
                                 "files": [{k: f[k] for k in ("path", "sha", "size")} for f in picked]})
            print(f"{p['repo']}: {len(picked)} of {total}", flush=True)
        plan.write_text(json.dumps(projects, indent=1))
        if a.list:
            return
    i, n = (int(x) for x in a.shard.split("/"))
    projects = sorted(json.loads(plan.read_text()), key=lambda p: -len(p["files"]))
    for p in projects[i::n]:
        good = 0
        for f in p["files"]:
            if good >= PER_PROJECT:
                break
            to = a.out / f"{f['sha']}.json"
            t = time.time()
            if to.exists():
                row = json.loads(to.read_text())
            else:
                try:
                    row = measure(p["repo"], p["sha"], f, a.out, bool(p["licence"]))
                except Exception as e:  # one odd file must not stop the rest; it is left off the page
                    row = {"path": f["path"], "sha": f["sha"], "ok": False, "why": f"{type(e).__name__}: {e}"[:200]}
                to.write_text(json.dumps(row))
                print(f"{time.time() - t:5.1f}s {p['repo']} {f['path']} {row.get('process') or row.get('why')} "
                      f"{'ready' if row.get('ready') else ''}", flush=True)
            good += row["ok"]


if __name__ == "__main__":
    main()

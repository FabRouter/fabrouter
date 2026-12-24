"""What changed between two versions of a part: which check issues were fixed, are new or are still there, and the
shape (size, volume, holes, and a picture with added material in green and removed material in red). Prices are
compared by the server tool, which reuses the cost model."""

from __future__ import annotations

from typing import Any

import cadquery as cq
import numpy as np

from fabrouter import preview

POS_TOL = 0.05  # mm: holes closer than this are the same hole
VOL_TOL = 1e-3  # mm^3: ignore boolean noise below this
MAX_FACES = 1500  # both versions together: above this the solid booleans take too long for one call


def _holes(shape: cq.Shape) -> list[dict]:
    from fabrouter.drawing import find_holes

    return [dict(diameter=round(h.diameter, 3), axis=h.axis, center=[round(c, 3) for c in h.center],
                 depth=round(h.depth or 0.0, 3), thru=bool(h.thru)) for h in find_holes(shape)]


def _same_place(a: dict, b: dict) -> bool:
    return a["axis"] == b["axis"] and all(
        abs(x - y) <= max(POS_TOL, 0.02 * max(a["diameter"], b["diameter"]))
        for i, (x, y) in enumerate(zip(a["center"], b["center"])) if "xyz"[i] != a["axis"])


def hole_changes(a: cq.Shape, b: cq.Shape) -> dict[str, list]:
    ha, hb = _holes(a), _holes(b)
    used: set[int] = set()
    changed, removed = [], []
    for h in ha:
        j = next((j for j, g in enumerate(hb) if j not in used and _same_place(h, g)), None)
        if j is None:
            removed.append(h)
            continue
        used.add(j)
        g = hb[j]
        if abs(h["diameter"] - g["diameter"]) > 0.01 or h["thru"] != g["thru"] or abs(h["depth"] - g["depth"]) > 0.05:
            changed.append(dict(at=g["center"], axis=g["axis"], before=dict(diameter=h["diameter"], depth=h["depth"],
                                thru=h["thru"]), after=dict(diameter=g["diameter"], depth=g["depth"], thru=g["thru"])))
    added = [g for j, g in enumerate(hb) if j not in used]
    return dict(added=added, removed=removed, resized=changed)


def _vol(s: cq.Shape | None) -> float:
    try:
        return s.Volume() if s is not None else 0.0
    except Exception:  # noqa: BLE001
        return 0.0


def _box(s: cq.Shape) -> np.ndarray:
    """[min corner, max corner] from the exact geometry. Shape.BoundingBox() reads the triangles once a shape has
    been meshed, so the same part would measure differently before and after a check."""
    from OCP.Bnd import Bnd_Box
    from OCP.BRepBndLib import BRepBndLib

    b = Bnd_Box()
    BRepBndLib.AddOptimal_s(s.wrapped, b, False, False)
    c = b.Get()
    return np.array([c[:3], c[3:]])


def align(a: cq.Shape, b: cq.Shape) -> tuple[cq.Shape, list[float]]:
    """`a` moved onto `b` when the model was only shifted between exports (a new origin), and the shift in mm.
    Left alone when the two already overlap: then a difference is a design change, not a move."""
    shift = _box(b).mean(axis=0) - _box(a).mean(axis=0)
    if float(np.abs(shift).max()) < POS_TOL:
        return a, [0.0, 0.0, 0.0]
    small = min(_vol(a), _vol(b))
    here = _vol(a.intersect(b))
    if small <= 0 or here > 0.5 * small:
        return a, [0.0, 0.0, 0.0]
    moved = a.translate(cq.Vector(*shift))
    if _vol(moved.intersect(b)) <= max(0.5 * small, here):
        return a, [0.0, 0.0, 0.0]
    return moved, [round(float(x), 3) for x in shift]


def issue_changes(before: list[dict], after: list[dict], shift: list[float] | None = None) -> dict[str, list[dict]]:
    """Pair the issues of two check reports by code, nearest location first. Checks report the worst spot of a
    problem, and that spot can jump across the part, so the same code left over anywhere is the same problem still
    there: an issue only counts as fixed when there are fewer of its code. `before` locations are moved by `shift`.
    Fixed issues carry `was` (their old severity), never `severity`: they are not open."""
    move = np.array(shift or [0.0, 0.0, 0.0])

    def at(i: dict) -> np.ndarray | None:
        loc = i.get("location_mm")
        return np.array(loc, dtype=float) if isinstance(loc, (list, tuple)) and len(loc) == 3 else None

    pairs = []
    for x, old in enumerate(before):
        for y, new in enumerate(after):
            if old["code"] != new["code"]:
                continue
            p, q = at(old), at(new)
            far = 0.0 if p is None or q is None else float(np.linalg.norm(p + move - q))
            pairs.append((far, x, y))
    old_done: set[int] = set()
    new_done: dict[int, int] = {}
    for _, x, y in sorted(pairs):
        if x not in old_done and y not in new_done:
            old_done.add(x)
            new_done[y] = x
    fixed = [{**{k: v for k, v in i.items() if k in ("code", "message", "location_mm")}, "was": i["severity"]}
             for x, i in enumerate(before) if x not in old_done]
    new = [i for y, i in enumerate(after) if y not in new_done]
    remaining = []
    for y, x in sorted(new_done.items()):
        row = dict(after[y])
        if before[x]["severity"] != row["severity"]:
            row["was"] = before[x]["severity"]
        if "value_mm" in row and before[x].get("value_mm") not in (None, row["value_mm"]):
            row["was_value_mm"] = before[x]["value_mm"]
        remaining.append(row)
    return dict(fixed=fixed, new=new, remaining=remaining)


def shape_changes(a: cq.Shape, b: cq.Shape) -> tuple[dict[str, Any], cq.Shape | None, cq.Shape | None]:
    """(what changed, the added material, the removed material)."""
    ba, bb = _box(a), _box(b)
    va, vb = a.Volume(), b.Volume()
    gained, lost = b.cut(a), a.cut(b)
    out: dict[str, Any] = dict(
        size_mm=dict(before=[round(float(x), 2) for x in ba[1] - ba[0]],
                     after=[round(float(x), 2) for x in bb[1] - bb[0]]),
        volume_mm3=dict(before=round(va, 1), after=round(vb, 1),
                        change_pct=round(100 * (vb - va) / va, 1) if va else None),
        material_added_mm3=round(max(_vol(gained), 0.0), 1),
        material_removed_mm3=round(max(_vol(lost), 0.0), 1),
        holes=hole_changes(a, b),
    )
    out["identical"] = _vol(gained) < VOL_TOL and _vol(lost) < VOL_TOL and not any(out["holes"].values())
    return out, gained, lost


def write_png(a: cq.Shape, b: cq.Shape, gained: cq.Shape | None, lost: cq.Shape | None, path: str,
              cell: int = 420) -> list[str]:
    """Two views (iso from the front and from behind) of the new version: added material green, removed red.
    Drawn as three separate pieces (kept, added, removed), so only the changed part of a face is coloured."""
    def full(s: cq.Shape | None) -> bool:
        return s is not None and _vol(s) > VOL_TOL

    kept = b.intersect(a) if full(gained) else b
    comp = cq.Compound.makeCompound([s for s in (kept, gained, lost) if full(s)])
    # Booleans reuse faces between the pieces and a compound lists a shared face once, so look each one up instead
    # of counting. A face the kept piece shares with another is the hidden joint between them.
    own = {name: {f.hashCode() for f in s.Faces()} if full(s) else set()
           for name, s in (("kept", kept), ("gained", gained), ("lost", lost))}
    faces = [(i, f.hashCode()) for i, f in enumerate(comp.Faces(), start=1)]
    colors = {i: preview.ADDED for i, h in faces if h in own["gained"] and h not in own["kept"]}
    ghost = {i for i, h in faces if h in own["lost"] and h not in own["kept"] and h not in own["gained"]}
    views = ["iso", "iso_back"]
    img = np.empty((cell, 2 * cell + 1, 3), dtype=np.uint8)
    img[:] = np.array([217, 213, 202], dtype=np.uint8)
    for i, v in enumerate(views):
        img[:, i * (cell + 1): i * (cell + 1) + cell] = preview.render(comp, cell, cell, v, colors=colors, ghost=ghost)
    with open(path, "wb") as fh:
        fh.write(preview.png_bytes(img))
    return views


def describe(old: cq.Shape, new: cq.Shape, png_path: str) -> tuple[dict[str, Any] | None, list[float], str | None,
                                                                   list[str]]:
    """(what changed in the shape, how far the model moved, the picture if anything changed, notes). Never raises:
    odd solids break booleans, and then the checks and prices still stand."""
    if len(old.Faces()) + len(new.Faces()) > MAX_FACES:
        return None, [0.0, 0.0, 0.0], None, [
            f"Shape change left out: the two versions have over {MAX_FACES} faces together."]
    try:
        moved, shift = align(old, new)
        diff, gained, lost = shape_changes(moved, new)
        notes = [f"The model moved by {shift} mm between versions; that is not counted as a change."] \
            if any(shift) else []
        if diff["identical"]:
            return diff, shift, None, notes
        write_png(moved, new, gained, lost, png_path)
        return diff, shift, png_path, notes
    except Exception as e:  # noqa: BLE001
        return None, [0.0, 0.0, 0.0], None, [f"The shape change could not be worked out ({type(e).__name__})."]

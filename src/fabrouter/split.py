"""Split a multi-part STEP (an assembly or a multi-body export, as CAD tools write a whole design) into one STEP per
distinct part, so each can be checked, drawn and priced. Identical copies (same volume, surface area and face
count, in any position or orientation) are merged into one part with a quantity. Part names come from the STEP's
own assembly labels when it has them.
"""

from __future__ import annotations

import pathlib
import re
from typing import Any

import cadquery as cq

BOUGHT = re.compile(
    r"(^|[^a-z])(screw|bolt|nut|washer|bearing|motor|nema|stepper|servo|insert|spring|pin_?dowel|dowel|"
    r"circlip|magnet|fan|pcb|raspberry|arduino|esp32|battery|switch|connector|din\d|iso\d|m\d+x\d+)",
    re.IGNORECASE)
MAX_SOLIDS = 500
MAX_PARTS = 60
_SAFE = re.compile(r"[^A-Za-z0-9_]+")


def _named_solids(path: str) -> list[tuple[str | None, cq.Solid]]:
    """(label, solid in world position) for every solid; labels only when the STEP is an assembly."""
    try:
        asm = cq.Assembly.importStep(path)
    except Exception:
        asm = None
    out: list[tuple[str | None, cq.Solid]] = []
    if asm is not None:

        def walk(node: cq.Assembly, loc: cq.Location) -> None:
            for child in node.children:
                here = loc * child.loc
                obj = child.obj
                shapes = (
                    obj.vals()
                    if isinstance(obj, cq.Workplane)
                    else ([obj] if obj is not None else [])
                )
                for s in shapes:
                    if isinstance(s, cq.Shape):
                        for solid in s.Solids():
                            out.append((child.name, solid.moved(here)))
                walk(child, here)

        top = asm.obj
        if top is not None:
            for s in top.vals() if isinstance(top, cq.Workplane) else [top]:
                if isinstance(s, cq.Shape):
                    out.extend((asm.name, solid) for solid in s.Solids())
        walk(asm, asm.loc)
    if not out:
        shape = cq.importers.importStep(path).val()
        out = [(None, s) for s in shape.Solids()]
    return out


def _key(s: cq.Solid) -> tuple:
    def sig(x: float) -> float:
        return float(f"{x:.4g}")

    return sig(s.Volume()), sig(s.Area()), len(s.Faces())


def _name(label: str | None, i: int, used: set[str]) -> str:
    base = _SAFE.sub("_", label or "").strip("_")[:40]
    if not base or re.fullmatch(
        r"[0-9a-f_]{20,}", base
    ):  # generated UUID-like labels say nothing
        base = f"part_{i}"
    if base[0].isdigit():
        base = f"part_{base}"
    name, n = base, 2
    while name in used:
        name, n = f"{base}_{n}", n + 1
    used.add(name)
    return name


def split(path: str, out: pathlib.Path) -> dict[str, Any]:
    """Write one STEP per distinct part into `out`. Returns {"parts": [...], "solids": n} or {"error", "fix"}."""
    solids = _named_solids(path)
    if not solids:
        return {
            "error": "the STEP has no solids",
            "fix": "export solids (not surfaces or a mesh) from your CAD tool",
        }
    if len(solids) > MAX_SOLIDS:
        return {
            "error": f"{len(solids)} solids is more than {MAX_SOLIDS}",
            "fix": "split the design into sub-assemblies and send each",
        }
    groups: dict[tuple, dict] = {}
    for label, s in solids:
        if s.Volume() <= 1e-9:
            continue
        g = groups.setdefault(
            _key(s), dict(label=label, solid=s, count=0, labels=set())
        )
        g["count"] += 1
        if label:
            g["labels"].add(label)
    if len(groups) > MAX_PARTS:
        return {
            "error": f"{len(groups)} distinct parts is more than {MAX_PARTS}",
            "fix": "split the design into sub-assemblies and send each",
        }
    used: set[str] = set()
    parts = []
    for i, g in enumerate(
        sorted(groups.values(), key=lambda g: -g["solid"].Volume()), start=1
    ):
        name = _name(g["label"], i, used)
        p = out / f"{name}.step"
        cq.exporters.export(g["solid"], str(p))
        bb = g["solid"].BoundingBox()
        bought = any(BOUGHT.search(x) for x in [name, *g["labels"]])
        parts.append(
            dict(
                name=name,
                quantity=g["count"],
                step=str(p),
                bought=bought,
                bbox_mm=[round(bb.xlen, 2), round(bb.ylen, 2), round(bb.zlen, 2)],
                volume_cm3=round(g["solid"].Volume() / 1000, 3),
                labels=sorted(g["labels"])[:5],
            )
        )
    return {"parts": parts, "solids": sum(p["quantity"] for p in parts)}

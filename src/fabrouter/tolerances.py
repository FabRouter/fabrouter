"""Tolerance advice: which features of a part actually need a tight tolerance, and which a general tolerance
covers. A blanket tight tolerance on a whole part is one of the commonest reasons a quote comes back expensive;
most features (outside edges, clearance holes, pockets) only need ISO 2768 general tolerances, and the few that
mate (bearing seats, dowel and shaft holes, threads) need a fit or thread class on that feature alone.

Advice only: it never changes the part. Every suggestion says why, and holes it cannot classify are listed as
questions for the designer rather than guessed.
"""

from __future__ import annotations

from typing import Any

import cadquery as cq

from fabrouter.callouts import TAP_DRILL
from fabrouter.features import CLEARANCE_DRILL

# ISO 2768-1 permissible deviations (+-mm) for linear sizes, by nominal size range (mm).
ISO2768_RANGES = (0.5, 3, 6, 30, 120, 400, 1000, 2000)
ISO2768 = {
    "f": (0.05, 0.05, 0.1, 0.15, 0.2, 0.3, 0.5),
    "m": (0.1, 0.1, 0.2, 0.3, 0.5, 0.8, 1.2),
    "c": (0.2, 0.3, 0.5, 0.8, 1.2, 2.0, 3.0),
}
GENERAL = {
    "cnc_milling": (
        "ISO 2768-m",
        "m",
        "machined parts: medium class covers outside sizes, pockets and clearance holes",
    ),
    "cnc_turning": (
        "ISO 2768-m",
        "m",
        "turned parts: medium class covers lengths and non-mating diameters",
    ),
    "laser_cut_bend": (
        "ISO 2768-m (cut edges), +-0.5 mm across bends",
        "m",
        "laser-cut edges hold ISO 2768-m; bent flanges vary more, about +-0.5 mm",
    ),
    "sls_mjf": (
        "+-0.3 mm or +-0.3% (whichever is larger)",
        "c",
        "typical powder-bed accuracy; tighter needs machining",
    ),
    "fdm": (
        "+-0.3 mm or +-0.5% (whichever is larger)",
        "c",
        "typical FDM accuracy; holes print slightly small",
    ),
    "injection_moulding": (
        "+-0.1 mm up to 25 mm, then +-0.1% (whichever is larger); tighter costs tool rework",
        "m",
        "typical moulding accuracy; shrinkage varies by resin, so hold critical fits with the toolmaker",
    ),
}
BEARING_SEATS = {16.0: "625/688", 22.0: "608", 28.0: "6001", 35.0: "6202"}
PRINTED = ("fdm", "sls_mjf")


def general_tol(size_mm: float, cls: str) -> float:
    """ISO 2768-1 deviation for a linear size in class f, m or c."""
    for i in range(len(ISO2768_RANGES) - 1):
        if size_mm <= ISO2768_RANGES[i + 1]:
            return ISO2768[cls][i]
    return ISO2768[cls][-1]


def _near(d: float, table: dict[str, float], tol: float) -> str | None:
    best = min(table, key=lambda k: abs(table[k] - d))
    return best if abs(table[best] - d) <= tol else None


def _classify(d: float, process: str, callouts: list[dict]) -> dict[str, Any]:
    from fabrouter.callouts import MATCH

    for c in callouts:
        if abs(c.get("hole_dia", -1) - d) <= MATCH:
            what = (
                c.get("thread")
                or c.get("fit")
                or c.get("insert")
                or c.get("tolerance_mm")
            )
            return dict(
                role="already called out",
                suggestion=f"keep your callout ({what})",
                callout=None,
            )
    tap = _near(d, TAP_DRILL, 0.05)
    if tap:
        if process in PRINTED:
            return dict(
                role=f"tap-drill size for {tap}",
                suggestion=f"printed threads are weak: use a heat-set insert or a through bolt for {tap}",
                callout=None,
            )
        return dict(
            role=f"tapped {tap}",
            suggestion=f"thread {tap}, class 6H; no tolerance on the drill size",
            callout=dict(hole_dia=d, thread=tap),
        )
    clear = _near(d, CLEARANCE_DRILL, 0.15)
    seat = next((b for b in BEARING_SEATS if abs(b - d) <= 0.05), None)
    if seat and clear:
        return dict(role=f"a {BEARING_SEATS[seat]} bearing seat or {clear} clearance",
                    question=(f"Is the {d:g} mm hole a {BEARING_SEATS[seat]} bearing seat (call out H7 on it) or a "
                              f"clearance hole for {clear} (general tolerance)?"),
                    suggestion=None, callout=None)
    if clear:
        return dict(role=f"clearance for {clear}",
                    suggestion="general tolerance is enough: the screw has room by design (ISO 273)", callout=None)
    if seat:
        if process in PRINTED:
            return dict(role=f"likely a {BEARING_SEATS[seat]} bearing seat",
                        suggestion="a printed seat will not hold H7: print slightly undersize and ream, or machine it",
                        callout=None)
        return dict(role=f"likely a {BEARING_SEATS[seat]} bearing seat",
                    suggestion="H7 on this bore only (press or push fit for the bearing)",
                    callout=dict(hole_dia=d, fit="H7"))
    if abs(d - round(d)) < 0.01 and d >= 3 and process not in PRINTED:
        return dict(
            role="unknown",
            question=(
                f"Does a shaft, dowel pin or bearing go in the {d:g} mm hole? If so, "
                "call out a fit (H7) on it alone; if not, general tolerance is enough."
            ),
            suggestion=None,
            callout=None,
        )
    return dict(
        role="no mating part detected",
        suggestion="general tolerance is enough",
        callout=None,
    )


def advise(
    shape: cq.Shape,
    process: str,
    tolerance_mm: float | None = None,
    callouts: list[dict] | None = None,
) -> dict[str, Any]:
    """Tolerance advice for `shape` made by `process`. Returns the general tolerance to put in the title block,
    one entry per distinct hole size, callouts worth adding, questions for the designer, and whether a blanket
    `tolerance_mm` is tighter than the part needs."""
    from fabrouter.drawing import find_holes

    callouts = callouts or []
    standard, cls, why = GENERAL.get(process, GENERAL["cnc_milling"])
    bb = shape.BoundingBox()
    largest = max(bb.xlen, bb.ylen, bb.zlen)
    general_at_size = general_tol(largest, cls)
    groups: dict[float, int] = {}
    for h in find_holes(shape):
        d = round(h.diameter, 2)
        groups[d] = groups.get(d, 0) + 1
    holes, add, questions = [], [], []
    for d in sorted(groups):
        c = _classify(d, process, callouts)
        entry = dict(dia_mm=d, count=groups[d], role=c["role"])
        if c.get("suggestion"):
            entry["suggestion"] = c["suggestion"]
        if c.get("question"):
            entry["question"] = c["question"]
            questions.append(c["question"])
        if c.get("callout"):
            entry["callout"] = c["callout"]
            add.append(c["callout"])
        holes.append(entry)
    blanket = None
    if tolerance_mm is not None:
        tight = tolerance_mm < general_at_size
        blanket = dict(
            given_mm=tolerance_mm,
            general_for_this_size_mm=general_at_size,
            verdict=(
                "tighter than this part needs everywhere: put the general tolerance in the title "
                "block and tight values only on the features that mate"
            )
            if tight
            else "no tighter than the general tolerance; fine as a blanket value",
        )
    tight_features = [h for h in holes if h.get("callout") and "fit" in h["callout"]]
    note = f"General tolerances {standard} unless stated." + (
        " Fits and threads as called out."
        if add or any(h["role"] == "already called out" for h in holes)
        else ""
    )
    return dict(
        general_tolerance=dict(
            standard=standard,
            why=why,
            at_largest_size=dict(
                size_mm=round(largest, 1), plus_minus_mm=general_at_size
            ),
        ),
        holes=holes,
        callouts_to_add=add,
        questions=questions,
        blanket_tolerance=blanket,
        drawing_note=note,
        tight_features=len(tight_features),
    )

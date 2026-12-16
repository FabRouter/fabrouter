"""The bought hardware a part needs: screws for its tapped and clearance holes, heat-set inserts, and bearings
for its bearing seats, with sizes and the shortest standard screw that works. Read from the part's own holes
and callouts; nothing is guessed where it cannot be told (the mating part's thickness is unknown, so a screw
into a tapped hole gets a formula, not a length).
"""

from __future__ import annotations

from typing import Any

import cadquery as cq

from fabrouter.callouts import INSERT_HOLE, MATCH, PRINTED, TAP_DRILL
from fabrouter.features import CLEARANCE_DRILL
from fabrouter.tolerances import BEARING_SEATS

# ISO 4762 socket head cap screw lengths, mm.
SCREW_LENGTHS = (
    3,
    4,
    5,
    6,
    8,
    10,
    12,
    14,
    16,
    18,
    20,
    22,
    25,
    28,
    30,
    32,
    35,
    40,
    45,
    50,
    55,
    60,
    65,
    70,
    75,
    80,
    90,
    100,
    110,
    120,
    130,
    140,
    150,
)
# ISO 4032 nut height is about 0.8 d; ISO 7089 washer about 0.2 d (rounded up to keep a margin).
NUT_H, WASHER_H = 0.85, 0.2
BEARINGS = {
    16.0: "625 or 688 (16 mm OD)",
    22.0: "608 (8x22x7)",
    28.0: "6001 (12x28x8)",
    35.0: "6202 (15x35x11)",
}


def _size(name: str) -> float:
    return float(name[1:])


def _std_length(min_len: float) -> int | None:
    return next((n for n in SCREW_LENGTHS if n >= min_len - 1e-6), None)


def _near(d: float, table: dict[str, float], tol: float) -> str | None:
    best = min(table, key=lambda k: abs(table[k] - d))
    return best if abs(table[best] - d) <= tol else None


def bill(
    shape: cq.Shape, process: str, callouts: list[dict] | None = None
) -> dict[str, Any]:
    from fabrouter.drawing import find_holes

    callouts = callouts or []
    items: dict[tuple, dict] = {}
    notes: list[str] = []

    def add(key: tuple, **fields: Any) -> None:
        it = items.setdefault(key, dict(count=0, **fields))
        it["count"] += 1

    for h in find_holes(shape):
        d = h.diameter
        depth = h.depth or 0.0
        co = next(
            (c for c in callouts if abs(c.get("hole_dia", -1) - d) <= MATCH), None
        )
        if co and co.get("insert"):
            m = co["insert"]
            add(
                ("insert", m),
                item="heat-set insert",
                size=m,
                for_="threaded hole in a printed part",
                note=f"hole {d:g} mm; install with a soldering iron",
            )
            add(
                ("screw_tapped", m),
                item="socket head cap screw",
                size=m,
                length=f"mating part thickness + {round(2 * _size(m), 1):g} mm, rounded up to a stock length",
            )
            continue
        thread = (co or {}).get("thread")
        tap = None
        if thread:
            tap = thread.split("X")[0].split("x")[0]
        elif process not in PRINTED:
            tap = _near(d, TAP_DRILL, 0.05)
        if tap and d < _size(tap) - 0.05:
            eng = 1.5 * _size(tap)
            add(
                ("screw_tapped", tap),
                item="socket head cap screw",
                size=tap,
                length=f"mating part thickness + {eng:g} mm thread engagement, rounded up to a stock length",
            )
            continue
        clear = _near(d, CLEARANCE_DRILL, 0.15)
        if clear and h.thru and depth > 0:
            s = _size(clear)
            into_tapped = _std_length(depth + 1.5 * s)
            with_nut = _std_length(
                depth + (NUT_H + 2 * WASHER_H) * s + 2 * 0.15 * s + 1
            )
            add(
                ("screw_clear", clear, into_tapped, with_nut),
                item="socket head cap screw",
                size=clear,
                length=(
                    f"{into_tapped} mm into a tapped part (through {depth:g} mm + 1.5 x d engagement; never longer than "
                    f"the mating thread is deep, e.g. NEMA 17 motors are tapped about 4.5 mm), or "
                    f"{with_nut} mm with a nut and two washers"
                ),
                length_mm=into_tapped,
                length_with_nut_mm=with_nut,
            )
            continue
        seat = next((b for b in BEARINGS if abs(b - d) <= 0.05), None)
        if seat and not (clear and h.thru):
            add(
                ("bearing", seat),
                item="ball bearing",
                size=BEARINGS[seat],
                note=f"for the {d:g} mm seat",
            )
    out = []
    for it in items.values():
        it = dict(it)
        if "for_" in it:
            it["for"] = it.pop("for_")
        out.append(it)
    out.sort(key=lambda x: (x["item"], x["size"]))
    if any(x["item"] == "socket head cap screw" for x in out):
        notes.append(
            "Screws assume ISO 4762 socket head cap screws; use stainless (A2) outdoors or near water."
        )
    if process in PRINTED and any(
        _near(h.diameter, TAP_DRILL, 0.05) for h in find_holes(shape)
    ):
        notes.append(
            "Tap-drill sized holes in a printed part: threads cut into plastic strip easily; use "
            "heat-set inserts (add an insert callout) or through bolts."
        )
    return dict(items=out, notes=notes)


def scale(items: list[dict], quantity: int) -> list[dict]:
    """Counts for `quantity` parts."""
    return [
        dict(it, count=it["count"] * quantity, per_part=it["count"]) for it in items
    ]


__all__ = ["bill", "scale", "INSERT_HOLE"]

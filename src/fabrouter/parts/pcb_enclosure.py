"""FDM-printed open-top enclosure sized around a PCB, with screw bosses, up to 4 connector cutouts and an
optional matching lid (see pcb_enclosure_lid).

Process rules encoded (FDM):
- wall >= 1.2 mm (3 perimeters at 0.4 mm nozzle)
- boss outer diameter >= screw pilot + 2.4 mm
- screw pilot 2.5 mm for M3 thread-forming screws
- connector cutout must stay inside the wall above the floor

board_id picks a known board from boards.json and sets pcb_length/width, the boss pattern and up to 2
connector cutouts for it; any parameter also given explicitly (e.g. pcb_length) overrides that board's value.
0 (default) = none: use pcb_length/width/boss_* etc. directly, unchanged from before board_id existed.
Known ids (see boards.json for sources and exact overrides):
  1 = Raspberry Pi 5, 2 = Raspberry Pi 4 Model B, 3 = Raspberry Pi Zero 2 W.
An unknown board_id raises ValueError listing the known ids.

boss_spacing_x/boss_spacing_y: set these to the board's actual mounting-hole pitch (e.g. 58.0 and 49.0
for the Raspberry Pi 4/5 hole pattern) instead of deriving hole position from pcb_length/width -
hole_inset, for a board whose holes are not a simple symmetric inset from its outline. Leave at 0 (the
default) to keep the old hole_inset-derived behaviour.

boss_offset_x/boss_offset_y: shift the whole boss_spacing_x x boss_spacing_y pattern by this much (mm)
from the board/cavity centre, for a board whose hole pattern is not centred on its outline. Default 0
(centred, unchanged). A Raspberry Pi 4/5 (85 x 56 mm board, 58 x 49 mm hole pattern, M2.5, holes 3.5 mm
from one short edge and centred across the other axis) needs pcb_length=85, pcb_width=56,
boss_spacing_x=58, boss_spacing_y=49, boss_offset_x=-10, boss_offset_y=0, pilot_dia=2.1 (centring the
58 mm pattern on an 85 mm board would land it 3.5 mm shy of each end, not 3.5/23.5 mm as the real board
is drilled). board_id=1/2 sets all of this.

cutout_wall/cutout_offset/cutout_width/cutout_height: the original connector cutout. cutout_wall picks the
wall: 0 = +X (default, unchanged), 1 = -X, 2 = +Y, 3 = -Y. cutout_offset is measured along the wall (Y for
the X walls, X for the Y walls), same convention as before. cutout2_*/cutout3_*/cutout4_*: up to 3 more
cutouts, same 4 parameters each plus cutoutN_z (extra height, mm, above the standard connector height;
0 = same height as cutout_height's level). cutoutN_wall defaults to -1 (disabled, no cutout); set it to
0-3 to enable that cutout.

lid: 0 (default, unchanged: open-top, no lid bosses) or 1: adds 4 full-height corner screw-boss posts
(lid_inset mm in from each outer corner, lid_boss_dia outer, a lid_pilot_dia self-tap pilot hole) for a
matching flat lid made by the pcb_enclosure_lid template with the SAME parameters. The posts sit outside
the PCB's own footprint (checked: raises ValueError if wall/clearance/lid_boss_dia would put one on top of
the board) rather than inside the cavity, so they do not block the board or a connector cutout.
"""

from __future__ import annotations

import json
import pathlib

import cadquery as cq

_BOARDS_RAW: dict = json.loads(
    (pathlib.Path(__file__).parent.parent / "boards.json").read_text()
)
BOARDS: dict[int, dict] = {
    int(k): v for k, v in _BOARDS_RAW.items() if not k.startswith("_")
}

DEFAULTS: dict[str, float] = dict(
    pcb_length=70.0,
    pcb_width=50.0,
    pcb_thickness=1.6,
    clearance=1.5,
    hole_inset=3.5,
    standoff_height=5.0,
    component_height=15.0,
    wall=2.0,
    floor=2.0,
    pilot_dia=2.5,
    boss_dia=6.0,
    cutout_width=12.0,
    cutout_height=7.0,
    cutout_offset=0.0,
    cutout_wall=0.0,
    boss_spacing_x=0.0,
    boss_spacing_y=0.0,
    boss_offset_x=0.0,
    boss_offset_y=0.0,
    board_id=0.0,
    lid=0.0,
    lid_inset=1.0,
    lid_boss_dia=6.0,
    lid_pilot_dia=2.5,
    cutout2_wall=-1.0,
    cutout2_offset=0.0,
    cutout2_width=12.0,
    cutout2_height=7.0,
    cutout2_z=0.0,
    cutout3_wall=-1.0,
    cutout3_offset=0.0,
    cutout3_width=12.0,
    cutout3_height=7.0,
    cutout3_z=0.0,
    cutout4_wall=-1.0,
    cutout4_offset=0.0,
    cutout4_width=12.0,
    cutout4_height=7.0,
    cutout4_z=0.0,
)


def board_overrides(board_id: float) -> dict[str, float]:
    """The pcb_enclosure parameter overrides for board_id (0 = none/custom, the default). Raises ValueError
    listing the known ids if board_id is set but not found in boards.json."""
    bid = int(board_id)
    if bid == 0:
        return {}
    board = BOARDS.get(bid)
    if board is None:
        names = ", ".join(f"{k}={v['name']}" for k, v in sorted(BOARDS.items()))
        raise ValueError(
            f"unknown board_id {bid}; choose 0 (none/custom) or one of {names}"
        )
    return dict(board["overrides"])


def box_envelope(p: dict) -> tuple[float, float, float, float, float, float]:
    """Outer L, W, H, wall w, floor fl and cavity height in_H from a merged parameter dict. Shared by
    pcb_enclosure and pcb_enclosure_lid: call both with the SAME pcb_length/pcb_width/clearance/wall (and
    board_id) to get a matching L, W (H and in_H only matter to the box)."""
    w, fl = p["wall"], p["floor"]
    in_L = p["pcb_length"] + 2 * p["clearance"]
    in_W = p["pcb_width"] + 2 * p["clearance"]
    in_H = p["standoff_height"] + p["pcb_thickness"] + p["component_height"]
    L, W, H = in_L + 2 * w, in_W + 2 * w, in_H + fl
    return L, W, H, w, fl, in_H


def lid_boss_points(p: dict, L: float, W: float) -> list[tuple[float, float]]:
    """4 lid-screw boss centres, one at each outer corner (inset by lid_inset from the box's own, pre-fillet
    corner point): full-height corner posts fused to the outer wall there, so they stay outside the PCB's own
    footprint (which only comes as close as clearance + wall to that corner) and outside a connector cutout
    (which is centred on a wall, not at its corners), instead of floating loose inside the cavity."""
    li = p["lid_inset"]
    return [(sx * (L / 2 - li), sy * (W / 2 - li)) for sx in (-1, 1) for sy in (-1, 1)]


def _dist_to_rect(x: float, y: float, hx: float, hy: float) -> float:
    """Distance from (x, y) to the axis-aligned rectangle of half-extents (hx, hy) centred on the origin;
    0 if (x, y) is inside it."""
    dx, dy = max(abs(x) - hx, 0.0), max(abs(y) - hy, 0.0)
    return (dx * dx + dy * dy) ** 0.5


def _apply_cutout(
    body: cq.Workplane,
    name: str,
    *,
    L: float,
    W: float,
    H: float,
    w: float,
    in_L: float,
    in_W: float,
    z0: float,
    wall_id: float,
    width: float,
    height: float,
    offset: float,
    z_extra: float,
    disableable: bool,
) -> cq.Workplane:
    wall_id = int(wall_id)
    if disableable and wall_id == -1:
        return body
    if wall_id not in (0, 1, 2, 3):
        opts = (
            "-1 (disabled), 0 (+X), 1 (-X), 2 (+Y) or 3 (-Y)"
            if disableable
            else "0 (+X), 1 (-X), 2 (+Y) or 3 (-Y)"
        )
        raise ValueError(f"{name}_wall must be {opts}")
    if width <= 0 or height <= 0:
        return body
    z = z0 + z_extra
    on_x_wall = wall_id in (0, 1)
    span = in_W if on_x_wall else in_L
    if abs(offset) + width / 2 > span / 2 or z < 0 or z + height > H:
        raise ValueError(
            f"{name}: connector cutout does not fit in the {'end' if on_x_wall else 'side'} wall"
        )
    if on_x_wall:
        x0 = L / 2 - w / 2 if wall_id == 0 else -(L / 2 - w / 2)
        cut = (
            cq.Workplane("XY")
            .box(w * 3, width, height, centered=(True, True, False))
            .translate((x0, offset, z))
        )
    else:
        y0 = W / 2 - w / 2 if wall_id == 2 else -(W / 2 - w / 2)
        cut = (
            cq.Workplane("XY")
            .box(width, w * 3, height, centered=(True, True, False))
            .translate((offset, y0, z))
        )
    return body.cut(cut)


def make(**overrides: float) -> cq.Workplane:
    board_defaults = board_overrides(overrides.get("board_id", DEFAULTS["board_id"]))
    p = {**DEFAULTS, **board_defaults, **overrides}
    L, W, H, w, fl, in_H = box_envelope(p)
    if w < 1.2 or fl < 1.2:
        raise ValueError("wall and floor must be >= 1.2 mm for FDM")
    if p["boss_dia"] < p["pilot_dia"] + 2.4:
        raise ValueError("boss_dia must be >= pilot_dia + 2.4 mm")
    in_L = p["pcb_length"] + 2 * p["clearance"]
    in_W = p["pcb_width"] + 2 * p["clearance"]
    outer = (
        cq.Workplane("XY")
        .box(L, W, H, centered=(True, True, False))
        .edges("|Z")
        .fillet(min(3.0, w + 1))
    )
    cavity = (
        cq.Workplane("XY")
        .box(in_L, in_W, in_H, centered=(True, True, False))
        .edges("|Z")
        .fillet(1.0)
        .translate((0, 0, fl))
    )
    body = outer.cut(cavity)
    hx = (
        p["boss_spacing_x"] / 2
        if p["boss_spacing_x"] > 0
        else p["pcb_length"] / 2 - p["hole_inset"]
    )
    hy = (
        p["boss_spacing_y"] / 2
        if p["boss_spacing_y"] > 0
        else p["pcb_width"] / 2 - p["hole_inset"]
    )
    if not (0 < hx < p["pcb_length"] / 2) or not (0 < hy < p["pcb_width"] / 2):
        raise ValueError(
            "boss_spacing_x/boss_spacing_y must be > 0 and less than pcb_length/pcb_width"
        )
    ox, oy = p["boss_offset_x"], p["boss_offset_y"]
    pts = [(ox + x, oy + y) for x in (-hx, hx) for y in (-hy, hy)]
    if (
        ox or oy
    ):  # only this new knob is validated against the cavity; centred calls keep their old behaviour
        margin = p["boss_dia"] / 2
        if any(
            abs(x) + margin > in_L / 2 or abs(y) + margin > in_W / 2 for x, y in pts
        ):
            raise ValueError(
                "boss_offset_x/boss_offset_y puts the boss pattern outside the enclosure cavity"
            )
    bosses = (
        cq.Workplane("XY")
        .workplane(offset=fl)
        .pushPoints(pts)
        .circle(p["boss_dia"] / 2)
        .extrude(p["standoff_height"])
    )
    pilots = (
        cq.Workplane("XY")
        .workplane(offset=fl)
        .pushPoints(pts)
        .circle(p["pilot_dia"] / 2)
        .extrude(p["standoff_height"])
    )
    body = body.union(bosses).cut(pilots)

    z0 = fl + p["standoff_height"] + p["pcb_thickness"]
    for name, disableable in (
        ("cutout", False),
        ("cutout2", True),
        ("cutout3", True),
        ("cutout4", True),
    ):
        body = _apply_cutout(
            body,
            name,
            L=L,
            W=W,
            H=H,
            w=w,
            in_L=in_L,
            in_W=in_W,
            z0=z0,
            wall_id=p[f"{name}_wall"],
            width=p[f"{name}_width"],
            height=p[f"{name}_height"],
            offset=p[f"{name}_offset"],
            z_extra=p.get(f"{name}_z", 0.0),
            disableable=disableable,
        )

    if p["lid"]:
        lbd, lpd = p["lid_boss_dia"], p["lid_pilot_dia"]
        if lbd < lpd + 2.4:
            raise ValueError("lid_boss_dia must be >= lid_pilot_dia + 2.4 mm")
        if p["lid_inset"] >= L / 2 or p["lid_inset"] >= W / 2:
            raise ValueError("lid_inset too large for this box")
        lid_pts = lid_boss_points(p, L, W)
        r = lbd / 2
        pcb_hx, pcb_hy = p["pcb_length"] / 2, p["pcb_width"] / 2
        if any(_dist_to_rect(x, y, pcb_hx, pcb_hy) <= r for x, y in lid_pts):
            raise ValueError(
                "a lid boss (lid_boss_dia) would land on the PCB footprint at this wall/clearance; "
                "increase wall or clearance, or reduce lid_boss_dia or lid_inset"
            )
        # full-height corner posts (floor to rim), fused to the outer wall's own corner: NOT a free-standing
        # post inside the cavity (which would float, disconnected, if it did not touch the PCB) and NOT near
        # the PCB (checked above), so it is safe for the whole box height.
        lid_bosses = cq.Workplane("XY").pushPoints(lid_pts).circle(r).extrude(H)
        lid_pilots = cq.Workplane("XY").pushPoints(lid_pts).circle(lpd / 2).extrude(H)
        body = body.union(lid_bosses).cut(lid_pilots)
    return body


META = dict(
    process="fdm",
    material="PETG",
    finish="as printed",
    qty=2,
    tolerance_mm=0.3,
    name="pcb_enclosure",
    hollow=True,
)

LIMITATIONS: list[str] = [
    "Sized from the PCB (pcb_length/width + clearance), not from the outer box size",
    "board_id picks a known board (0 none/custom default, 1 Raspberry Pi 5, 2 Raspberry Pi 4 Model B, "
    "3 Raspberry Pi Zero 2 W; see boards.json for sources) and sets pcb_length/width, the boss pattern and "
    "its connector cutouts; any parameter also given overrides the board's value. Arduino Uno R3, Arduino "
    "Nano, ESP32-DevKitC V4 and Raspberry Pi Pico were left out: their official mechanical drawings did not "
    "yield verifiable numeric hole positions",
    "Open-top by default (lid=0); lid=1 adds 4 corner screw bosses and the matching pcb_enclosure_lid "
    "template makes the lid with the same parameters",
    "Up to 4 rectangular connector cutouts, any wall each (cutout_wall/cutout2_wall/cutout3_wall/"
    "cutout4_wall, 0=+X 1=-X 2=+Y 3=-Y; the extra 3 default to -1, disabled). A board preset's cutouts are "
    "generously sized and approximately placed, not an exact per-port offset: verify against the physical "
    "board before a tight-fitting cutout",
    "4 screw bosses: at the PCB's corner holes (hole_inset from each edge) by default, or at an explicit "
    "boss_spacing_x x boss_spacing_y pitch (e.g. 58 x 49 for a Raspberry Pi 4/5), optionally shifted off "
    "centre with boss_offset_x/boss_offset_y (Pi 4/5 holes sit 3.5 mm from one short edge, not centred)",
    "Material is PETG (FDM) only",
]

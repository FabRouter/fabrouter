"""Mounting patterns of common off-the-shelf parts (stepper motors, fans, bearings, aluminium extrusion,
single-board computers), so an agent places real dimensions instead of guessing them. Used by the `mount`
feature (features.py) and listed by the `list_standard_parts` tool.

Every pattern is centred on (0, 0): a `mount` feature's x, y is the centre of the HOLE PATTERN (for boards
that is not the centre of the board outline; `outline_offset_mm` gives the outline centre relative to it).
Dimensions come from the standards and makers' mechanical drawings named in `source`; check the actual
part's datasheet before ordering metal.
"""

from __future__ import annotations

from typing import Any


def _square(spacing: float) -> list[list[float]]:
    h = spacing / 2
    return [[-h, -h], [h, -h], [h, h], [-h, h]]


def _rect(w: float, h: float) -> list[list[float]]:
    return [[-w / 2, -h / 2], [w / 2, -h / 2], [w / 2, h / 2], [-w / 2, h / 2]]


# screws: ISO metric size for clearance holes; center_dia_mm: a central opening (motor pilot, fan airflow,
# bearing housing bore); center_fit: ISO fit for that opening (a bearing seat).
PARTS: dict[str, dict[str, Any]] = {
    "nema14": dict(
        kind="stepper motor",
        screws="M3",
        holes=_square(26.0),
        center_dia_mm=22.5,
        outline_mm=[35.2, 35.2],
        source="NEMA ICS 16 frame 14",
        notes="center opening clears the 22 mm pilot and shaft",
    ),
    "nema17": dict(
        kind="stepper motor",
        screws="M3",
        holes=_square(31.0),
        center_dia_mm=22.5,
        outline_mm=[42.3, 42.3],
        source="NEMA ICS 16 frame 17",
        notes="center opening clears the 22 mm pilot and 5 mm shaft",
    ),
    "nema23": dict(
        kind="stepper motor",
        screws="M5",
        holes=_square(47.14),
        center_dia_mm=38.6,
        outline_mm=[56.4, 56.4],
        source="NEMA ICS 16 frame 23",
        notes="center opening clears the 38.1 mm pilot",
    ),
    "fan_30mm": dict(
        kind="fan",
        screws="M3",
        holes=_square(24.0),
        center_dia_mm=28.0,
        outline_mm=[30.0, 30.0],
        source="common 30 mm fan frame",
    ),
    "fan_40mm": dict(
        kind="fan",
        screws="M3",
        holes=_square(32.0),
        center_dia_mm=38.0,
        outline_mm=[40.0, 40.0],
        source="common 40 mm fan frame",
    ),
    "fan_60mm": dict(
        kind="fan",
        screws="M4",
        holes=_square(50.0),
        center_dia_mm=57.0,
        outline_mm=[60.0, 60.0],
        source="common 60 mm fan frame",
    ),
    "fan_80mm": dict(
        kind="fan",
        screws="M4",
        holes=_square(71.5),
        center_dia_mm=76.0,
        outline_mm=[80.0, 80.0],
        source="common 80 mm fan frame",
    ),
    "fan_120mm": dict(
        kind="fan",
        screws="M4",
        holes=_square(105.0),
        center_dia_mm=115.0,
        outline_mm=[120.0, 120.0],
        source="common 120 mm fan frame",
    ),
    "bearing_608": dict(
        kind="ball bearing seat (8x22x7)",
        screws=None,
        holes=[],
        center_dia_mm=22.0,
        center_fit="H7",
        outline_mm=[22.0, 22.0],
        width_mm=7.0,
        source="ISO 15, 608",
    ),
    "bearing_625": dict(
        kind="ball bearing seat (5x16x5)",
        screws=None,
        holes=[],
        center_dia_mm=16.0,
        center_fit="H7",
        outline_mm=[16.0, 16.0],
        width_mm=5.0,
        source="ISO 15, 625",
    ),
    "bearing_688": dict(
        kind="ball bearing seat (8x16x5)",
        screws=None,
        holes=[],
        center_dia_mm=16.0,
        center_fit="H7",
        outline_mm=[16.0, 16.0],
        width_mm=5.0,
        source="ISO 15, 688",
    ),
    "bearing_6001": dict(
        kind="ball bearing seat (12x28x8)",
        screws=None,
        holes=[],
        center_dia_mm=28.0,
        center_fit="H7",
        outline_mm=[28.0, 28.0],
        width_mm=8.0,
        source="ISO 15, 6001",
    ),
    "bearing_6202": dict(
        kind="ball bearing seat (15x35x11)",
        screws=None,
        holes=[],
        center_dia_mm=35.0,
        center_fit="H7",
        outline_mm=[35.0, 35.0],
        width_mm=11.0,
        source="ISO 15, 6202",
    ),
    "extrusion_2020": dict(
        kind="aluminium extrusion, 6 mm slot",
        screws="M5",
        holes=[[0.0, 0.0]],
        outline_mm=[20.0, 20.0],
        source="20 mm B-type profile",
        notes="one M5 screw into a T-nut; place the hole over the slot centre line",
    ),
    "extrusion_2040": dict(
        kind="aluminium extrusion, 6 mm slot",
        screws="M5",
        holes=[[-10.0, 0.0], [10.0, 0.0]],
        outline_mm=[40.0, 20.0],
        source="20 mm B-type profile",
        notes="two M5 screws, one per slot (20 mm apart)",
    ),
    "extrusion_3030": dict(
        kind="aluminium extrusion, 8 mm slot",
        screws="M6",
        holes=[[0.0, 0.0]],
        outline_mm=[30.0, 30.0],
        source="30 mm B-type profile",
        notes="one M6 screw into a T-nut",
    ),
    "raspberry_pi_4": dict(
        kind="single-board computer",
        screws="M2.5",
        holes=_rect(58.0, 49.0),
        outline_mm=[85.0, 56.0],
        outline_offset_mm=[10.0, 0.0],
        source="Raspberry Pi 4 Model B mechanical drawing",
    ),
    "raspberry_pi_5": dict(
        kind="single-board computer",
        screws="M2.5",
        holes=_rect(58.0, 49.0),
        outline_mm=[85.0, 56.0],
        outline_offset_mm=[10.0, 0.0],
        source="Raspberry Pi 5 mechanical drawing",
    ),
    "raspberry_pi_zero": dict(
        kind="single-board computer",
        screws="M2.5",
        holes=_rect(58.0, 23.0),
        outline_mm=[65.0, 30.0],
        outline_offset_mm=[0.0, 0.0],
        source="Raspberry Pi Zero mechanical drawing",
    ),
    "arduino_uno": dict(
        kind="microcontroller board",
        screws="M3",
        holes=[[-20.32, -24.13], [-19.05, 24.13], [31.75, -19.05], [31.75, 8.89]],
        outline_mm=[68.6, 53.3],
        outline_offset_mm=[0.0, 0.0],
        source="Arduino Uno Rev3 board drawing (hole positions about the board centre)",
        notes="the Uno's holes are 3.2 mm; M3 screws fit",
    ),
}


def get(name: Any) -> dict[str, Any]:
    if not isinstance(name, str) or name.strip().lower() not in PARTS:
        raise ValueError(f"part must be one of {sorted(PARTS)} (list_standard_parts)")
    return PARTS[name.strip().lower()]


def catalogue() -> list[dict[str, Any]]:
    """Every standard part, for list_standard_parts: name, kind, screw size, hole positions about the pattern
    centre, central opening, outline and source."""
    out = []
    for name, p in PARTS.items():
        entry = dict(
            name=name,
            kind=p["kind"],
            screws=p.get("screws"),
            holes_mm=p["holes"],
            center_dia_mm=p.get("center_dia_mm"),
            outline_mm=p["outline_mm"],
            source=p["source"],
        )
        for k in ("center_fit", "width_mm", "outline_offset_mm", "notes"):
            if k in p:
                entry[k] = p[k]
        out.append(entry)
    return out

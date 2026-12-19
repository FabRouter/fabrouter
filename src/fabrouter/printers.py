"""Home and desktop FDM printers, for checking a part against the printer it will actually be printed on.

Each entry is the maker's published build volume (X, Y, Z in mm) and stock nozzle, from the maker's own spec
page (``source``). A printer can also be given by its numbers instead of a name.
"""

from __future__ import annotations

import re

DEFAULT_NOZZLE_MM = 0.4

# name -> dict(build_volume_mm=(x, y, z), nozzle_mm, source): read from each maker's spec page, Dec 2026.
# Only printers whose build volume could be read from the maker's own page are listed.
PRINTERS: dict[str, dict] = {
    "Bambu Lab A1 mini": dict(build_volume_mm=(180, 180, 180), nozzle_mm=0.4, source="https://us.store.bambulab.com/products/a1-mini"),
    "Bambu Lab A1": dict(build_volume_mm=(256, 256, 256), nozzle_mm=0.4, source="https://us.store.bambulab.com/products/a1"),
    "Bambu Lab P1P": dict(build_volume_mm=(256, 256, 256), nozzle_mm=0.4,
                          source="https://public-cdn.bambulab.com/store/bambulab-P1P-tech-specs.pdf"),
    "Bambu Lab P1S": dict(build_volume_mm=(256, 256, 256), nozzle_mm=0.4, source="https://us.store.bambulab.com/products/p1s"),
    "Bambu Lab P2S": dict(build_volume_mm=(256, 256, 256), nozzle_mm=0.4, source="https://us.store.bambulab.com/products/p2s"),
    "Bambu Lab X1 Carbon": dict(build_volume_mm=(256, 256, 256), nozzle_mm=0.4,
                                source="https://public-cdn.bambulab.com/store/bambulab-X1-carbon-tech-specs.pdf"),
    "Bambu Lab X1E": dict(build_volume_mm=(256, 256, 256), nozzle_mm=0.4,
                          source="https://cdn1.bambulab.com/x1e/spec/X1E%20Spec(EN).pdf"),
    # one nozzle: 325 x 320 mm; Bambu gives 325 or 320 mm height depending on the nozzle and page, so the lower
    "Bambu Lab H2D": dict(build_volume_mm=(325, 320, 320), nozzle_mm=0.4,
                          source="https://wiki.bambulab.com/en/h2/manual/max-printable-area"),
    "Bambu Lab H2S": dict(build_volume_mm=(340, 320, 340), nozzle_mm=0.4, source="https://us.store.bambulab.com/products/h2s"),
    "Prusa MINI+": dict(build_volume_mm=(180, 180, 180), nozzle_mm=0.4,
                        source="https://www.prusa3d.com/product/original-prusa-mini-semi-assembled-3d-printer-9/"),
    "Prusa MK4S": dict(build_volume_mm=(250, 210, 220), nozzle_mm=0.4,
                       source="https://www.prusa3d.com/product/original-prusa-mk4s/"),
    "Prusa CORE One": dict(build_volume_mm=(250, 220, 270), nozzle_mm=0.4,
                           source="https://www.prusa3d.com/product/prusa-core-one/"),
    "Prusa XL": dict(build_volume_mm=(360, 360, 360), nozzle_mm=0.4,
                     source="https://www.prusa3d.com/product/original-prusa-xl/"),
    "Creality K1 Max": dict(build_volume_mm=(300, 300, 300), nozzle_mm=0.4,
                            source="https://www.creality.com/products/creality-k1-max-3d-printer"),
    "Creality K2 Plus": dict(build_volume_mm=(350, 350, 350), nozzle_mm=0.4,
                             source="https://www.creality.com/products/creality-k2-plus-cfs-combo"),
}

# extra spellings people use for the same printer, after normalising (lower case, letters and digits only)
ALIASES: dict[str, str] = {
    "a1mini": "Bambu Lab A1 mini", "bambua1mini": "Bambu Lab A1 mini", "a1": "Bambu Lab A1",
    "bambua1": "Bambu Lab A1", "p1p": "Bambu Lab P1P", "p1s": "Bambu Lab P1S", "bambup1s": "Bambu Lab P1S",
    "p2s": "Bambu Lab P2S", "x1c": "Bambu Lab X1 Carbon", "x1carbon": "Bambu Lab X1 Carbon",
    "bambux1c": "Bambu Lab X1 Carbon", "x1e": "Bambu Lab X1E", "h2d": "Bambu Lab H2D", "h2s": "Bambu Lab H2S",
    "prusamini": "Prusa MINI+", "mini": "Prusa MINI+", "mk4s": "Prusa MK4S", "originalprusamk4s": "Prusa MK4S",
    "coreone": "Prusa CORE One", "prusacoreone": "Prusa CORE One", "xl": "Prusa XL", "prusaxlplus": "Prusa XL",
    "k1max": "Creality K1 Max", "k2plus": "Creality K2 Plus",
}

NUMBER_KEYS = ("bed_x_mm", "bed_y_mm", "height_mm")


def _key(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


def _lookup(name: str) -> str | None:
    k = _key(name)
    for printer in PRINTERS:
        if _key(printer) == k:
            return printer
    return ALIASES.get(k)


def names() -> list[str]:
    return sorted(PRINTERS)


def resolve(printer: str | dict | None) -> tuple[dict | None, dict | None]:
    """A printer name or ``{"bed_x_mm", "bed_y_mm", "height_mm", "nozzle_mm"?, "name"?}`` as
    ``({name, build_volume_mm, nozzle_mm, source}, None)``, or ``(None, {error, fix})``."""
    if printer is None:
        return None, None
    if isinstance(printer, str):
        found = _lookup(printer)
        if not found:
            return None, dict(
                error=f"unknown printer {printer!r}",
                fix=f"Use one of {names()}, or give the numbers: "
                '{"bed_x_mm": 256, "bed_y_mm": 256, "height_mm": 256, "nozzle_mm": 0.4}.',
            )
        spec = PRINTERS[found]
        return dict(
            name=found,
            build_volume_mm=list(spec["build_volume_mm"]),
            nozzle_mm=spec["nozzle_mm"],
            source=spec["source"],
        ), None
    if isinstance(printer, dict):
        name = printer.get("name")
        if name and not any(k in printer for k in NUMBER_KEYS):
            out, err = resolve(str(name))
            if out and printer.get("nozzle_mm") is not None:
                nozzle, err = _positive(printer, "nozzle_mm", 0.1, 2.0)
                out = None if err else dict(out, nozzle_mm=nozzle)
            return out, err
        nums = []
        for key in NUMBER_KEYS:
            value, err = _positive(printer, key, 10.0, 2000.0)
            if err:
                return None, err
            nums.append(value)
        nozzle = DEFAULT_NOZZLE_MM
        if printer.get("nozzle_mm") is not None:
            nozzle, err = _positive(printer, "nozzle_mm", 0.1, 2.0)
            if err:
                return None, err
        return dict(
            name=str(name or "your printer"),
            build_volume_mm=nums,
            nozzle_mm=nozzle,
            source="given by the caller",
        ), None
    return None, dict(
        error="printer must be a printer name or a dict of its numbers",
        fix='e.g. "Bambu Lab A1" or {"bed_x_mm": 220, "bed_y_mm": 220, "height_mm": 250}.',
    )


def _positive(
    d: dict, key: str, lo: float, hi: float
) -> tuple[float | None, dict | None]:
    try:
        value = float(d.get(key))
    except (TypeError, ValueError):
        return None, dict(
            error=f"printer.{key} is missing or not a number",
            fix=f"Give {key} in mm, between {lo:g} and {hi:g}.",
        )
    if not lo <= value <= hi:
        return None, dict(
            error=f"printer.{key} = {value:g} is out of range",
            fix=f"Give {key} in mm, between {lo:g} and {hi:g}.",
        )
    return value, None

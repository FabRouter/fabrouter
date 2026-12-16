"""Callouts: what a shop must do to a feature that the 3D model alone does not say. Threads (a tapped hole is
modelled at its tap-drill size), heat-set/threaded inserts (modelled at the insert's install diameter), fits
(a bearing bore at H7) and a tighter tolerance on one feature instead of the whole part. They flow into the
check, the drawing's hole table and the price."""

from __future__ import annotations

import re
from typing import Any

# ISO metric coarse: tap-drill diameter for each thread.
TAP_DRILL = {
    "M1.6": 1.25,
    "M2": 1.6,
    "M2.5": 2.05,
    "M3": 2.5,
    "M4": 3.3,
    "M5": 4.2,
    "M6": 5.0,
    "M8": 6.8,
    "M10": 8.5,
    "M12": 10.2,
    "M14": 12.0,
    "M16": 14.0,
    "M20": 17.5,
    "M24": 21.0,
}
# Heat-set insert holes for printed parts (typical, brand dependent).
INSERT_HOLE = {"M2": 3.2, "M2.5": 3.6, "M3": 4.0, "M4": 5.6, "M5": 6.4, "M6": 8.0}
FIT_RE = re.compile(r"^[A-Za-z]{1,2}\d{1,2}$")  # H7, G6, h6, js7 ...
THREAD_RE = re.compile(r"^(M\d+(?:\.\d+)?)(?:\s*[xX]\s*\d+(?:\.\d+)?)?$")
PRINTED = ("fdm", "sls_mjf")
MATCH = 0.05  # mm: a callout's hole_dia matches holes within this

# Minimum thread engagement (depth / nominal screw diameter) that holds under normal load without stripping
# or pulling loose (Fastenal/Engineers Edge/Shigley tapped-hole guidance): roughly 1xD into steel, 1.5xD into
# softer metals (aluminium, brass, copper), 2xD into plastic (printed or machined).
THREAD_ENGAGEMENT_RATIO = {"steel": 1.0, "aluminium": 1.5, "plastic": 2.0}
_PLASTIC_NAMES = (
    "abs",
    "petg",
    "pla",
    "nylon",
    "pa12",
    "pa6",
    "polycarb",
    "acetal",
    "delrin",
    "pom",
    "plastic",
    "polymer",
)


def _engagement_ratio(material: str | None, process: str) -> float:
    if process in PRINTED:
        return THREAD_ENGAGEMENT_RATIO["plastic"]
    m = (material or "").lower()
    if any(k in m for k in ("steel", "iron")):
        return THREAD_ENGAGEMENT_RATIO["steel"]
    if any(k in m for k in _PLASTIC_NAMES):
        return THREAD_ENGAGEMENT_RATIO["plastic"]
    return THREAD_ENGAGEMENT_RATIO[
        "aluminium"
    ]  # aluminium/brass/copper/unspecified: the common CNC default


def is_clearance(c: dict) -> bool:
    """A 'thread' callout whose modelled hole is at or above the screw's own nominal diameter is a clearance
    hole (the shank passes through), not a tapped one: only a hole at (about) the tap-drill size is actually
    threaded. A plain-English size like "M4" on a Ø4.5 hole means "drill it for an M4 screw to pass", not
    "tap M4 into a 4.5 mm hole"."""
    return "thread" in c and c["hole_dia"] >= float(c["size"][1:]) - 0.05


def normalize(raw: Any) -> tuple[list[dict], str | None]:
    """Validate callouts. Each is one of:
    {"hole_dia": 2.5, "thread": "M3x0.5", "depth_mm"?: 6}   threaded hole (modelled at tap-drill size)
    {"hole_dia": 22, "fit": "H7"}                             fit on a bore
    {"hole_dia": 4.0, "insert": "M3"}                         heat-set/threaded insert (modelled at its
                                                               install diameter)
    {"feature": "pocket depth 1.0", "tolerance_mm": 0.05}     tighter tolerance on one feature
    Optional "note" on any. Returns (callouts, error)."""
    if raw is None:
        return [], None
    if not isinstance(raw, list) or len(raw) > 100:
        return [], "callouts must be a list (at most 100)"
    out = []
    for i, c in enumerate(raw):
        if not isinstance(c, dict):
            return [], f"callout {i} must be an object"
        note = c.get("note")
        if note is not None and (not isinstance(note, str) or len(note) > 120):
            return [], f"callout {i}: note must be text under 120 characters"
        if "feature" in c:
            f, t = c.get("feature"), c.get("tolerance_mm")
            if not isinstance(f, str) or not 0 < len(f) <= 80:
                return (
                    [],
                    f"callout {i}: feature must be a short description, e.g. 'pocket depth 1.0'",
                )
            if (
                isinstance(t, bool)
                or not isinstance(t, (int, float))
                or not 0.001 <= t <= 5
            ):
                return [], f"callout {i}: tolerance_mm must be a number from 0.001 to 5"
            out.append(dict(feature=f.strip(), tolerance_mm=float(t), note=note))
            continue
        d = c.get("hole_dia")
        if (
            isinstance(d, bool)
            or not isinstance(d, (int, float))
            or not 0.3 <= d <= 500
        ):
            return [], f"callout {i}: hole_dia must be the modelled hole diameter in mm"
        if "thread" in c:
            m = THREAD_RE.match(str(c["thread"]).strip().upper().replace("×", "X"))
            if not m:
                return (
                    [],
                    f"callout {i}: thread must look like 'M3' or 'M3x0.5' (ISO metric)",
                )
            depth = c.get("depth_mm")
            if depth is not None and (
                isinstance(depth, bool)
                or not isinstance(depth, (int, float))
                or not 0 < depth <= 500
            ):
                return [], f"callout {i}: depth_mm must be a positive number"
            out.append(
                dict(
                    hole_dia=float(d),
                    thread=re.sub(r"\s+", "", m.group(0)).replace("X", "x"),
                    size=m.group(1),
                    depth_mm=depth,
                    note=note,
                )
            )
        elif "insert" in c:
            m = THREAD_RE.match(str(c["insert"]).strip().upper().replace("×", "X"))
            if not m:
                return (
                    [],
                    f"callout {i}: insert must look like 'M3' (the screw size it takes)",
                )
            out.append(dict(hole_dia=float(d), insert=m.group(1), note=note))
        elif "fit" in c:
            fit = str(c["fit"]).strip()
            if not FIT_RE.match(fit):
                return [], f"callout {i}: fit must be an ISO fit like 'H7'"
            out.append(dict(hole_dia=float(d), fit=fit, note=note))
        else:
            return (
                [],
                f"callout {i}: give thread, fit, insert, or feature + tolerance_mm",
            )
    return out, None


def spec_for(diameter: float, callouts: list[dict]) -> str:
    """Hole-table text for a hole of this diameter, e.g. 'M3x0.5 TAP' or 'H7'."""
    for c in callouts:
        if "hole_dia" in c and abs(c["hole_dia"] - diameter) <= MATCH:
            if "thread" in c:
                if is_clearance(c):
                    return f"{c['thread']} CLEARANCE"
                return f"{c['thread']} TAP" + (
                    f" {c['depth_mm']:g} DP" if c.get("depth_mm") else ""
                )
            if "insert" in c:
                return f"{c['insert']} INSERT"
            return c["fit"]
    return ""


# Geometric (GD&T) characteristics are a zone the feature must stay within, not a plus/minus around a
# nominal value: "FLATNESS 0.05" is correct, "FLATNESS 0.05 ±0.05" states a tolerance on the tolerance.
_GDT_RE = re.compile(
    r"\b(flatness|straightness|circularity|cylindricity|profile|perpendicularity|"
    r"parallelism|angularity|position|concentricity|symmetry|total runout|runout)\b"
)


def drawing_notes(callouts: list[dict]) -> list[str]:
    notes = []
    for c in callouts:
        if "feature" not in c:
            continue
        feature = c["feature"].upper()
        tol = f"{c['tolerance_mm']:g}"
        gdt = bool(_GDT_RE.search(c["feature"].lower()))
        if gdt and feature.endswith(
            tol
        ):  # e.g. feature already says "flatness 0.05": don't repeat the number
            notes.append(f"CRITICAL: {feature}")
        else:
            notes.append(f"CRITICAL: {feature} {'' if gdt else '±'}{tol}")
    notes += [f"NOTE: {c['note'].upper()}" for c in callouts if c.get("note")]
    return notes


def check(
    callouts: list[dict],
    holes: list,
    process: str,
    min_tol: float,
    material: str | None = None,
) -> tuple[list[dict], dict]:
    """Issues for the callouts against the modelled holes and the process, plus the extra shop operations they
    mean (for pricing). Also suggests a thread callout when holes are exactly tap-drill size."""
    issues: list[dict] = []
    ops = dict(taps=0, reams=0, tight_features=0, inserts=0)

    def hits(d: float) -> list:
        return [h for h in holes if abs(h.diameter - d) <= MATCH]

    for c in callouts:
        if "feature" in c:
            if c["tolerance_mm"] < min_tol:
                ops["tight_features"] += 1
                issues.append(
                    dict(
                        code="FEATURE_TOLERANCE_TIGHT",
                        severity="warning",
                        value_mm=c["tolerance_mm"],
                        message=f"'{c['feature']}' at ±{c['tolerance_mm']:g} is tighter than typical "
                        f"±{min_tol:g} for {process}.",
                        fix="Keep it only if it matters; it adds machining and inspection time.",
                    )
                )
            continue
        found = hits(c["hole_dia"])
        if not found:
            issues.append(
                dict(
                    code="CALLOUT_NO_MATCH",
                    severity="warning",
                    value_mm=c["hole_dia"],
                    message=f"No Ø{c['hole_dia']:g} hole in the model for the callout "
                    f"{c.get('thread') or c.get('insert') or c.get('fit')}.",
                    fix="Use the modelled hole diameter (a tapped hole is modelled at tap-drill size).",
                )
            )
            continue
        loc = list(found[0].center)
        if "thread" in c:
            if is_clearance(c):
                continue  # Ø at or above nominal: the shank passes through, nothing is tapped here
            ops["taps"] += len(found)
            want = TAP_DRILL.get(c["size"])
            if process in PRINTED:
                ins = INSERT_HOLE.get(c["size"])
                issues.append(
                    dict(
                        code="THREAD_IN_PRINT",
                        severity="warning",
                        location_mm=loc,
                        count=len(found),
                        message=f"{c['thread']} threads in a printed part strip easily.",
                        fix=f"Use heat-set inserts (hole about Ø{ins:g})"
                        if ins
                        else "Use heat-set inserts or nuts instead of printed threads.",
                    )
                )
            elif want and abs(c["hole_dia"] - want) > 0.15:
                issues.append(
                    dict(
                        code="THREAD_DRILL_MISMATCH",
                        severity="warning",
                        location_mm=loc,
                        value_mm=c["hole_dia"],
                        message=f"{c['size']} is tapped from a Ø{want:g} drill, but the hole is "
                        f"Ø{c['hole_dia']:g}.",
                        fix=f"Model the hole at Ø{want:g} (tap drill) and keep the {c['thread']} callout.",
                    )
                )
            nominal = float(c["size"][1:])
            depth = c.get("depth_mm") or found[0].depth
            ratio = _engagement_ratio(material, process)
            if nominal > 0 and depth < ratio * nominal - 1e-6:
                issues.append(
                    dict(
                        code="THREAD_SHALLOW",
                        severity="warning",
                        location_mm=loc,
                        value_mm=round(depth, 3),
                        count=len(found),
                        message=f"{c['thread']} engages only {depth:g} mm of thread "
                        f"({depth / nominal:.1f}xD); less than about {ratio:g}xD "
                        f"({ratio * nominal:.1f} mm) typically holds in "
                        f"{material or 'this material'}.",
                        fix="Use a thicker boss, a heat-set insert or helicoil, or a through bolt "
                        "and nut instead of a shallow blind tap.",
                    )
                )
        elif "insert" in c:
            ops["inserts"] += len(found)
            want = INSERT_HOLE.get(c["insert"])
            if want and abs(c["hole_dia"] - want) > 0.15:
                issues.append(
                    dict(
                        code="INSERT_HOLE_MISMATCH",
                        severity="warning",
                        location_mm=loc,
                        value_mm=c["hole_dia"],
                        message=f"{c['insert']} heat-set/threaded insert installs into about Ø{want:g}, "
                        f"but the hole is Ø{c['hole_dia']:g}.",
                        fix=f"Model the hole at Ø{want:g} (the insert's install diameter) and keep the "
                        f"{c['insert']} callout.",
                    )
                )
        else:
            ops["reams"] += len(found)
            if process in PRINTED or process == "laser_cut_bend":
                issues.append(
                    dict(
                        code="FIT_NOT_HELD",
                        severity="warning",
                        location_mm=loc,
                        count=len(found),
                        message=f"An {c['fit']} fit (a few hundredths of a mm) is beyond {process}.",
                        fix="Machine or ream the bore, or make the part by CNC.",
                    )
                )
    called = {round(c["hole_dia"], 2) for c in callouts if "hole_dia" in c}
    if process not in PRINTED:
        for size, drill in TAP_DRILL.items():
            if abs(drill - round(drill)) < 1e-6:
                # A hole exactly on a whole millimetre (M6->5, M14->12, M16->14, M24->21) is far more often a
                # generic clearance hole, bearing bore, shaft/motor bore or dowel hole than a coincidentally
                # modelled tap drill: round numbers are what a designer reaches for by default. The non-round
                # tap-drill sizes (M3->2.5, M4->3.3, M5->4.2, M8->6.8, M10->8.5, M12->10.2, M20->17.5) are specific
                # enough that matching one is a real signal, not noise. Example that motivated this: a plain 12 mm
                # motor/bearing bore was flagged "M14 tap-drill size" (false positive).
                continue
            cand = [
                h
                for h in holes
                if abs(h.diameter - drill) <= 0.02
                and round(h.diameter, 2) not in called
            ]
            if cand:
                issues.append(
                    dict(
                        code="THREAD_CANDIDATE",
                        severity="info",
                        location_mm=list(cand[0].center),
                        count=len(cand),
                        value_mm=drill,
                        message=f"{len(cand)} Ø{drill:g} hole(s) are {size} tap-drill size.",
                        fix=f'If they are threaded, add callouts=[{{"hole_dia": {drill:g}, '
                        f'"thread": "{size}"}}] so the drawing says so; otherwise a shop drills '
                        "them plain.",
                    )
                )
    return issues, ops

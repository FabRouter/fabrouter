"""Instant rough price estimates: a transparent cost model, not a quote.

price = per-order setup (programming, fixturing, machine prep) / quantity
      + material (stock or powder, with waste)
      + machine time x regional hourly rate
      + small per-feature extras (bends, pierces)
      x difficulty multipliers from the manufacturability check (setups, tight tolerance, tiny radii, deep holes)

Every rate is a (low, high) band, so the answer is a range. Sources for the bands: machine-hour rates by country
(vendor blogs, 2026: US $75-250/h CNC, DE $70-160, CN $30-90, India Rs 600-1,800); published online-service prices
used as sanity anchors (MakerVerse 7075 L-bracket EUR 107 for 1 / EUR 74 each for 10; RapidDirect aluminium
prototype $180 for 1, $50-60 each for 10; SendCutSend 1.6 mm aluminium bent part $70 for 1, $32 each for 10;
UK MJF PA12 about GBP 0.20/cm3). Real quotes vary by +-50% or more with geometry, finish, material stock and shop load.

Calibrated 2026-12-15 against 29 instant quotes for 8 test parts (Xometry, JLCCNC, JLC3DP, Craftcloud, Makenica,
TensorCut, Thingbits; proof/quote_check): printing is priced per region and process because Indian FDM is far
cheaper and Indian SLS/MJF dearer than one print factor allowed; powder-bed sites price per part with no batch
discount; a bent part carries a press-brake setup; aluminium roughs faster than first assumed.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass

import cadquery as cq
from fabrouter.circles import full_circles
from fabrouter.once import per_shape, volume

RATES_AS_OF = "2026-12-15"


@dataclass(frozen=True)
class Region:
    name: str
    currency: str
    per_usd: float  # local currency per USD (fixed, for display; dated RATES_AS_OF)
    cnc: tuple[float, float]  # machine + operator, local currency per hour
    laser: tuple[float, float]
    material: float  # material price factor vs US
    fdm_factor: float  # FDM service price factor vs US
    sls_factor: float  # powder-bed (SLS/MJF) service price factor vs US
    setup_factor: float  # programming / admin labour factor vs US
    minimum: tuple[
        float, float, float
    ]  # order minimum, local currency: (machining, sheet, print)
    lead_days: dict
    # injection mould (tooling) price factor vs US. Vendor claims only: China 20-80% below US (no neutral source),
    # India 20-35% above China (Zetwerk, Dec 2026)
    mould_factor: float = 1.0


US_LEAD = dict(
    cnc_milling=(5, 12),
    cnc_turning=(5, 12),
    laser_cut_bend=(3, 8),
    sls_mjf=(4, 8),
    fdm=(2, 6),
    injection_moulding=(10, 20),  # aluminium tool to first parts: Fictiv T1 10-21 days, Xometry ~3 weeks typical
)
IN_LEAD = dict(
    cnc_milling=(3, 8),
    cnc_turning=(3, 8),
    laser_cut_bend=(3, 7),
    sls_mjf=(4, 8),
    fdm=(2, 5),
    injection_moulding=(15, 30),  # no sourced India figure: assumed like China
)
CN_LEAD = dict(
    cnc_milling=(7, 15),
    cnc_turning=(7, 15),
    laser_cut_bend=(6, 12),
    sls_mjf=(5, 10),
    fdm=(5, 10),
    injection_moulding=(15, 30),  # PCBWay "moulds in 15 days", ICOMold 15-30 days
)
REGIONS = {
    "US": Region(
        name="United States / Canada",
        currency="USD",
        per_usd=1.0,
        cnc=(60, 150),
        laser=(90, 180),
        material=1.0,
        fdm_factor=1.0,
        sls_factor=1.0,
        setup_factor=1.0,
        minimum=(30, 15, 15),
        lead_days=US_LEAD,
    ),
    "EU": Region(
        name="Europe / UK",
        currency="EUR",
        per_usd=0.92,
        cnc=(65, 130),
        laser=(80, 160),
        material=1.0,
        fdm_factor=0.95,
        sls_factor=0.95,
        setup_factor=0.95,
        minimum=(30, 15, 15),
        lead_days=US_LEAD,
        mould_factor=0.95,
    ),
    "CN": Region(
        name="China",
        currency="USD",
        per_usd=1.0,
        cnc=(25, 60),
        laser=(30, 70),
        material=0.8,
        fdm_factor=0.45,
        sls_factor=0.3,
        setup_factor=0.35,
        minimum=(15, 5, 2),
        lead_days=CN_LEAD,
        mould_factor=0.6,
    ),
    "IN": Region(
        name="India",
        currency="INR",
        per_usd=85.0,
        cnc=(700, 1800),
        laser=(900, 2200),
        # 0.55, not 0.85 (was overpriced 2026-12-15: India stock steel/aluminium at 0.85 worked out to roughly
        # Rs 500-1,000/kg for 6061, Rs 1,200+/kg once laser nesting waste is counted in, against small-lot retail
        # listings of roughly Rs 275-480/kg for 6061 sheet/bar (IndiaMART, Dec 2026) and a Q1 2026 wholesale
        # estimate of Rs 395-475/kg with a 35-70% markup under 500 kg (oceanplayer.com); mild steel plate is
        # Rs 50-85/kg bulk (OfBusiness/IndiaMART, 2026). 0.55 puts 6061 at about Rs 330-650/kg and mild steel at
        # about Rs 115-280/kg, in the small-lot-retail band. Assumption, not a lab measurement.
        material=0.55,
        fdm_factor=0.08,
        sls_factor=0.8,
        setup_factor=0.3,
        minimum=(800, 300, 50),
        lead_days=IN_LEAD,
        mould_factor=0.75,
    ),
}
EU = {
    "AT",
    "BE",
    "BG",
    "CH",
    "CY",
    "CZ",
    "DE",
    "DK",
    "EE",
    "ES",
    "FI",
    "FR",
    "GB",
    "GR",
    "HR",
    "HU",
    "IE",
    "IS",
    "IT",
    "LT",
    "LU",
    "LV",
    "MT",
    "NL",
    "NO",
    "PL",
    "PT",
    "RO",
    "SE",
    "SI",
    "SK",
    "UK",
}


def region_for(country: str | None) -> Region:
    c = (country or "US").strip().upper()[:2]
    if c in REGIONS:
        return REGIONS[c]
    if c in EU:
        return REGIONS["EU"]
    return REGIONS["US"]  # online services price most of the world like the US


@dataclass(frozen=True)
class Material:
    name: str
    density: float  # g/cm3
    usd_per_kg: tuple[float, float]  # small-quantity stock price
    mrr: float  # roughing removal rate, cm3/min (3-axis, typical small-shop)
    finish: float  # finishing rate, cm2/min
    laser_m_min: float  # laser cut speed at ~2 mm, m/min
    kind: str  # metal / plastic


MATERIALS = {  # density g/cm3, USD/kg small-qty stock, roughing cm3/min, finishing cm2/min, laser m/min @2mm
    "aluminium": Material("aluminium 6061", 2.70, (7, 14), 25, 25, 6, "metal"),
    "aluminium_5052": Material("aluminium 5052", 2.68, (6, 12), 25, 25, 6, "metal"),
    "aluminium_7075": Material("aluminium 7075", 2.81, (12, 22), 10, 20, 5, "metal"),
    "steel": Material("mild steel", 7.85, (2.5, 6), 3.5, 10, 4, "metal"),
    "stainless": Material("stainless steel 304", 8.0, (7, 14), 2, 6, 3, "metal"),
    "brass": Material("brass C360", 8.5, (12, 18), 9, 20, 2, "metal"),
    "copper": Material("copper", 8.96, (14, 22), 5, 12, 1.5, "metal"),
    "titanium": Material("titanium Ti-6Al-4V", 4.43, (45, 90), 1, 3, 2, "metal"),
    # CNC roughing/finishing rates for pom/nylon/abs are well above aluminium's (25/25): plastic stock cuts
    # with far lower cutting forces, so a small shop runs much higher feeds/speeds and skips coolant -- a CNC
    # acetal or nylon part should come out cheaper than the same part in aluminium, not priced the same (the
    # old values, copied from the FDM/SLS rows, made CNC plastic price almost identical to CNC metal).
    "pom": Material("POM (acetal)", 1.41, (12, 22), 45, 45, 0, "plastic"),
    "nylon": Material("PA12 nylon", 1.01, (60, 120), 35, 40, 0, "plastic"),
    "petg": Material("PETG", 1.27, (20, 35), 20, 30, 0, "plastic"),
    "pla": Material("PLA", 1.24, (18, 30), 20, 30, 0, "plastic"),
    "abs": Material("ABS", 1.04, (20, 35), 35, 40, 0, "plastic"),
    "peek": Material("PEEK", 1.30, (150, 300), 15, 22, 0, "plastic"),
    "pp": Material("polypropylene (PP)", 0.90, (8, 16), 40, 40, 0, "plastic"),
    "pc": Material("polycarbonate (PC)", 1.20, (25, 45), 30, 35, 0, "plastic"),
}
# Moulding resin, USD/kg of pellets. Low end: Xometry injection-moulding cost page, citing Rex Plastics data "as of
# 2020" (ABS $1.30/lb, PP $0.90, PE $1.20, PC $2.30, POM $2.20); high end allows for 2026 increases and small
# lots. Anything not listed is priced at (3, 6).
MOULD_RESIN_USD_KG = {
    "ABS": (2.9, 4.0),
    "polypropylene (PP)": (2.0, 3.0),
    "polycarbonate (PC)": (5.0, 6.5),
    "POM (acetal)": (4.8, 6.0),
    "PEEK": (80, 120),
}
KEYWORDS = [
    ("7075", "aluminium_7075"),
    ("5052", "aluminium_5052"),
    ("stainless", "stainless"),
    ("304", "stainless"),
    ("316", "stainless"),
    ("alumin", "aluminium"),
    ("6061", "aluminium"),
    ("brass", "brass"),
    ("copper", "copper"),
    ("titan", "titanium"),
    ("steel", "steel"),
    ("ms ", "steel"),
    ("pa12", "nylon"),
    ("nylon", "nylon"),
    ("pom", "pom"),
    ("delrin", "pom"),
    ("acetal", "pom"),
    ("petg", "petg"),
    ("pla", "pla"),
    ("abs", "abs"),
    ("asa", "abs"),
    ("tpu", "petg"),
    ("peek", "peek"),
    ("polyprop", "pp"),
    ("pp ", "pp"),
    ("polycarb", "pc"),
    ("pc ", "pc"),
]
# Which processes can actually use a material. Matched like KEYWORDS (first hit wins); unknown = any process.
MATERIAL_PROCESSES = [
    (
        "pa12",
        {"sls_mjf", "cnc_milling", "cnc_turning"},
    ),  # PA12 is a powder-bed material, not an FDM filament
    ("pa11", {"sls_mjf", "cnc_milling", "cnc_turning"}),
    ("tpu", {"sls_mjf", "fdm", "injection_moulding"}),
    ("nylon", {"sls_mjf", "fdm", "cnc_milling", "cnc_turning", "injection_moulding"}),
    ("petg", {"fdm"}),
    ("pla", {"fdm"}),
    ("asa", {"fdm"}),
    ("abs", {"fdm", "cnc_milling", "cnc_turning", "injection_moulding"}),
    ("pom", {"cnc_milling", "cnc_turning", "injection_moulding"}),
    ("delrin", {"cnc_milling", "cnc_turning", "injection_moulding"}),
    ("acetal", {"cnc_milling", "cnc_turning", "injection_moulding"}),
    ("peek", {"cnc_milling", "cnc_turning", "fdm", "injection_moulding"}),
    ("titan", {"cnc_milling", "cnc_turning"}),
    ("7075", {"cnc_milling", "cnc_turning"}),  # too crack-prone to bend
    ("alumin", {"cnc_milling", "cnc_turning", "laser_cut_bend"}),
    ("steel", {"cnc_milling", "cnc_turning", "laser_cut_bend"}),
    ("brass", {"cnc_milling", "cnc_turning", "laser_cut_bend"}),
    ("copper", {"cnc_milling", "cnc_turning", "laser_cut_bend"}),
    # after copper: "pp" is a substring of "copper"
    ("polyprop", {"injection_moulding", "cnc_milling", "cnc_turning"}),
    ("polycarb", {"injection_moulding", "cnc_milling", "cnc_turning"}),
    ("pp", {"injection_moulding", "cnc_milling", "cnc_turning"}),
    ("pc", {"injection_moulding", "cnc_milling", "cnc_turning"}),
]


def processes_for(material: str | None) -> set[str] | None:
    m = (material or "").lower()
    for kw, procs in MATERIAL_PROCESSES:
        if kw in m:
            return procs
    return None


DEFAULT_MATERIAL = dict(
    cnc_milling="aluminium",
    cnc_turning="aluminium",
    laser_cut_bend="steel",
    sls_mjf="nylon",
    fdm="petg",
    injection_moulding="abs",
)
# When material_class="plastic" is given but no material string, CNC needs a plastic default too (it does
# legitimately machine plastic stock): without this, "auto" + material_class "plastic" silently switched to
# aluminium the moment CNC was the cheapest/only process without capability warnings (e.g. a thread callout
# that pushes FDM/SLS out of contention).
DEFAULT_MATERIAL_PLASTIC = dict(
    cnc_milling="pom",
    cnc_turning="pom",
)


# What a buyer should know before using a material: heat, sunlight, water, food contact, load. Typical values; check
# the maker's datasheet for anything safety-relevant.
CAVEATS = {
    "PLA": [
        "Softens from about 55-60 C: not for cars in the sun, hot drinks or near motors.",
        "Brittle and creeps under steady load; not for structural or load-bearing clips.",
    ],
    "PETG": [
        "Softens from about 75-80 C.",
        "Printed parts are not food-safe as made: layer lines trap bacteria.",
    ],
    "ABS": [
        "Yellows and gets brittle in sunlight unless painted or coated.",
        "Softens from about 95-100 C.",
    ],
    "PA12 nylon": [
        "Absorbs some moisture, so sizes shift slightly in humid air.",
        "Holds load to roughly 80-95 C; grey and slightly porous unless dyed or sealed.",
    ],
    "mild steel": [
        "Rusts: specify a coating (powder coat, zinc plate, paint) unless it stays dry and oiled."
    ],
    "stainless steel 304": [
        "Pits in salt water and pool chemicals: use 316 for marine or chloride exposure."
    ],
    "aluminium 6061": [
        "Anodise for wear and corrosion resistance; bare aluminium scratches easily."
    ],
    "aluminium 7075": [
        "Very strong but not weldable and cracks if bent; poor in salt air unless anodised."
    ],
    "brass C360": ["Contains lead: not for drinking-water or food contact."],
    "copper": ["Tarnishes; soft, so threads and thin features damage easily."],
    "POM (acetal)": ["Very hard to glue or paint; great for gears and sliding parts."],
}
PROCESS_CAVEATS = {
    "fdm": [
        "FDM parts are weakest between layers: orient so the main load runs along the layers, not across them."
    ],
    "injection_moulding": [
        "Most of the cost is the mould, paid once: an aluminium mould typically lasts about 5,000-10,000 shots, a "
        "steel one 100,000+. Below a few hundred to a few thousand parts, 3D printing or CNC is usually cheaper.",
    ],
}


def caveats(material_name: str, process: str) -> list[str]:
    return [*CAVEATS.get(material_name, []), *PROCESS_CAVEATS.get(process, [])]


# Alloy numbers KEYWORDS already recognises specifically (6061, 5052, 7075 aluminium; 304, 316 stainless).
# A name carrying some OTHER 3-4 digit alloy number (e.g. "aluminium 1050", "steel 4140") still matches the
# generic "alumin"/"steel" keyword, but it names a specific alloy this model does not model separately --
# that must not be priced as if it were the given alloy with material_source "given"; it is a substitution.
_ALLOY_NUM_RE = re.compile(r"\b\d{3,4}\b")
_RECOGNISED_ALLOY_NUMBERS = frozenset(kw for kw, _ in KEYWORDS if kw[:1].isdigit())


def material_for(
    name: str | None, process: str, material_class: str | None = None
) -> tuple[Material, bool]:
    """(material, guessed). Unknown names fall back to the usual material for the process -- or, with
    material_class="plastic" and a CNC process, to a machinable plastic instead of aluminium (CNC does cut
    plastic stock; defaulting to metal there silently switches the material class the caller asked for)."""
    m = f"{(name or '').lower()} "
    for kw, key in KEYWORDS:
        if kw in m:
            unknown_alloy = any(
                n not in _RECOGNISED_ALLOY_NUMBERS for n in _ALLOY_NUM_RE.findall(m)
            )
            return MATERIALS[key], unknown_alloy
    default_key = (
        DEFAULT_MATERIAL_PLASTIC.get(process) if material_class == "plastic" else None
    )
    return MATERIALS[default_key or DEFAULT_MATERIAL[process]], True


@per_shape
def _bends(shape: cq.Shape, t: float) -> int:
    """A bend is a pair of coaxial partial cylinders (inner and outer) about one sheet thickness apart in radius.
    Rounded plate corners are single faces, so they are not counted."""
    from OCP.BRepAdaptor import BRepAdaptor_Surface

    cyls = []
    for f in shape.Faces():
        if f.geomType() != "CYLINDER":
            continue
        u0, u1, _, _ = f._uvBounds()
        if abs(u1 - u0) >= math.pi * 1.9:
            continue
        c = BRepAdaptor_Surface(f.wrapped).Cylinder()
        ax = c.Axis()
        d, o = ax.Direction(), ax.Location()
        cyls.append(((d.X(), d.Y(), d.Z()), (o.X(), o.Y(), o.Z()), c.Radius()))
    used, bends = set(), 0
    for a in range(len(cyls)):
        if a in used:
            continue
        da, oa, ra = cyls[a]
        for b in range(a + 1, len(cyls)):
            if b in used:
                continue
            db, ob, rb = cyls[b]
            if abs(abs(sum(x * y for x, y in zip(da, db))) - 1) > 1e-4:
                continue
            v = tuple(ob[k] - oa[k] for k in range(3))
            along = sum(v[k] * da[k] for k in range(3))
            off = math.sqrt(max(sum(x * x for x in v) - along * along, 0))
            if off < 1e-3 and 0.5 * t <= abs(ra - rb) <= 1.5 * t:
                used |= {a, b}
                bends += 1
                break
    return bends


@per_shape
def _holes(shape: cq.Shape) -> int:
    return len(full_circles(shape.Edges())) // 2


def _unfold_ok(shape: cq.Shape, t: float, bends: int) -> tuple[bool, str | None]:
    """True if this laser_cut_bend part's price can be trusted to reflect its real bend sequence: either
    _bends() above already found genuine bends, or the part is a plain flat blank (its volume matches one flat
    face times the thickness, same test as server._flat_plate_dxf). Anything else asks sheet.unfold() -- the
    same unfold build_part would run -- for an authoritative answer, so a bend sequence that _bends()'s coarse
    coaxial-cylinder search misses (e.g. a sharp corner with no matching inner radius) is not silently priced
    as if it were flat."""
    if bends:
        return True, None
    faces = [f for f in shape.Faces() if f.geomType() == "PLANE"]
    if faces:
        f = max(faces, key=lambda x: x.Area())
        vol = volume(shape)
        if vol and abs(vol - f.Area() * t) <= 0.05 * vol:
            return True, None  # a single flat blank: no bend to unfold
    try:
        from fabrouter import sheet

        face, info = sheet.unfold(shape, t)
        if face is not None:
            return True, None
        return False, info.get("reason", "unsupported geometry")
    except Exception as e:
        return False, f"{type(e).__name__}: {e}"


def _difficulty(
    report: dict | None,
) -> tuple[float, float, list[str], list[tuple[str, float, float]]]:
    """Cost multipliers (low, high) and the reasons, from the manufacturability check. Also returns each
    driver on its own (label, lo_factor, hi_factor), so a caller can rank which single driver -- if the
    design were changed to remove it -- would save the most, instead of only seeing the combined effect."""
    lo = hi = 1.0
    why = []
    drivers: list[tuple[str, float, float]] = []
    if not report:
        return lo, hi, why, drivers
    codes = {i["code"]: i for i in report.get("issues", [])}
    setups = report.get("facts", {}).get("setups_needed")
    if setups and setups > 2:
        f_lo, f_hi = 1 + 0.1 * (setups - 2), 1 + 0.2 * (setups - 2)
        lo, hi = lo * f_lo, hi * f_hi
        label = f"{setups} machining setups (each flip adds fixturing and handling)"
        why.append(label)
        drivers.append((label, f_lo, f_hi))
    if "TOLERANCE_TIGHT" in codes:
        lo, hi = lo * 1.2, hi * 1.5
        label = "tolerance tighter than standard (slower cuts, inspection)"
        why.append(label)
        drivers.append((label, 1.2, 1.5))
    if "SMALL_INTERNAL_RADIUS" in codes:
        lo, hi = lo * 1.1, hi * 1.3
        label = "internal radii under 1 mm need small, slow tools"
        why.append(label)
        drivers.append((label, 1.1, 1.3))
    if "DEEP_HOLE" in codes:
        lo, hi = lo * 1.05, hi * 1.15
        label = "deep holes need peck drilling or gun drills"
        why.append(label)
        drivers.append((label, 1.05, 1.15))
    if "UNDERCUT" in codes:
        lo, hi = lo * 1.3, hi * 2.0
        label = "undercuts need special cutters or 5-axis"
        why.append(label)
        drivers.append((label, 1.3, 2.0))
    if "OFF_AXIS_FEATURES" in codes:
        lo, hi = lo * 1.15, hi * 1.4
        label = (
            "off-axis holes or flats need live tooling or a second (milling) operation"
        )
        why.append(label)
        drivers.append((label, 1.15, 1.4))
    return lo, hi, why, drivers


def _lead_for_qty(lead: tuple[int, int] | None, q: int) -> tuple[int, int] | None:
    """Add queue/production days for a bigger batch: the base lead_days band is a single prototype's turnaround
    (fixturing + one run), and a shop still has to actually MAKE every extra piece before shipping any of
    them, on top of whatever else is in its queue. 2,000 CNC parts do not ship in the 3-8 days a single part
    does. Modelled as +1 business day per doubling past a 20-piece baseline (assumption: no vendor-quoted
    source for this curve, unlike the base lead_days bands)."""
    if not lead:
        return lead
    extra = max(math.log2(max(q, 1) / 20), 0)
    return (round(lead[0] + extra), round(lead[1] + 2 * extra))


def estimate(
    shape: cq.Shape,
    process: str,
    quantity: int = 1,
    country: str | None = None,
    material: str | None = None,
    report: dict | None = None,
    thickness: float | None = None,
    material_class: str | None = None,
) -> dict:
    """Rough price range per part and for the order, in the buyer's region currency."""
    reg = region_for(country)
    mat, guessed = material_for(material, process, material_class)
    warnings: list[str] = []
    allowed = processes_for(material)
    if material and not guessed and allowed is not None and process not in allowed:
        warnings.append(
            f"{material} is not made by {process}; priced as {MATERIALS[DEFAULT_MATERIAL[process]].name}. "
            f"{material} suits: {', '.join(sorted(allowed))}."
        )
        mat, guessed = MATERIALS[DEFAULT_MATERIAL[process]], True
    elif not material:
        in_class = f" in {material_class}" if material_class else ""
        warnings.append(
            f"No material given; priced as {mat.name}, the usual choice for {process}{in_class}. Say the "
            "material if the part must take heat, sun, load, chemicals or food contact."
        )
    elif guessed:
        warnings.append(
            f"'{material}' is not an alloy/grade this model has its own rates for; priced as {mat.name}."
        )
    q = max(int(quantity), 1)
    bb = shape.BoundingBox()
    dims = sorted((bb.xlen, bb.ylen, bb.zlen))
    vol = volume(shape) / 1000  # cm3
    area = shape.Area() / 100  # cm2
    usd = 1 / reg.per_usd
    # each component as (low, high) in local currency: setup is per order, the rest per part
    setup = material_cost = machine = extras = (0.0, 0.0)
    assumptions = []
    unfold_ok, unfold_reason = True, None
    if process in ("cnc_milling", "cnc_turning"):
        if process == "cnc_milling":
            stock = (bb.xlen + 4) * (bb.ylen + 4) * (bb.zlen + 4) / 1000
            facts = (report or {}).get("facts", {})
            setups = facts.get("setups_needed") or 2
            prog_h = (0.4 + 0.2 * setups, 0.8 + 0.4 * setups)
            handling_min = 6 * setups
        else:
            dia, length = (
                dims[1] + 3,
                dims[2] + 5,
            )  # round bar over the largest cross-section
            stock = math.pi * (dia / 2) ** 2 * length / 1000
            prog_h = (0.3, 1.0)
            handling_min = 4
        removed = max(stock - vol, 0)
        ops = (report or {}).get("facts", {}).get("callout_ops", {})
        cutting = (
            removed / mat.mrr
            + area / mat.finish
            + 0.5 * _holes(shape)
            + 0.6 * ops.get("taps", 0)
            + 1.0 * ops.get("reams", 0)
            + 4.0 * ops.get("tight_features", 0)
            + 8.0 * (report or {}).get("facts", {}).get("d_bores", 0)
        )  # broach or wire EDM
        # batches: cutting gets faster (tuned toolpaths, fixtures), loading much faster (bar feeder, pallets)
        minutes = cutting * max(q**-0.15, 0.5) + handling_min * max(q**-0.45, 0.1)
        # Tried decoupling programming hours from the shop's hourly rate (pricing the hours at their midpoint)
        # to narrow this component's band: it moved both ends too far for several real quotes in
        # proof/quote_check (A/JLCCNC x1, C/JLCCNC x10, C/Xometry x10 all landed outside), so the full (low,
        # high) x (low, high) pairing stays -- the wide band is tracking real shop-to-shop variance, not slack.
        setup = tuple(h * r for h, r in zip(prog_h, reg.cnc))  # programming + fixturing
        kg = stock * mat.density / 1000 * 1.15
        # stock bulk discount: only above the 100-pc calibration ceiling (proof/quote_check has no CNC quote
        # past qty=100), so this is unvalidated by a real quote -- exactly 1.0 at q<=100, leaving every
        # calibrated row untouched. Buying 500-2000+ pcs worth of bar/plate gets real per-kg leverage that a
        # flat per-part material cost ignores, which is why unit price barely moved from 20pc to 500pc.
        bulk = max(1 - 0.15 * math.log10(q / 100), 0.7) if q > 100 else 1.0
        material_cost = tuple(
            kg * p * reg.material / usd * bulk for p in mat.usd_per_kg
        )
        machine = tuple(minutes / 60 * r for r in reg.cnc)
        assumptions.append(
            f"stock {stock:.0f} cm3, about {minutes:.0f} machine-minutes per part"
        )
    elif process == "laser_cut_bend":
        t = (
            thickness
            or (report or {}).get("facts", {}).get("sheet_thickness_mm")
            or dims[0]
        )
        t = max(t, 0.3)
        sheet_area = vol * 1000 / t / 100  # cm2 of sheet; exact for constant thickness
        cut_m = (
            max(area - 2 * sheet_area, 0) * 100 / t / 1000
        )  # edge area / thickness = cut length
        bends = _bends(shape, t)
        unfold_ok, unfold_reason = _unfold_ok(shape, t, bends)
        holes = _holes(shape)
        speed = max(mat.laser_m_min * 2.0 / max(t, 0.5), 0.3)
        minutes = (cut_m / speed + 0.02 * holes) + (1.5 + 0.7 * bends) * max(
            q**-0.3, 0.2
        )  # handling shrinks
        # a bent part adds press-brake tooling and a first-article check to the order (Xometry: 1-bend steel plate
        # $188 for 1 vs SendCutSend's $70 for a 1-bend aluminium part, so the band is wide)
        setup = tuple(r * (0.25 + k * bends) for r, k in zip(reg.laser, (0.2, 0.7)))
        # nesting waste: typical laser nesting runs about 70% material utilisation (Hypertherm; ADH Machine Tool,
        # Oct 2025), i.e. ~1.43x the cut part's own material; 1.6x (62.5%) was the low end of that range, not
        # the typical case, and stacked with the India material-rate fix above to overstate sheet cost.
        kg = sheet_area * t / 10 * mat.density / 1000 * 1.43  # nesting waste
        material_cost = tuple(kg * p * reg.material / usd for p in mat.usd_per_kg)
        machine = tuple(minutes / 60 * r for r in reg.laser)
        # Per-bend press-brake labour (loading the part, actuating the brake -- a few seconds each hit). This
        # used to be a flat $3-15/bend PER PART at every quantity, with no batch discount at all, unlike every
        # other setup-driven cost here -- a bent part kept adding a flat ~$18 (India ~Rs213) to every unit even
        # at 500 pcs, dominating the price instead of shrinking like a real per-order brake setup does. A small
        # batch (<=10 pcs) still pays close to the full per-bend fee (the brake really is reset for each short
        # run), but past that it behaves like a per-order cost amortised over the extra pieces, same as `setup`
        # above.
        extras = tuple(
            bends * b * r / us / max(q / 10, 1.0)
            for b, r, us in zip((3.0, 15.0), reg.laser, REGIONS["US"].laser)
        )
        assumptions.append(
            f"{t:.1f} mm sheet, {sheet_area:.0f} cm2 blank, {cut_m:.2f} m cut, {bends} bend(s)"
        )
    elif process == "sls_mjf":
        box = dims[0] * dims[1] * dims[2] / 1000
        # was (0.30, 0.70): the real Makenica/JLC3DP quotes in proof/quote_check sit 22-67% above this band's
        # low end (plenty of headroom there) across all 6 logged SLS/MJF quotes, so the powder rate had room
        # to come down; this also narrows the FDM-vs-SLS price gap a bit (FDM/India is cheap print-farm
        # pricing, separately calibrated -- see fdm_factor -- while SLS/MJF had no such downward pull).
        material_cost = tuple(
            x * vol * reg.sls_factor / usd for x in (0.24, 0.56)
        )  # powder
        machine = tuple(
            (b * box + c) * reg.sls_factor / usd for b, c in ((0.02, 2), (0.05, 6))
        )  # build space
        setup = tuple(
            x * reg.sls_factor / usd for x in (5, 15)
        )  # powder-bed sites barely discount batches
        assumptions.append(
            f"{vol:.1f} cm3 of powder-bed nylon, {box:.0f} cm3 build box"
        )
    elif process == "fdm":
        grams = vol * mat.density * 0.6  # ~60% of solid with walls + infill
        hours = vol * 0.6 / 12 + 0.25
        material_cost = tuple(
            grams * g * reg.fdm_factor / usd for g in (0.06, 0.15)
        )  # filament at service rates
        machine = tuple(hours * h * reg.fdm_factor / usd for h in (2, 5))
        setup = tuple(x * reg.fdm_factor / usd for x in (5, 25))
        assumptions.append(f"about {grams:.0f} g of filament, {hours:.1f} h print")
    elif process == "injection_moulding":
        facts = (report or {}).get("facts", {})
        wall = facts.get("typical_wall_mm") or 2.5
        sides = facts.get("side_actions") or 0
        # Single-cavity aluminium prototype mould: Protolabs "starts at $1,495"; Formlabs and Hubs put typical
        # aluminium moulds at $2,000-5,000 (2026 pages). Side actions add 15-30% each (Hubs guide). The growth
        # with part size is an assumption: no source gives a size formula.
        size = max(1.0, dims[2] / 100) ** 0.8
        tooling = tuple(
            b * size * (1 + k * sides) * reg.mould_factor / usd
            for b, k in ((1500, 0.15), (5000, 0.30))
        )
        # Press rate: no public figure found (surveys are paywalled), so assumed at 0.6x the region's CNC rate.
        press = tuple(0.6 * r for r in reg.cnc)
        setup = tuple(
            t + h * r for t, h, r in zip(tooling, (1, 3), press)
        )  # mould + press set-up for the run
        resin = MOULD_RESIN_USD_KG.get(mat.name, (3.0, 6.0))
        kg = vol * mat.density * 1.05 / 1000  # + runner and start-up scrap
        material_cost = tuple(kg * p * reg.material / usd for p in resin)
        # Cooling time grows with wall thickness squared (Fictiv cycle-time article, Jul 2026); a 3 mm ABS
        # wall takes about 18-22 s there.
        cycle_s = (8 + 2 * wall**2, 15 + 3 * wall**2)
        machine = tuple(c / 3600 * r for c, r in zip(cycle_s, press))
        assumptions.append(
            f"single-cavity aluminium mould about {_round(tooling[0])}-{_round(tooling[1])} {reg.currency} "
            f"(included in the per-order setup), {sides} side action(s), {wall:.1f} mm walls, "
            f"{cycle_s[0]:.0f}-{cycle_s[1]:.0f} s cycle, {kg * 1000:.0f} g of resin per part"
        )
        if q < 1000:
            warnings.append(
                f"At {q} part(s) the mould is most of the price. Injection moulding usually pays off only from "
                "a few hundred to a few thousand parts; compare 3D printing or CNC for this quantity."
            )
    else:
        raise ValueError(f"unknown process {process}")
    # the machining multipliers do not apply to moulding: its undercuts are priced as side actions in the mould
    dlo, dhi, why, driver_factors = _difficulty(
        None if process == "injection_moulding" else report
    )
    if process == "injection_moulding":
        if sides:
            why.append(f"{sides} side action(s) or lifter(s) in the mould for undercuts")
        if any(i["code"] == "NO_DRAFT" for i in (report or {}).get("issues", [])):
            why.append("faces without draft (the toolmaker adds draft or the part sticks)")
    ops = (report or {}).get("facts", {}).get("callout_ops", {})
    if ops.get("taps"):
        why.append(f"{ops['taps']} tapped hole(s)")
    if ops.get("reams"):
        why.append(f"{ops['reams']} reamed/fitted bore(s)")
    if process in ("cnc_milling", "cnc_turning") and (report or {}).get(
        "facts", {}
    ).get("d_bores"):
        why.append(
            f"{report['facts']['d_bores']} D-bore(s): flat broached or wire-EDM cut"
        )
    if ops.get("tight_features"):
        why.append(
            f"{ops['tight_features']} feature(s) with a tight tolerance (inspection)"
        )
    if process == "laser_cut_bend" and bends:
        why.append(f"{bends} bend(s) (press-brake setup, amortised per order)")
    per_part = (
        material_cost[0] + machine[0] + extras[0],
        material_cost[1] + machine[1] + extras[1],
    )
    unit = ((setup[0] / q + per_part[0]) * dlo, (setup[1] / q + per_part[1]) * dhi)
    total = (unit[0] * q, unit[1] * q)
    # rank each difficulty driver by what it alone is costing: re-price with just that one factor divided
    # back out (everything else held fixed) and compare to the priced total. "from existing cost drivers" --
    # this reuses the same multipliers already behind cost_drivers, not a separate model.
    cost_driver_savings = []
    base_mid = (total[0] + total[1]) / 2
    for label, f_lo, f_hi in driver_factors:
        wo_total_mid = (
            (
                (setup[0] / q + per_part[0]) * (dlo / f_lo)
                + (setup[1] / q + per_part[1]) * (dhi / f_hi)
            )
            / 2
        ) * q
        save = base_mid - wo_total_mid
        if save > 0:
            cost_driver_savings.append(
                {"driver": label, "est_savings_if_changed": _round(save)}
            )
    cost_driver_savings.sort(key=lambda d: -d["est_savings_if_changed"])
    minimum = reg.minimum[
        {"cnc_milling": 0, "cnc_turning": 0, "laser_cut_bend": 1, "injection_moulding": 0}.get(process, 2)
    ]
    if total[0] < minimum:  # online services have an order minimum
        total = (minimum, max(total[1], minimum))
        unit = (total[0] / q, total[1] / q)
    mid = lambda p: round((p[0] + p[1]) / 2, 2)  # noqa: E731
    lead = _lead_for_qty(reg.lead_days.get(process), q)
    confidence = "normal"
    if process == "laser_cut_bend" and not unfold_ok:
        # sheet.unfold() could not find a flat pattern for this part (see the reason below), so it was priced
        # as if it were a single flat blank: cut length, bend count and sheet weight are all guesses for
        # whatever the real bend sequence is. Flag the number itself as unreliable, not just the check status
        # (another branch owns that) -- a user reading only the price should not take this one at face value.
        confidence = "low"
        warnings.insert(
            0,
            "This part's bend pattern could not be unfolded ("
            + (unfold_reason or "unsupported geometry")
            + "); it was priced as a flat blank, so this price is low-confidence and may be well off for the "
            "real bent part. Get a quote from a maker instead of relying on this number.",
        )
    return dict(
        currency=reg.currency,
        region=reg.name,
        material=mat.name,
        material_source="given"
        if not guessed
        else ("default (none given)" if not material else "substituted"),
        material_notes=caveats(mat.name, process),
        quantity=q,
        unit_price=[_round(unit[0]), _round(unit[1])],
        total=[_round(total[0]), _round(total[1])],
        confidence=confidence,
        breakdown_mid=dict(
            setup_per_order=mid(setup),
            material_per_part=mid(material_cost),
            machine_per_part=mid(machine),
            extras_per_part=mid(extras),
        ),
        cost_drivers=why or ["no unusual cost drivers found"],
        cost_driver_savings=cost_driver_savings,
        lead_time_business_days=list(lead) if lead else None,
        order_minimum=_round(minimum),
        assumptions=assumptions
        + [
            f"a typical per-order minimum (~{_round(minimum)} {reg.currency} here) is already applied to this "
            "part's own total if it would otherwise fall below it; ordering several different part designs "
            "from one shop usually adds a minimum per design, not one shared minimum for the whole order",
            "excludes finishing (anodise, paint), hardware, shipping and duties",
        ],
        rates_as_of=RATES_AS_OF,
        **({"warnings": warnings} if warnings else {}),
        note="Rough estimate from a cost model, not a quote: real prices commonly differ by +-50%. "
        "Upload the STEP (and PDF drawing) to a maker for a binding price.",
    )


def _round(x: float) -> float:
    if x >= 1000:
        return float(round(x, -1))
    if x >= 100:
        return float(round(x))
    return round(x, 2)

"""Export STEP, STL, flat DXF and SVG previews for the reference parts."""
import json, pathlib
import cadquery as cq
from cadquery import exporters
from fabrouter.parts import l_bracket, sheet_flange_plate, enclosure

OUT = pathlib.Path.cwd() / "out"
OUT.mkdir(exist_ok=True)
SVG_OPTS = dict(width=600, height=450, marginLeft=20, marginTop=20,
                projectionDir=(1.0, -1.2, 0.9), showAxes=False,
                strokeWidth=0.4, showHidden=False)

manifest = []
for mod in (l_bracket, sheet_flange_plate, enclosure):
    name = mod.META["name"]
    part = mod.make()
    exporters.export(part, str(OUT / f"{name}.step"))
    exporters.export(part, str(OUT / f"{name}.stl"))
    exporters.export(part, str(OUT / f"{name}.svg"), opt=SVG_OPTS)
    bb = part.val().BoundingBox()
    entry = dict(mod.META, valid=part.val().isValid(),
                 volume_mm3=round(part.val().Volume(), 1),
                 bbox_mm=[round(bb.xlen, 2), round(bb.ylen, 2), round(bb.zlen, 2)])
    if mod is sheet_flange_plate:
        blank, info = mod.flat_pattern()
        exporters.export(blank.section(), str(OUT / f"{name}_flat.dxf"))
        entry.update(info)
    manifest.append(entry)

(OUT / "manifest.json").write_text(json.dumps(manifest, indent=2))
print(json.dumps(manifest, indent=2))

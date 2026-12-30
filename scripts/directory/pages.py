"""Step 2 of the project directory: write the static pages from what measure.py found.

    python scripts/directory/pages.py OUT SITE     SITE is a checkout of the gh-pages branch

Writes SITE/projects/ (index, one page per project, and any/project/ for projects not checked ahead of time) and
SITE/sitemap.xml. fabrouter.vbottechnologies.com/projects/ shows the same files."""

from __future__ import annotations

import html
import json
import pathlib
import re
import shutil
import sys
import urllib.parse

HERE = pathlib.Path(__file__).parent
SITE = "https://fabrouter.vbottechnologies.com"
PROCESS = {"injection_moulding": "Injection moulding", "cnc_milling": "CNC milling", "cnc_turning": "CNC turning",
           "laser_cut_bend": "Laser cut and bent sheet", "sls_mjf": "SLS / MJF 3D printing", "fdm": "FDM 3D printing"}
COUNTRIES = {"US": "United States", "IN": "India", "GB": "United Kingdom", "DE": "Germany", "FR": "France",
             "NL": "Netherlands", "CA": "Canada", "AU": "Australia"}
SYMBOL = {"USD": "$", "EUR": "€", "INR": "₹"}
LICENCE = {"Apache-2.0": "Apache 2.0", "CC-BY-4.0": "CC BY 4.0", "CC-BY-SA-4.0": "CC BY-SA 4.0", "CC0-1.0": "CC0",
           "BSD-3-Clause": "BSD 3-Clause", "GPL-3.0": "GPL 3.0", "AGPL-3.0": "AGPL 3.0"}
esc = html.escape


def money(v: float, cur: str) -> str:
    text = f"{v:,.2f}".rstrip("0").rstrip(".") if v < 10 else f"{v:,.0f}"
    return SYMBOL.get(cur, cur + " ") + text


def price(p: dict, q: str) -> str:
    lo, hi = p[q]
    return f"{money(lo, p['currency'])}–{money(hi, p['currency'])}"


def part_name(path: str) -> str:
    """The file name as a person would write it: "[a]_z_belt_clip_lower_x4.stl" is "z belt clip lower x4"."""
    s = path.rsplit("/", 1)[-1].rsplit(".", 1)[0]
    s = re.sub(r"\s+", " ", re.sub(r"^\[\w\]", "", s).replace("_", " ")).strip(" .-") or "part"
    return s[0].upper() + s[1:]


def link(repo: str, path: str) -> str:
    return f"{SITE}/app?ref=projects#github/{repo}/blob/HEAD/{urllib.parse.quote(path)}"


def plain(note: str) -> str:
    """The checker's warning for someone who wants the part made, not redesigned."""
    if m := re.match(r"Wall is ([\d.]+) mm thick here .*?needs >= ([\d.]+) mm", note):
        end = "that detail may not come out" if "may not come out" in note else "it may come out weak there"
        return f"the thinnest wall is {m[1]} mm, under the usual {m[2]} mm, so {end}."
    if m := re.match(r"Only ([\d.]+) mm of material between .*?minimum here is ([\d.]+) mm", note):
        return f"there is only {m[1]} mm of material beside a hole, under the usual {float(m[2]):g} mm, so it may come out weak there."
    return note


def home_printer(r: dict) -> bool:
    x, y, z = sorted(r["size"])
    return "fdm" in r["ways"] and z <= 220


def page(title: str, about: str, path: str, body: str, depth: int, image: str = "", index: bool = True,
         data: dict | None = None) -> str:
    up = "../" * depth
    full = f"{SITE}/projects/{path}"
    image = image or "https://fabrouter.github.io/fabrouter/jet.png"
    robots = f'<link rel="canonical" href="{esc(full)}">' if index else '<meta name="robots" content="noindex">'
    ld = f'<script type="application/ld+json">{json.dumps(data, ensure_ascii=False).replace("<", chr(92) + "u003c")}</script>\n' if data else ""
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{esc(title)}</title>
<meta name="description" content="{esc(about)}">
{robots}
<meta property="og:title" content="{esc(title)}">
<meta property="og:description" content="{esc(about)}">
<meta property="og:image" content="{esc(image)}">
<meta property="og:type" content="website">
<meta name="twitter:card" content="summary_large_image">
<link rel="icon" type="image/png" href="https://fabrouter.github.io/fabrouter/icon.png">
<link rel="stylesheet" href="{up}style.css">
{ld}</head>
<body>
<a class="skip" href="#main">Skip to the parts</a>
<div class="wrap">
  <header class="top">
    <a class="brand" href="{SITE}/app?ref=projects"><i aria-hidden="true"></i>FabRouter</a>
    <nav aria-label="Main"><a href="{up or './'}">Projects</a><a href="{SITE}/app?ref=projects">Check a part</a></nav>
  </header>
  <main id="main">
{body}
  </main>
  <footer>Checks and prices are estimates from <a href="https://github.com/FabRouter/fabrouter">FabRouter</a>, free and open source. They are not quotes. <a href="https://fabrouter.github.io/fabrouter/privacy.html">Privacy</a></footer>
</div>
<script src="{up}projects.js" defer></script>
</body>
</html>
"""


ANY = """    <form class="any" data-any="{any}">
      <label for="url" style="flex-basis:100%">Any other public GitHub project with STEP, STL or 3MF files</label>
      <input id="url" name="url" placeholder="github.com/owner/project" autocomplete="off" spellcheck="false">
      <button class="btn">Show its parts</button>
    </form>
    <p class="say" role="status"></p>"""


def select() -> str:
    return ('<label>Prices for<br><select id="country">' +
            "".join(f'<option value="{c}">{n}</option>' for c, n in COUNTRIES.items()) + "</select></label>")


def part_card(p: dict, r: dict, picture: bool) -> str:
    name, size = part_name(r["path"]), " × ".join(f"{x:g}" for x in r["size"])
    img = (f'<img src="{r["sha"]}.webp" alt="3D view of {esc(name)}" width="480" height="360" loading="lazy">'
           if picture else "")
    if r["ready"]:
        state = '<p class="ok">Ready to make</p>'
    else:
        i = next((i for i in r["issues"] if i["severity"] == "error"), None)
        state = '<p class="warn">Needs a change first</p>' + (
            f'<p class="muted">{esc(i["message"])} {esc(i["fix"])}</p>' if i else "")
    us = r["prices"].get("US")
    cost = (f'<p class="price" data-prices="{esc(json.dumps(r["prices"], separators=(",", ":")))}">{price(us, "1")} for one'
            f'<br><span class="muted">{price(us, "10")} each for 10</span></p>') if us else ""
    note = f'<p class="muted note">{"Worth knowing: " + esc(us["note"]) if us and us.get("note") else ""}</p>' if r["ready"] else ""
    printer = '<p class="muted">Fits a home 3D printer (220 mm bed)</p>' if home_printer(r) else ""
    return f"""      <li>{img}<div class="body"><h3>{esc(name)}</h3>{state}
        <p><span class="way">{PROCESS[r["process"]]}</span><br><span class="muted">{size} mm</span></p>{printer}{cost}{note}
        <a class="btn plain" href="{esc(link(p["repo"], r["path"]))}">{"Drawing and shops" if r["ready"] and not r["mesh"] else "Shops and full check" if r["ready"] else "See the full check"}</a></div></li>"""


def project_page(p: dict, rows: list[dict]) -> str:
    repo, title, n = p["repo"], p["title"], len(rows)
    ready, home = sum(r["ready"] for r in rows), sum(map(home_printer, rows))
    facts = [f"<li><b>{ready} of {n}</b> checked parts ready to make</li>"]
    if home:
        facts.append(f"<li><b>{home}</b> fit a home 3D printer</li>")
    if p["total"] > n:
        facts.append(f"<li><b>{p['total']}</b> parts in the project</li>")
    licence = LICENCE.get(p["licence"], p["licence"])
    facts.append(f"<li>Licence: <b>{esc(licence)}</b></li>" if licence else "<li>No licence stated: ask the maker before you sell copies</li>")
    pictures = (f"The pictures are drawn from the project's own files, under its licence ({esc(licence)})." if licence else
                "This project states no licence, so its parts are listed without pictures.")
    button = (f"[![Get this made](https://img.shields.io/badge/Get_this_made-FabRouter-C2410C)]"
              f"({SITE}/projects/{repo.lower()}/)")
    more = (f'<p style="margin-top:20px"><a class="btn plain" href="{SITE}/app?ref=projects#github/{esc(repo)}">See all {p["total"]} parts</a></p>'
            if p["total"] > n else "")
    body = f"""    <p class="crumb"><a href="../../">Projects</a> / {esc(repo.split("/")[0])}</p>
    <h1>{esc(title)}</h1>
    <p class="lede">{esc(p["about"])} Files and build guide: <a href="https://github.com/{esc(repo)}">github.com/{esc(repo)}</a></p>
    <ul class="facts">{"".join(facts)}</ul>
    <div class="bar"><p>The cheapest way to make each part and what a shop charges if you order it alone. For small prints most of that is the shop's minimum order, so ordering parts together costs less each. Checked {esc(p["checked"])}.</p>{select()}</div>
    <ul class="parts">
{chr(10).join(part_card(p, r, bool(p["licence"])) for r in rows)}
    </ul>
    {more}
    <section class="note">
      <h2>About this page</h2>
      <p>FabRouter read this project's public files and checked each part against what shops can make. It is not connected to the project or its makers. {pictures}</p>
      <h2>Is this your project?</h2>
      <p>Put a button in your README so people can get the parts made:</p>
      <pre>{esc(button)}</pre>
      <p>To change or remove this page, write to <a href="mailto:support@fabrouter.vbottechnologies.com">support@fabrouter.vbottechnologies.com</a>.</p>
    </section>"""
    about = f"Get the {title} made: {n} parts checked, with a price for your country and shops that ship to you. Free, no sign-up."
    data = {"@context": "https://schema.org", "@type": "BreadcrumbList", "itemListElement": [
        {"@type": "ListItem", "position": 1, "name": "Projects", "item": f"{SITE}/projects/"},
        {"@type": "ListItem", "position": 2, "name": title, "item": f"{SITE}/projects/{repo.lower()}/"}]}
    image = f"{SITE}/projects/{repo.lower()}/{rows[0]['sha']}.webp" if p["licence"] else ""
    return page(f"{title}: parts, prices and shops to make it | FabRouter", about, f"{repo.lower()}/", body, 2, image, data=data)


def main() -> None:
    out, site = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
    root = site / "projects"
    if root.exists():
        shutil.rmtree(root)
    root.mkdir(parents=True)
    for f in (HERE / "site").iterdir():
        shutil.copy(f, root / f.name)
    cards, urls, last = [], [("", "")], ""
    for p in json.loads((out / "plan.json").read_text()):
        rows = [json.loads(f.read_text()) for x in p["files"] if (f := out / f"{x['sha']}.json").exists()]
        rows = sorted((r for r in rows if r["ok"]), key=lambda r: not r["ready"])[:12]
        for v in (v for r in rows for v in r["prices"].values() if v.get("note")):
            v["note"] = plain(v["note"])
        if not rows:
            print("no page:", p["repo"])
            continue
        d = root / p["repo"].lower()
        d.mkdir(parents=True)
        (d / "index.html").write_text(project_page(p, rows), encoding="utf-8")
        if p["licence"]:
            for r in rows:
                shutil.copy(out / f"{r['sha']}.webp", d / f"{r['sha']}.webp")
        slug, big = p["repo"].lower(), max(rows, key=lambda r: (r["ready"], r["size"][0] * r["size"][1] * r["size"][2]))
        img = (f'<img src="{slug}/{big["sha"]}.webp" alt="" width="480" height="360" loading="lazy">' if p["licence"] else "")
        cards.append(f'      <li><a href="{slug}/">{img}<div class="body"><h3>{esc(p["title"])}</h3><p class="muted">{esc(p["about"])}</p>'
                     f'<p>{sum(r["ready"] for r in rows)} of {len(rows)} checked parts ready to make</p></div></a></li>')
        urls.append((f"{slug}/", p["checked"]))
        last = max(last, p["checked"])
        print(f"{p['repo']}: {len(rows)} parts, {sum(r['ready'] for r in rows)} ready")
    index = f"""    <h1>Open hardware, ready to make</h1>
    <p class="lede">Robot arms, 3D printers, drones and more from GitHub. Every page lists the parts, whether a shop can make them, what they cost in your country and who ships to you.</p>
{ANY.format(any="any/project/")}
    <ul class="projects">
{chr(10).join(cards)}
    </ul>"""
    (root / "index.html").write_text(page(
        "Open hardware projects, ready to make | FabRouter",
        f"{len(cards)} open hardware projects from GitHub with their parts checked and priced for your country: robot arms, 3D printers, drones and more. Free, no sign-up.",
        "", index, 0), encoding="utf-8")
    anyone = f"""    <p class="crumb"><a href="../../">Projects</a> / <a id="source" href="https://github.com">GitHub</a></p>
    <h1>Any GitHub project</h1>
    <p class="lede">See the parts in a public project, check them and price them for your country.</p>
{ANY.format(any="./")}
    <p id="any"><button class="btn" id="check" hidden></button></p>
    <div class="bar"><p>Your browser reads the list of parts from GitHub. A part is checked only when you ask for it.</p>{select()}</div>
    <ul class="parts"></ul>"""
    (root / "any" / "project").mkdir(parents=True)
    # also served at /projects/owner/repo/, so it sits as deep as those pages and its links work in both places
    text = page("Any GitHub project: get its parts made | FabRouter", "See, check and price the parts of a public GitHub project.",
                "any/project/", anyone, 2, index=False)
    (root / "any" / "project" / "index.html").write_text(text, encoding="utf-8")
    entries = "".join(f"<url><loc>{SITE}/projects/{u}</loc><lastmod>{d or last}</lastmod></url>\n" for u, d in urls)
    (site / "sitemap.xml").write_text('<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
                                      f"<url><loc>{SITE}/app</loc></url>\n<url><loc>{SITE}/stl-to-step</loc></url>\n{entries}</urlset>\n", encoding="utf-8")


if __name__ == "__main__":
    main()

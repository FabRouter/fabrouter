"""Live prices from agent-facing manufacturing services, side by side.

Only runs on the user's own machine, only for services the caller names, and only after FabRouter's own check
passes. Each adapter sends the user's file to that service, so the caller must ask the user first. Nothing here
orders anything: each service's own page (the link in the offer) is where a person reviews and orders.

Services (read from their public agent docs, 2026-12-19):
- kineticad: CNC milling/turning in the US. No account or key. https://kineticad.ai/agents.md
  An answer is "an estimate. It is not an offer" (https://kineticad.ai/terms). Parts kept 30 days.
- makepartsnow: FDM, SLS and CNC from Las Vegas, US shipping only. Needs the user's OWN agent API key in
  MAKEPARTSNOW_API_KEY (FabRouter never creates accounts). Every upload attests no controlled (CUI/ITAR) data.
  Quotes hold until expires_at. https://makepartsnow.com/llms.txt
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from fabrouter import __version__

USER_AGENT = f"fabrouter/{__version__} (+https://github.com/FabRouter/fabrouter)"
KINETICAD = "https://get.kineticad.ai/api/agent"
MAKEPARTSNOW = "https://makepartsnow.com/api/agent/v1"
BUDGET_S = 110  # wall-clock budget for every service together

# (words that must all appear in the material name, the service's material id, its own name for it).
# Exact matches only: an alloy or plastic the service does not offer is skipped, never swapped for a "close" one.
KINETICAD_MATERIALS = [
    (("7075",), "aluminum-7075", "Aluminum 7075-T6"),
    (("6061",), "aluminum-6061", "Aluminum 6061-T6"),
    (("1045",), "steel-1045", "Steel 1045"),
    (("304",), "stainless-304", "Stainless steel 304"),
    (("acetal",), "acetal", "Acetal (POM-C)"),
    (("pom",), "acetal", "Acetal (POM-C)"),
    (("delrin",), "acetal", "Acetal (POM-C)"),
    (
        ("alumin",),
        "aluminum-6061",
        "Aluminum 6061-T6",
    ),  # plain "aluminium": FabRouter's own default is 6061
]
MAKEPARTSNOW_MATERIALS = {
    "fdm": [
        (("petg", "cf"), "fdm_petg_cf", "PETG-CF"),
        (("petg", "carbon"), "fdm_petg_cf", "PETG-CF"),
        (("pa", "cf"), "fdm_pa_cf", "PA-CF (nylon carbon fibre)"),
        (("nylon", "carbon"), "fdm_pa_cf", "PA-CF (nylon carbon fibre)"),
        (("petg",), "fdm_petg", "PETG"),
        (("pla",), "fdm_pla", "PLA"),
        (("asa",), "fdm_asa", "ASA"),
        (("abs",), "fdm_abs", "ABS"),
        (("tpu",), "fdm_tpu", "TPU 95A"),
    ],
    "sls": [
        (("tpu",), "sls_tpu90a", "TPU 90A"),
        (("pa12",), "sls_pa12", "PA12 Nylon"),
        (("nylon",), "sls_pa12", "PA12 Nylon"),
    ],
    "cnc": [
        (("6061",), "al6061", "6061-T6511 Aluminum"),
        (("brass",), "brass_c360", "C360 Brass"),
        (("alumin",), "al6061", "6061-T6511 Aluminum"),
    ],
}
MAKEPARTSNOW_PROCESS = {"fdm": "fdm", "sls_mjf": "sls", "cnc_milling": "cnc"}
# Aluminium names with a specific alloy number the service does not make (e.g. 5052, 7075 at MPN).
_OTHER_ALLOY = ("5052", "7075", "2024", "6082", "1050", "316", "1018", "4140")


def _match(
    material: str, table: list[tuple[tuple[str, ...], str, str]]
) -> tuple[str, str] | None:
    m = material.lower()
    for words, vid, label in table:
        if all(w in m for w in words):
            if words == ("alumin",) and any(a in m for a in _OTHER_ALLOY):
                return None
            return vid, label
    return None


def _http(
    method: str,
    url: str,
    *,
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 60,
) -> tuple[int, Any]:
    """(status, parsed JSON or {"raw": text}). Network failures come back as status 0."""
    h = {"User-Agent": USER_AGENT, "Accept": "application/json", **(headers or {})}
    req = urllib.request.Request(url, data=body, method=method, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=max(1.0, timeout)) as r:
            status, text = r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        status, text = e.code, e.read().decode("utf-8", "replace")
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        return 0, {"error": {"code": "NETWORK", "message": str(e)}}
    try:
        return status, json.loads(text) if text else {}
    except ValueError:
        return status, {"raw": text[:500]}


def _json(data: dict) -> tuple[bytes, dict[str, str]]:
    return json.dumps(data).encode(), {"Content-Type": "application/json"}


def _multipart(
    fields: dict[str, str], filename: str, data: bytes
) -> tuple[bytes, dict[str, str]]:
    boundary = "fabrouter" + uuid.uuid4().hex
    parts = [
        f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
        for k, v in fields.items()
    ]
    parts.append(
        f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{filename}"\r\n'
        "Content-Type: application/octet-stream\r\n\r\n".encode()
        + data
        + b"\r\n"
    )
    parts.append(f"--{boundary}--\r\n".encode())
    return b"".join(parts), {
        "Content-Type": f"multipart/form-data; boundary={boundary}"
    }


def _err(status: int, body: Any) -> str:
    e = body.get("error") if isinstance(body, dict) else None
    if isinstance(e, dict):
        return f"{e.get('code', status)}: {e.get('message', '')}".strip()
    if isinstance(body, dict) and body.get("message"):
        return f"{body.get('code', status)}: {body['message']}"
    return f"HTTP {status}"


def _skip(vendor: str, why: str, **extra: Any) -> dict:
    return {"vendor": vendor, "status": "skipped", "reason": why, **extra}


def kineticad(
    data: bytes,
    kind: str,
    name: str,
    process: str,
    material: str,
    quantity: int,
    deadline: float,
    http: Callable = _http,
    sleep: Callable = time.sleep,
) -> dict:
    v = "kineticad"
    if process not in ("cnc_milling", "cnc_turning"):
        return _skip(v, "KinetiCAD only machines parts (cnc_milling, cnc_turning)")
    if kind != "step":
        return _skip(v, "KinetiCAD needs a STEP file")
    if not 1 <= quantity <= 1000:
        return _skip(v, "KinetiCAD makes 1 to 1,000 pieces")
    if len(data) > 8 * 1024 * 1024:
        return _skip(v, "KinetiCAD takes STEP files up to 8 MB")
    mat = _match(material, KINETICAD_MATERIALS)
    if not mat:
        return _skip(
            v,
            f"KinetiCAD does not offer {material!r}",
            offered=[m[2] for m in KINETICAD_MATERIALS[:5]],
        )
    body, headers = _multipart({"name": name[:80]}, f"{name[:40] or 'part'}.step", data)
    status, part = http(
        "POST", f"{KINETICAD}/parts", body=body, headers=headers, timeout=70
    )
    if (
        status not in (200, 201)
        or not isinstance(part, dict)
        or not part.get("part_id")
    ):
        return {"vendor": v, "status": "error", "reason": _err(status, part)}
    pid, link = part["part_id"], (part.get("links") or {}).get("see_in_3d")
    base = {
        "vendor": v,
        "material": mat[1],
        "quantity": quantity,
        "currency": "USD",
        "link": link,
        "part_id": pid,
        "vendor_warnings": part.get("warnings") or [],
        "terms": "Estimate from a machining plan, not an offer; KinetiCAD confirms price and date by email "
        "after an order request. Ordering needs the person's own KinetiCAD account (use the link).",
    }
    while True:
        left = deadline - time.monotonic()
        if left < 5:
            return {
                **base,
                "status": "pending",
                "reason": "KinetiCAD is still planning the part; open the link or ask again in a minute",
            }
        b, h = _json(
            {
                "material": mat[0],
                "quantity": quantity,
                "wait_seconds": int(min(45, left - 3)),
            }
        )
        status, p = http(
            "POST",
            f"{KINETICAD}/parts/{pid}/price",
            body=b,
            headers=h,
            timeout=min(55, left),
        )
        if status not in (200, 201) or not isinstance(p, dict):
            return {**base, "status": "error", "reason": _err(status, p)}
        st = p.get("status")
        if st == "priced":
            plan = p.get("plan") or {}
            return {
                **base,
                "status": "priced",
                "unit_price": p.get("unit_price"),
                "total": p.get("total"),
                "delivery_date": p.get("delivery_date"),
                "watch_out": plan.get("watch_out") or [],
            }
        if st == "estimate":
            return {
                **base,
                "status": "estimate",
                "unit_price_range": p.get("unit_price_range"),
                "reason": "Rough range from size alone; a person at KinetiCAD prices it after an order request",
            }
        if st not in ("planning", "busy"):
            return {**base, "status": "error", "reason": f"unexpected status {st!r}"}
        sleep(
            min(
                float(p.get("retry_after_seconds") or 5),
                15,
                max(0.0, deadline - time.monotonic() - 5),
            )
        )


def makepartsnow(
    data: bytes,
    kind: str,
    name: str,
    process: str,
    material: str,
    quantity: int,
    deadline: float,
    http: Callable = _http,
    sleep: Callable = time.sleep,
    api_key: str | None = None,
) -> dict:
    v = "makepartsnow"
    proc = MAKEPARTSNOW_PROCESS.get(process)
    if not proc:
        return _skip(v, "Make Parts Now makes fdm, sls_mjf and cnc_milling parts")
    if proc == "cnc" and kind != "step":
        return _skip(v, "Make Parts Now needs a STEP file for CNC")
    mat = _match(material, MAKEPARTSNOW_MATERIALS[proc])
    if not mat:
        return _skip(
            v,
            f"Make Parts Now does not offer {material!r} for {process}",
            offered=sorted({m[2] for m in MAKEPARTSNOW_MATERIALS[proc]}),
        )
    key = api_key or os.environ.get("MAKEPARTSNOW_API_KEY")
    if not key:
        return _skip(
            v,
            "needs the user's own Make Parts Now agent API key in MAKEPARTSNOW_API_KEY "
            "(https://makepartsnow.com/developers); FabRouter does not create accounts",
        )
    auth = {"Authorization": f"Bearer {key}"}
    digest = hashlib.sha256(data).hexdigest()[:32]
    b, h = _json(
        {
            "filename": f"{(name[:40] or 'part')}.{kind}",
            "no_controlled_data": True,
            "content_base64": base64.b64encode(data).decode(),
        }
    )
    status, up = http(
        "POST",
        f"{MAKEPARTSNOW}/uploads",
        body=b,
        timeout=90,
        headers={**h, **auth, "Idempotency-Key": f"fabrouter-up-{digest}"},
    )
    pid = (
        (up.get("part_id") or up.get("id") or (up.get("part") or {}).get("id"))
        if isinstance(up, dict)
        else None
    )
    if status not in (200, 201) or not pid:
        return {"vendor": v, "status": "error", "reason": _err(status, up)}
    while True:
        left = deadline - time.monotonic()
        if left < 8:
            return {
                "vendor": v,
                "status": "pending",
                "part_id": pid,
                "reason": "Make Parts Now is still processing the upload; ask again in a minute",
            }
        status, part = http(
            "GET",
            f"{MAKEPARTSNOW}/parts/{pid}?wait={int(min(20, left - 5))}",
            headers=auth,
            timeout=min(30, left),
        )
        st = part.get("status") if isinstance(part, dict) else None
        if status == 200 and st == "ready":
            break
        if status != 200 or st in ("failed", "error", "rejected"):
            return {
                "vendor": v,
                "status": "error",
                "part_id": pid,
                "reason": _err(status, part)
                if status != 200
                else f"upload {st}: {part.get('message') or part.get('detail') or ''}",
            }
    b, h = _json(
        {
            "items": [
                {
                    "part_id": pid,
                    "quantity": quantity,
                    "config": {"process": proc, "material": mat[0]},
                }
            ],
            "speed": "standard",
        }
    )
    status, q = http(
        "POST",
        f"{MAKEPARTSNOW}/quotes",
        body=b,
        timeout=max(5, deadline - time.monotonic()),
        headers={
            **h,
            **auth,
            "Idempotency-Key": f"fabrouter-q-{digest}-{proc}-{mat[0]}-{quantity}",
        },
    )
    if status not in (200, 201) or not isinstance(q, dict):
        return {
            "vendor": v,
            "status": "error",
            "part_id": pid,
            "reason": _err(status, q),
        }
    totals = q.get("totals") or {}
    total = totals.get("total_before_tax", totals.get("total"))
    item = (q.get("items") or [{}])[0] or {}
    pricing = item.get("pricing") or {}
    unit = pricing.get("unit_price")
    if unit is None and isinstance(total, (int, float)) and quantity:
        unit = round(total / quantity, 2)
    tiers = [
        {
            k: t.get(k)
            for k in (
                "speed",
                "id",
                "price",
                "total",
                "ship_by",
                "arrive_by",
                "eligible",
            )
            if k in t
        }
        for t in (q.get("tiers") or [])
        if isinstance(t, dict)
    ]
    out = {
        "vendor": v,
        "status": "priced" if q.get("ready") else "needs_attention",
        "material": mat[1],
        "quantity": quantity,
        "currency": "USD",
        "unit_price": unit,
        "total": total,
        "speeds": tiers,
        "expires_at": q.get("expires_at"),
        "link": q.get("share_url"),
        "quote_id": q.get("id"),
        "vendor_warnings": pricing.get("warnings") or [],
        "blocking": q.get("blocking") or [],
        "next_steps": q.get("next_steps") or [],
        "terms": "Quote holds until expires_at; sales tax and shipping are added at checkout on the quote "
        "page (link). Nothing is ordered until a person pays there.",
    }
    if q.get("needs_review"):
        out["status"], out["reason"] = (
            "needs_review",
            "A person at Make Parts Now reviews this part before it is priced",
        )
    return out


ADAPTERS: dict[str, Callable[..., dict]] = {
    "kineticad": kineticad,
    "makepartsnow": makepartsnow,
}
SHIPS_TO = {"kineticad": {"US"}, "makepartsnow": {"US"}}
PRIVACY = {
    "kineticad": "File kept 30 days on KinetiCAD's server, not sent to an outside AI company (kineticad.ai/privacy).",
    "makepartsnow": "File treated as confidential and not used to train AI (makepartsnow.com/legal/privacy).",
}


def gather(
    vendors: list[str],
    data: bytes,
    kind: str,
    name: str,
    process: str,
    material: str,
    quantity: int,
    country: str,
    budget_s: float = BUDGET_S,
    adapters: dict[str, Callable[..., dict]] | None = None,
) -> list[dict]:
    """One offer (or a skip/error) per vendor, fetched in parallel. Priced offers first, cheapest total first."""
    adapters = adapters or ADAPTERS
    deadline = time.monotonic() + budget_s
    results: dict[str, dict] = {}
    run: list[str] = []
    for v in dict.fromkeys(vendors):
        if v not in adapters:
            results[v] = _skip(v, f"unknown service; choose from {sorted(adapters)}")
        elif country.upper() not in SHIPS_TO.get(v, set()):
            results[v] = _skip(v, f"ships only to {', '.join(sorted(SHIPS_TO[v]))}")
        else:
            run.append(v)
    if run:
        with ThreadPoolExecutor(max_workers=len(run)) as pool:
            futs = {
                v: pool.submit(
                    adapters[v], data, kind, name, process, material, quantity, deadline
                )
                for v in run
            }
            for v, f in futs.items():
                try:
                    results[v] = f.result()
                except (
                    Exception
                ) as e:  # an adapter bug must not hide the other services' prices
                    results[v] = {
                        "vendor": v,
                        "status": "error",
                        "reason": f"{type(e).__name__}: {e}",
                    }
    order = {
        "priced": 0,
        "needs_attention": 1,
        "needs_review": 1,
        "estimate": 2,
        "pending": 3,
        "error": 4,
        "skipped": 5,
    }

    def key(o: dict) -> tuple:
        t = o.get("total")
        return order.get(o.get("status"), 9), t if isinstance(
            t, (int, float)
        ) else float("inf")

    return sorted(results.values(), key=key)

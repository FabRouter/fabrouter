"""Contracts that CrossHair checks symbolically, for ALL inputs, not samples: `crosshair check tests/contracts/proofs.py`.
Each function wraps real FabRouter code; the `post:` lines are what must always hold."""
import math
import re
from typing import Optional

from fabrouter import checker, dfm, server


def safe_name(name: str) -> str:
    """
    Any agent-supplied name becomes a file name that cannot escape the output folder.
    post: re.fullmatch(r"[a-z0-9_]{1,40}", __return__)
    post: server._FILE_NAME.match(__return__ + ".pdf")
    """
    return server._safe_name(name)


def file_name_is_safe(s: str) -> bool:
    """
    Whatever the download route accepts has no path separators, parent references or hidden-file prefix.
    post: implies(__return__, "/" not in s and "\\\\" not in s and ".." not in s and not s.startswith("."))
    """
    return bool(server._FILE_NAME.match(s))


def implies(a: bool, b: bool) -> bool:
    return (not a) or b


def wall_verdict(th: float, which: int) -> Optional[str]:
    """
    The thin-wall rule is monotone: thinner is never judged better than thicker.
    pre: 0 < th < 1000
    pre: 0 <= which < 4
    post: implies(__return__ == "error", th < 1.2)
    post: implies(__return__ is None, th >= dfm.WALL_LIMITS[sorted(dfm.WALL_LIMITS)[which]]["warn"])
    post: implies(th < dfm.WALL_LIMITS[sorted(dfm.WALL_LIMITS)[which]]["error"], __return__ == "error")
    """
    process = sorted(dfm.WALL_LIMITS)[which]
    tri = dfm.Tri(c=(0.0, 0.0, 0.0), n=(0.0, 0.0, 1.0), area=1.0, face=0)
    issues = dfm.thin_walls([(th, tri)], process)
    return issues[0]["severity"] if issues else None


class _Hole:
    def __init__(self, diameter: float, depth: float, thru: bool):
        self.diameter, self.depth, self.thru, self.center = diameter, depth, thru, (0.0, 0.0, 0.0)


def deep_hole_flagged(diameter: float, depth: float, thru: bool) -> bool:
    """
    A hole is flagged exactly when it is deeper than 10x (through) or 6x (blind) its diameter.
    pre: 0.1 < diameter < 100 and 0 < depth < 10000
    post: __return__ == (depth / diameter > (10 if thru else 6))
    """
    return bool(dfm.deep_holes([_Hole(diameter, depth, thru)], "cnc_milling"))


def check_param(value: float, default: float) -> bool:
    """
    A template parameter is accepted only if it is finite, in range, and positive where the default is positive.
    pre: default in (0.0, 3.0, 17.0)
    post: implies(__return__, math.isfinite(value) and abs(value) <= server.MAX_DIM_MM)
    post: implies(__return__ and default > 0, value > 0)
    """
    class M:
        DEFAULTS = {"x": default}
    _, err = server._check_params(M, {"x": value})
    return err is None


def quantity_ok(q: float) -> bool:
    """
    plan_project accepts only whole quantities from 1 to 1,000,000.
    post: implies(__return__, math.isfinite(q) and q == int(q) and 1 <= q <= 1_000_000)
    """
    _, err = server._check_spec({"template": "standoff", "quantity": q})
    return err is None


def ok_matches_issues(severities: list[int]) -> bool:
    """
    A report is ok exactly when it has no error-severity issue.
    pre: all(0 <= s < 3 for s in severities)
    post: __return__ == (0 not in severities)
    """
    names = ["error", "warning", "info"]
    issues = [checker.issue("X", names[s], "m", "f") for s in severities]
    return not any(i["severity"] == "error" for i in issues)

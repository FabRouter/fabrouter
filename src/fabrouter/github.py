"""Parts that live in a public GitHub repository, opened from the link a person would copy.

Only GitHub's own file hosts are ever contacted: the address is rebuilt from the owner, repository, ref and path,
redirects are refused and the size is capped, so a link can't make this server fetch anything else."""

from __future__ import annotations

import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

PART_TYPES = (".step", ".stp", ".stl", ".3mf")
_WEB = re.compile(r"https?://(?:www\.)?github\.com/([^?#]+)", re.I)
_RAW = re.compile(r"https?://raw\.githubusercontent\.com/([^?#]+)", re.I)
_OWNER = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})")
_REPO = re.compile(r"[A-Za-z0-9_.-]{1,100}")
_LFS = b"version https://git-lfs"


def is_github(url: Any) -> bool:
    return isinstance(url, str) and bool(_WEB.match(url.strip()) or _RAW.match(url.strip()))


def file_path(url: str) -> tuple[str, str] | None:
    """(owner/repo/ref/path, quoted for an address; the file's name) of a link to one file, or None."""
    url = url.strip()
    raw = _RAW.match(url)
    match = raw or _WEB.match(url)
    if not match:
        return None
    seg = [urllib.parse.unquote(s) for s in match.group(1).split("/") if s]
    if len(seg) < 4 or not _OWNER.fullmatch(seg[0]) or not _REPO.fullmatch(seg[1]):
        return None
    rest = seg[2:]
    if not raw:
        if rest[0] not in ("blob", "raw"):
            return None
        rest = rest[1:]
    if len(rest) < 2 or any(s in (".", "..") or "/" in s or "\\" in s or not s.isprintable() for s in seg):
        return None
    return "/".join(urllib.parse.quote(s, safe="") for s in seg[:2] + rest), rest[-1]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def _get(url: str, limit: int) -> bytes:
    from fabrouter import __version__

    req = urllib.request.Request(url, headers={"User-Agent": f"fabrouter/{__version__}"})
    with urllib.request.build_opener(_NoRedirect).open(req, timeout=20) as r:
        return r.read(limit + 1)


def fetch(url: str, limit: int) -> tuple[bytes | None, dict[str, str] | None]:
    """The bytes of the part a GitHub link points at, or (None, error)."""
    found = file_path(url)
    if not found:
        return None, {"error": "that GitHub link is not a link to one file",
                      "fix": "open the STEP file on GitHub and pass that page's address "
                             "(github.com/owner/repo/blob/branch/part.step)"}
    where, name = found
    if not name.lower().endswith(PART_TYPES):
        return None, {"error": f"{name} is not a STEP, STL or 3MF file",
                      "fix": "link to an exported .step file: native CAD files are not read"}
    try:
        data = _get("https://raw.githubusercontent.com/" + where, limit)
        if data.startswith(_LFS):  # the file is in Git LFS and this is only its pointer
            data = _get("https://media.githubusercontent.com/media/" + where, limit)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None, {"error": "GitHub has no such public file",
                          "fix": "check the link; a private repository can't be read, so send that file itself"}
        return None, {"error": f"GitHub answered {e.code} for that file", "fix": "try again in a minute"}
    except (urllib.error.URLError, TimeoutError, OSError):
        return None, {"error": "could not reach GitHub", "fix": "try again in a minute, or send the file itself"}
    if len(data) > limit:
        return None, {"error": f"that file is over the {limit // 1048576} MB limit",
                      "fix": "link to one part instead of the whole assembly, or run FabRouter locally on a "
                             "downloaded copy (pip install fabrouter, then step_path)"}
    return data, None

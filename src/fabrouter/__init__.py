"""FabRouter: your agent designs it, FabRouter makes it shop-ready."""

import logging
import sys

__version__ = "0.3.25"

# ezdxf (used for flat-pattern/DXF export in sheet.py) logs at INFO by default. Over MCP stdio the
# client reads the subprocess's stdout expecting only JSON-RPC frames, so any INFO spam that lands on
# stdout (directly, or via a root logging handler some host configures) corrupts the transport. Pin the
# ezdxf logger to WARNING and give it its own stderr handler, detached from the root logger, so this is
# fixed regardless of what else configures logging.
_ezdxf_log = logging.getLogger("ezdxf")
_ezdxf_log.setLevel(logging.WARNING)
if not _ezdxf_log.handlers:
    _handler = logging.StreamHandler(sys.stderr)
    _handler.setLevel(logging.WARNING)
    _ezdxf_log.addHandler(_handler)
    _ezdxf_log.propagate = False

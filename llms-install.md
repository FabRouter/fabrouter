# Installing FabRouter (for AI agents)

FabRouter is an MCP server that checks whether a part can be made, prices it and makes shop drawings.
It needs no account and no API key. Pick one of the two options.

## Option 1: hosted server (nothing to install)

Add this to the MCP settings file (Cline: `cline_mcp_settings.json`, under `mcpServers`), keeping any
servers already there:

```json
{
  "mcpServers": {
    "fabrouter": {
      "type": "streamableHttp",
      "url": "https://fabrouter.vbottechnologies.com/mcp"
    }
  }
}
```

The hosted server never runs code. Send parts as STEP files up to 3 MB, or use its templates.

## Option 2: local server (also builds parts from CadQuery or build123d code)

Needs [uv](https://docs.astral.sh/uv/). The first start downloads the CAD kernel (a few hundred MB), so
it can take several minutes; run `uvx fabrouter --help` once first to avoid a connection timeout.

```json
{
  "mcpServers": {
    "fabrouter": {
      "command": "uvx",
      "args": ["fabrouter"]
    }
  }
}
```

Without uv: `pip install fabrouter` (Python 3.11 or newer), then use `"command": "fabrouter"` with no args.

## Check that it works

Call the `start_here` tool. It returns what FabRouter does and which tool to call. Then try: "Design a
mounting plate for a NEMA 17 motor in 3 mm aluminium, check it and price 10."

Privacy: https://fabrouter.github.io/fabrouter/privacy.html

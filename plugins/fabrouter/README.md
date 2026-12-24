# FabRouter plugin

Skills and the hosted MCP server for [FabRouter](https://github.com/FabRouter/fabrouter): turn an
AI-designed part into one a shop can make.

| Skill | Use it for |
|---|---|
| `fabrouter` | Connecting the server, picking the right tool, the rules for what to tell people |
| `fabrouter-dfm` | Writing CadQuery/build123d parts that pass the manufacturability checks |
| `fabrouter-quote-pack` | Going from a set of parts to a quote pack and drafted messages to makers |

The bundled `.mcp.json` connects the hosted server at `https://fabrouter.vbottechnologies.com/mcp`.
It needs no account or key.

## Install

Claude Code:

```bash
claude plugin marketplace add FabRouter/fabrouter
claude plugin install fabrouter@fabrouter
```

Codex:

```bash
codex plugin marketplace add https://github.com/FabRouter/fabrouter.git
codex plugin add fabrouter@fabrouter
pip install fabrouter
fabrouter add --client codex --local
```

Gemini CLI:

```bash
gemini extensions install https://github.com/FabRouter/fabrouter
```

Skills only, for Grok Build (formerly Cursor), Copilot, Windsurf, Cline, Goose, Zed and others
([skills.sh](https://skills.sh)):

```bash
npx skills add FabRouter/fabrouter --agent cursor
```

Then connect the server for that agent: `pip install fabrouter && fabrouter add --client cursor`.

Privacy: https://fabrouter.github.io/fabrouter/privacy.html · Terms:
https://fabrouter.github.io/fabrouter/terms.html · Support: support@fabrouter.vbottechnologies.com

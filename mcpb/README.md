# Claude Desktop extension

This folder is the [MCP Bundle](https://github.com/modelcontextprotocol/mcpb) for Claude Desktop. It uses the `uv` server type: the bundle holds only `manifest.json`, `pyproject.toml`, `src/server.py` and the icon, and Claude Desktop installs `selfbrowse[mcp]` from PyPI on first start.

`src/server.py` turns the settings a person picks in Claude Desktop into `selfbrowse-mcp` flags. Protections (`--redact-pii --watch-injection --block-risky`) are on by default here.

| Setting | Flag |
|---|---|
| Protections (on) | `--redact-pii --watch-injection --block-risky` |
| Mask every passport-shaped number (off) | `--pii-kinds all,passport_any` (needs selfbrowse 0.5.1; ignored with a warning on older versions) |
| Show the browser window (on) | `--headed` |
| Allowed sites | `--allow-domain` for each |
| Allow local addresses (off) | `--allow-local` |
| Model for the browse tool | `--model` |
| Private mode | `--modes task` (starts even without a model; `browse` then says it needs one) |
| Browser profile folder | `--profile` |
| Use installed Chrome | `--channel chrome` (needed to reuse a Google sign-in, see [docs/mcp.md](../docs/mcp.md#signing-in-to-google-and-other-strict-sites)) |
| Close browser when idle (minutes) | `--idle-close` (needs selfbrowse 0.5.1; ignored with a warning on older versions) |

Build locally:

```
npm install -g @anthropic-ai/mcpb
mcpb validate mcpb/manifest.json
mcpb pack mcpb selfbrowse-mcp-0.5.1.mcpb
```

On every published GitHub release, `.github/workflows/mcpb.yml` sets the version from the tag, packs the bundle and attaches it as `selfbrowse-mcp-<version>.mcpb` and `selfbrowse-mcp.mcpb`. The site's download button points at `releases/latest/download/selfbrowse-mcp.mcpb`.

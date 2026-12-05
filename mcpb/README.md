# Claude Desktop extension

This folder is the [MCP Bundle](https://github.com/modelcontextprotocol/mcpb) for Claude Desktop. It uses the `uv` server type: the bundle holds only `manifest.json`, `pyproject.toml`, `src/server.py` and the icon, and Claude Desktop installs `selfbrowse[mcp]` from PyPI on first start.

`src/server.py` turns the settings a person picks in Claude Desktop into `selfbrowse-mcp` flags. Protections (`--redact-pii --watch-injection --block-risky`) are on by default here.

Build locally:

```
npm install -g @anthropic-ai/mcpb
mcpb validate mcpb/manifest.json
mcpb pack mcpb selfbrowse-mcp-0.5.0.mcpb
```

On every published GitHub release, `.github/workflows/mcpb.yml` sets the version from the tag, packs the bundle and attaches it as `selfbrowse-mcp-<version>.mcpb` and `selfbrowse-mcp.mcpb`. The site's download button points at `releases/latest/download/selfbrowse-mcp.mcpb`.

# Selfbrowse

A small, open-source browser agent for Python, built for safe browsing. You describe a task in plain language and it drives a real browser to do it.

The model picks from a fixed set of tools and never runs code it writes. Your passwords and personal data stay out of the prompt, local and private addresses are off limits, and you can hold a run to the sites you name. Instead of screenshots or raw HTML, the model reads each page as a short numbered list of what can be clicked or typed into, and a run that worked can be saved as a [flow](flows.md) and replayed with no model call.

```bash
selfbrowse "Find the price of the Pixel 9 on example.com and tell me"
```

```python
from selfbrowse import BrowseAgent

result = BrowseAgent("Find the price of the Pixel 9 on example.com").run()
print(result.output)
```

!!! note "Early release"
    This is version 0.4. Install it with `pip install selfbrowse`; see [Get started](getting-started.md).

## Start here

| If you want to | Read |
|---|---|
| Install it and run a first task | [Get started](getting-started.md) |
| Look up a command line option | [Command line reference](cli.md) |
| See every feature and where it is explained | [Features](features.md) |
| Use it from Claude, VS Code or another MCP client | [MCP server](mcp.md) |
| See what is protected, what is on by default and what is not covered | [Safe browsing](safe-browsing.md) |
| Keep it safe on sites you do not control | [Guardrails](guardrails.md) |
| Understand how the parts fit together | [Architecture](architecture.md) |

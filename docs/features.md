# Features

The safety features are summarised in [Safe browsing](safe-browsing.md), which also says which are on by default. Apart from those and the core reading and learning, each feature below is off unless you ask for it.

## Doing the task

| Feature | What it does | Details |
|---|---|---|
| Numbered page list | The model sees each page as a short list of controls (`#1 button "Add to cart"`), not a screenshot | [What the agent can do](tools.md) |
| Learning per site | Remembers click sequences that worked and replays them without a model call | [What the agent can do](tools.md#how-learning-works) |
| Flows | Saves a whole run as a file that `selfbrowse flow run` replays with no model call; typed values become parameters, secrets stay names | [Flows](flows.md) |
| Any model | Anthropic, OpenAI, Ollama and other OpenAI-compatible servers, including local models | [Models](models.md) |
| Hand-off to a person | Pauses for a CAPTCHA, login or 2-step code, then carries on | [CAPTCHAs and hand-off](captcha-handoff.md) |
| Pop-ups and permissions | Sees JavaScript dialogs; browser permissions such as notifications are granted only when you say so | [Pop-ups and permissions](popups-permissions.md) |

## Keeping things safe

| Feature | What it does | Details |
|---|---|---|
| Fixed tools | The model names one tool and its arguments; nothing it writes is run | [Safe browsing](safe-browsing.md) |
| Local and private addresses blocked | `localhost`, `192.168.x.x`, cloud metadata and similar addresses are refused unless you allow them with `--allow-local` or name them in the task | [Guardrails](guardrails.md#local-and-private-addresses) |
| Domain limits | `--allow-domain` and `--block-domain` keep a run on the sites you chose | [Guardrails](guardrails.md) |
| Risky-click approval | Asks before buy, pay, delete, send and sign-out clicks; blocks them when nobody can answer | [Guardrails](guardrails.md) |
| Injection watch | Flags page text that tries to give the agent orders | [Guardrails](guardrails.md) |
| Budgets | Stops a run past a token or time limit | [Guardrails](guardrails.md) |
| Personal data hidden from the model | Emails, phones, cards, passport numbers and (with Presidio) names become `<EMAIL_1>`-style placeholders; the real value is typed back on the same site | [Personal data](personal-data.md) |
| Secrets | Passwords are given by name and filled in at the keyboard on the site you tie them to (`--secret-site`); the model never sees them | [Passwords and secrets](secrets.md) |

## Seeing what happened

| Feature | What it does | Details |
|---|---|---|
| Traces | A timeline of every model call and tool call, with token counts | [Traces, prompts and screenshots](observability.md) |
| Prompt view | Print each request sent to the model | [Traces, prompts and screenshots](observability.md) |
| OpenTelemetry | Export runs to Jaeger, Grafana Tempo or Phoenix | [Traces, prompts and screenshots](observability.md#opentelemetry) |
| Screenshots as evidence | A picture after every step, with an `index.html` | [Traces, prompts and screenshots](observability.md#screenshots-as-evidence) |

## Using it from other tools

| Feature | What it does | Details |
|---|---|---|
| MCP server | `selfbrowse-mcp` gives Claude, VS Code and other MCP clients a browser, as one task tool or step by step | [MCP server](mcp.md) |
| Python API | `BrowseAgent(...)`, custom guardrails, step callbacks | [Get started](getting-started.md#python) |

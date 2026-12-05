# Safe browsing

Selfbrowse is built so that letting a model drive a browser is as safe as we can make it. This page is the whole picture: what is protected, what is on by default, what you have to turn on, and what none of it covers. Nothing here is a guarantee. A model can be persuaded by text on a page, so the limits matter most on sites you do not control.

## Four ideas

**1. The model never runs code.** The model replies with one tool and its arguments, such as `click {"ref": 7}`. Selfbrowse checks the call and carries it out. The tool set is fixed and there is no tool that runs a script, so nothing the model writes is executed on your machine. This is a design choice, not a setting. Some agents, such as browser-use 1.x (we tested 1.0.9), let the model write Python that runs locally; in our test it used fewer tokens, and it is the trade Selfbrowse does not make. See [Tests and benchmarks](benchmarks.md).

**2. Your data stays out of the prompt.** Passwords are given by name and typed at the keyboard. Emails, phone numbers, cards, passport numbers and, with Presidio, names reach the model as placeholders, and the real value is typed back on the same site only. See [Passwords and secrets](secrets.md) and [Personal data](personal-data.md).

**3. The agent stays where you point it.** Only web pages open. Local and private addresses are blocked. You can limit a run to the sites you name, and ask for approval before a risky click. See [Guardrails](guardrails.md).

**4. You can keep everything on your machine.** With a local model such as Ollama, page text never leaves your computer. With a hosted model, it still sees whatever you do not mask.

## What is on, and what you turn on

| Protection | What it does | Command line | Python | MCP server |
|---|---|---|---|---|
| Fixed tools | No model-written code is run | always | always | always |
| Web addresses only | Blocks `file:`, `chrome:`, `data:`, `javascript:` | always | always (`safe_urls=False` turns it off) | always |
| No local or private addresses | Blocks `localhost`, `192.168.x.x`, `10.x.x.x`, cloud metadata (`169.254.169.254`), `.local` and `.internal` names, and names that point to them | on; an address in your task is allowed; `--allow-local` allows the rest | on; `allow_local=True` allows | on; only `--allow-domain` and `--allow-local` allow |
| Secrets tied to a site | A secret is typed only on its own site, or one the task names | on; `--secret-site NAME=DOMAIN` | off; `secrets_on_task_sites_only=True` or `sensitive_sites={...}` | `browser_type` needs `--allow-domain` or `--secret-site` |
| Personal data as placeholders | Emails, phones, SSNs, cards and labelled passport numbers (Presidio adds names) | `--redact-pii`, `--redact-presidio` | `RedactPII()`, `PresidioRedact()` | `--redact-pii`, `--redact-presidio` |
| Allowed or blocked sites | Keeps a run to the sites you list | `--allow-domain`, `--block-domain` | `AllowedDomains`, `BlockedDomains` | same flags |
| Approval before risky clicks | Buy, Pay, Delete, Send, sign-out; with nobody to ask, it refuses | `--confirm-risky` | `ConfirmRisky()` | `--block-risky` |
| Injection watch | Flags page text that gives the model orders | `--watch-injection` | `InjectionWatch()` | `--watch-injection` |
| Budgets | Stops a run past a token, time or dollar limit | `--max-tokens`, `--max-seconds` | `Budget(...)` | same flags; `browse` only |
| See the exact request | Stops before each model call and shows what would be sent | `--review-payload` | `review_payload=` | n/a |

The desktop app fills saved details (My info) only on the website you give each one, and on any site when you give none.

## A good setup for a site you are signed in to

```bash
export SELFBROWSE_SECRET_user='me@example.com'
read -s "SELFBROWSE_SECRET_pw?Password: " && export SELFBROWSE_SECRET_pw     # zsh

selfbrowse --headed \
  --allow-domain example.com --secret-site pw=example.com \
  --redact-pii --confirm-risky --watch-injection \
  "Go to example.com/login, sign in with <secret:user> and <secret:pw>, then tell me my latest order number"
```

The model sees only `<secret:user>` and `<secret:pw>`. The password can be typed only on `example.com`. Anything the account page shows back, such as your email address, reaches the model as a placeholder. A click that looks like Buy or Delete waits for you. For the strictest result, add a local model: `-m ollama:qwen3.6`.

## Using Selfbrowse from Claude or another assistant

Run `selfbrowse-mcp` with no flags and only the fixed protections are on. There is no masking, no injection watch and no risky-click blocking until you ask for them. Two choices matter most; both are explained, with ready-made configs, in the [MCP guide](mcp.md):

- **`--modes task`** with a local model keeps the pages away from the assistant, which sees only the answer.
- **`--modes step`** lets Claude read the pages itself, so page snapshots (masked if you use `--redact-pii`) go to Claude's cloud model. Budgets and learning do not apply in this mode.

## What none of this covers

- **A persuaded model.** Text on a page can still steer a model toward the wrong tool or arguments, inside the sites you allowed. The injection watch matches known patterns and misses others. Limit the sites and confirm risky actions.
- **Detection misses.** Pattern matching for personal data finds emails, phones, SSNs, valid card numbers and passport numbers that follow a passport label. Names need Presidio. A value the detector misses is shown to the model.
- **Local-address gaps.** A public address that redirects to a local one lets one request through before the agent is turned back. A name that changes where it points between the check and the request could slip through. Requests a page makes by itself (images, scripts, `fetch`) are the browser's business.
- **Secrets and frames.** The site check uses the address of the page in the tab, not frames inside it. A frame from another company on a page of the right site could still be typed into.
- **Library and desktop defaults.** In Python, a secret with no site is typed anywhere unless you tie it. In the desktop app, a My info entry with no website is typed anywhere.
- **Saved flows.** Replaying a saved flow does not check the site a secret is typed on yet.
- **Evidence is not redacted.** `--screenshots` and `--record-video` save what was on screen, including values the model never saw.
- **Hosted models.** The model provider receives whatever page text you do not mask. With the MCP server in step mode, that includes the assistant's own provider.

## Report a problem

A way past a guardrail is a vulnerability; see [SECURITY.md](https://github.com/rinshadkk/selfbrowse/blob/main/SECURITY.md) for how to report it privately.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/rinshadkk/selfbrowse/main/site/logo/selfbrowse-logo-dark.svg">
    <img src="https://raw.githubusercontent.com/rinshadkk/selfbrowse/main/site/logo/selfbrowse-logo.svg" alt="Selfbrowse" width="300">
  </picture>
</p>

<h3 align="center">The browser agent built for safe browsing.</h3>

<p align="center">
  <a href="https://selfbrowse.ai/">selfbrowse.ai</a> ·
  <a href="https://selfbrowse.ai/docs/">Documentation</a> ·
  <a href="https://pypi.org/project/selfbrowse/">PyPI</a>
</p>

<p align="center">
  <a href="https://pypi.org/project/selfbrowse/"><img src="https://img.shields.io/pypi/v/selfbrowse" alt="PyPI version"></a>
  <a href="https://pypi.org/project/selfbrowse/"><img src="https://img.shields.io/pypi/pyversions/selfbrowse" alt="Python versions"></a>
  <a href="https://github.com/rinshadkk/selfbrowse/actions/workflows/ci.yml"><img src="https://github.com/rinshadkk/selfbrowse/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="https://github.com/rinshadkk/selfbrowse/blob/main/LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue" alt="MIT license"></a>
</p>

Selfbrowse is an open-source Python browser agent for LLMs, built for safe browsing. The model picks from a fixed set of tools and never runs code it writes. Your passwords and personal data stay out of the prompt, local and private addresses are off limits, and you can hold a run to the sites you name. You describe a task in plain language and it drives a real browser to do it. It works as a Python library, a command line tool and an MCP server, with Claude, OpenAI, Gemini, Groq, Ollama and OpenRouter models, and a local model keeps page text on your machine.

Most browser agents give the model a lot of trust: a screenshot or a large slice of the page, your data as it appears on screen, and sometimes the power to run code it wrote. Selfbrowse gives it less of each, which makes it careful enough for sites you are signed in to and cheap enough for a model on your laptop.

```bash
pip install selfbrowse      # drives the Google Chrome already on your computer
selfbrowse "Open news.ycombinator.com and tell me the title of the top story."
```

<p align="center">
  <img src="https://raw.githubusercontent.com/rinshadkk/selfbrowse/main/site/demo/selfbrowse-flight.gif" alt="Selfbrowse searching Google Flights: the browser on the left, the terminal with each step on the right" width="900">
</p>
<p align="center"><sub>A real run, not a mock-up: Claude Haiku 5.5 finds the cheapest COK to SFO fare for 4 people on Google Flights in 7 steps. It took about 30 seconds and is shown at 1.3× speed. The prompt and the other runs are under <a href="https://github.com/rinshadkk/selfbrowse/blob/main/docs/benchmarks.md#showcase">Showcase</a> in the docs.</sub></p>

## Safe browsing, in four parts

**The model never runs code.** It replies with one tool and its arguments, for example `click {"ref": 7}`, and Selfbrowse checks the call and carries it out. The tool set is fixed and has no tool that runs a script, so nothing the model writes is executed on your machine. Some agents, such as browser-use 1.x, let the model write Python that runs locally. That uses fewer tokens, and it is the trade Selfbrowse does not make.

**Your data stays out of the prompt.** Passwords, emails, phone numbers, card numbers and (with Presidio) names reach the model as placeholders such as `<secret:pw>` and `<EMAIL_1>`. The model types the placeholder and Selfbrowse swaps in the real value at the keyboard, on the same site only. On the command line a secret is typed only on the site you tie it to (`--secret-site pw=example.com`) or one your task names. In a check with a local model, the form was filled with the real values in 5 of 5 runs and the model saw them in 0 of 5.

```
The page shows      Email on file: priya.raman@acme.com
The model reads     Email on file: <EMAIL_1>
The model replies   type {"ref": 2, "text": "<EMAIL_1>"}
The page receives   priya.raman@acme.com
```

**It stays where you point it.** Only web pages open. Addresses on your computer or a private network, such as `localhost`, `192.168.x.x` and cloud metadata addresses, are blocked, so a page that tells the model to visit your router gets nowhere. `--allow-domain` limits a run to the sites you name, and `--confirm-risky` asks before Buy, Pay, Delete and Send. Everything that is on by default, and everything you turn on, is in [Safe browsing](https://github.com/rinshadkk/selfbrowse/blob/main/docs/safe-browsing.md).

**You can keep it on your machine.** With a local model through Ollama, page text never leaves your computer. With a hosted model, it still sees whatever you do not mask.

Two more things follow from sending less. The model reads each page as a short numbered list of what a person could click or type into, and answers with a number: no screenshots, no HTML, and only the newest list stays in the conversation. A run that worked can be saved as a flow and replayed with no model call and no tokens.

```
['Corner Shop | Lamps' | https://corner-shop.test/lamps]
#1 link "Corner Shop" (→/)
#2 textbox "Search products"
#3 button "Search"
#4 link "Cart (0)" (→/cart)
#5 heading "Desk Lamp"
#6 combobox "Finish" (value="Brass", options: Brass | Black | White)
#7 button "Add to cart"
#8 button "Accept"
```

```bash
selfbrowse "Find the cheapest flight from COK to SFO" --save-flow fare
selfbrowse flow show fare
selfbrowse flow run fare
```

Change an input with `--param`. A saved flow cannot yet replay an upload or a drag.

## How it works

<p align="center">
  <img src="https://raw.githubusercontent.com/rinshadkk/selfbrowse/main/docs/assets/architecture.svg" alt="Selfbrowse architecture: three entry points start the agent loop, which sits between the browser and the model. Guardrails act twice in the loop, and only the task, the numbered list, placeholders and secret names cross to the model." width="900">
</p>

Selfbrowse is one loop with a browser on one side and a model on the other. Guardrails act twice in every step: once on the page before the model reads it, and once on the action before the browser runs it. Real values exist only at step 7, where they are typed. Each step, the module layout and the places you can plug in your own code are in [Architecture](https://github.com/rinshadkk/selfbrowse/blob/main/docs/architecture.md).

## Quick start

```bash
pip install selfbrowse
```

Selfbrowse starts your installed Google Chrome (or Chromium, or Microsoft Edge with `--channel`) as a plain process and drives it over the Chrome DevTools Protocol, the way [nodriver](https://github.com/ultrafunkamsterdam/nodriver) does: no WebDriver, no automation switches, no bundled browser to download. `navigator.webdriver` stays false and a headless run reports itself as Chrome, not HeadlessChrome.

```bash
selfbrowse --channel msedge "..."      # another installed browser
```

With Claude (set the key in your own shell):

```bash
export ANTHROPIC_API_KEY=your-key-here
selfbrowse "Open news.ycombinator.com and tell me the title of the top story."
```

With a free local model through [Ollama](https://ollama.com), no key:

```bash
selfbrowse -m ollama:qwen3.6:latest "Open news.ycombinator.com and tell me the title of the top story."
```

Add `--headed` to watch the browser. Each step prints with the tokens it used, and the last line gives the totals:

```
   1. goto {"url": "https://example.com"}  [845 in / 65 out]
   2. done {"success": true, "answer": "The heading is Example Domain."}  [901 in / 76 out]
[2 steps, 2 model calls, 1746 in / 141 out tokens, 24.1s]
The heading is Example Domain.
```

A step that shows `[0 tokens]` came from the same reply as the one before it, or was replayed from saved knowledge. `-q` hides the steps and `--json` prints the full result.

From Python:

```python
from selfbrowse import BrowseAgent
from selfbrowse.guardrails import AllowedDomains, ConfirmRisky, RedactPII, Budget

result = BrowseAgent(
    "Find the cheapest desk lamp and add it to the cart",
    llm="ollama:qwen3.6",
    guardrails=[
        AllowedDomains(["shop.example.com"]),   # stay on this site
        ConfirmRisky(),                          # ask before Buy, Pay, Delete, Send
        RedactPII(),                             # emails, phones, cards, passports become placeholders
        Budget(max_tokens=50_000),
    ],
).run()

print(result.output)
print(result.usage)        # input, output and cache tokens, and the number of model calls
```

There are fourteen runnable scripts in [examples/](https://github.com/rinshadkk/selfbrowse/blob/main/examples/README.md). Three of them need no API key.

## Tokens, against browser-use before and after its code mode

Safety is the reason to pick Selfbrowse; cost is the second question. The same 13 tasks (a demo shop and real sites) ran on Claude Haiku 5.5 through the Anthropic API, 2 runs per task, with the same browser and limits, against two versions of browser-use: 0.13.14, before its code mode, and 1.0.9, where the model writes Python that runs on your machine. Code judges success (the demo shop's state, or a fact from the site's own API), never the agent's own claim. Tokens are what the model itself reported for every call, input plus output, added up over the run.

| Library | Passed | Tokens per task | First model call | Model calls | Seconds per task |
|---|---|---|---|---|---|
| **Selfbrowse** | 26/26 | 19,520 | **2,306** | 5.3 | **7** |
| browser-use 0.13.14, before code mode | 26/26 | 66,661 | 17,703 | **4.5** | 14 |
| browser-use 1.0.9, code mode (judge off) | 26/26 | **14,325** | 3,365 | **3.3** | **7** |

What this does and does not show:

- **Against 0.13.14, Selfbrowse used 3.4 times fewer tokens**, and fewer on all 13 tasks, from 1.3 to 6.6 times.
- **Against 1.0.9, browser-use used about 27% fewer tokens** (14,325 against 19,520) and fewer on 10 of the 13 tasks. Selfbrowse's first call is smaller, but it makes more calls (5.3 against 3.3).
- **The difference is the code.** In 1.0.9 the model writes code that runs on your machine. Selfbrowse does not do that, and the extra tokens are part of the price.
- **browser-use 1.0.9 was run separately** from Selfbrowse and 0.13.14, so the comparison with it is looser. Both passed every run.
- **Tokens are not cost.** Much of the input for both libraries was served from the prompt cache, which is billed at a lower rate.
- **This is a small sample:** one model, 2 runs per task, one machine. Treat it as a measurement, not a ranking.

The harness, per-run data and versions are in [benchmarks/compare](https://github.com/rinshadkk/selfbrowse/tree/main/benchmarks/compare), so you can rerun it on your own models. More detail, and three showcase tasks on live sites with their cost per run, are in [Tests and benchmarks](https://github.com/rinshadkk/selfbrowse/blob/main/docs/benchmarks.md).

## What is in the box

| | What you get | Read more |
|---|---|---|
| **Safe browsing** | No model-written code is run, web addresses only, local and private addresses blocked, secrets tied to a site, and what you turn on besides. | [Safe browsing](https://github.com/rinshadkk/selfbrowse/blob/main/docs/safe-browsing.md) |
| **Models** | Anthropic, OpenAI, Gemini, Groq, DeepSeek, OpenRouter, Together, Ollama and LM Studio by name (`provider:model`). Any gateway that speaks the Anthropic or OpenAI API. Your own model as a small class. | [Models](https://github.com/rinshadkk/selfbrowse/blob/main/docs/models.md) |
| **Guardrails** | Local and private addresses blocked by default, domain allow and block lists, approval before risky clicks, a watch for prompt injection in page text, token, time and dollar budgets, and your own rules as a small class. | [Guardrails](https://github.com/rinshadkk/selfbrowse/blob/main/docs/guardrails.md) |
| **Personal data** | `--redact-pii` for emails, phones, SSNs, cards and labelled passport numbers. `--redact-presidio` adds names with Microsoft Presidio, running on your machine. `--review-payload` stops and shows the exact request before each model call, so you can send it, mask it or stop. | [Personal data](https://github.com/rinshadkk/selfbrowse/blob/main/docs/personal-data.md) |
| **Secrets** | Passwords are given by name and typed at the keyboard, on the site you tie them to. They never appear in prompts, results or traces. | [Passwords and secrets](https://github.com/rinshadkk/selfbrowse/blob/main/docs/secrets.md) |
| **Hand-off** | When a CAPTCHA, login or 2-step code appears, the run pauses and you finish that step in the browser window. Selfbrowse does not solve CAPTCHAs. | [CAPTCHAs and hand-off](https://github.com/rinshadkk/selfbrowse/blob/main/docs/captcha-handoff.md) |
| **Flows** | `--save-flow fare` saves a whole run; `selfbrowse flow run fare --param to=LHR` replays it with no model and no tokens. | [Flows](https://github.com/rinshadkk/selfbrowse/blob/main/docs/flows.md) |
| **Learning** (experimental) | Per-site notes and click flows, replayed only once trusted. `selfbrowse sites` lists them and `selfbrowse forget <domain>` clears one. | [How learning works](https://github.com/rinshadkk/selfbrowse/blob/main/docs/tools.md#how-learning-works) |
| **Observability** | `--trace` for a local timeline of every prompt, reply and action. `--otel URL` for OpenTelemetry spans in Jaeger, Phoenix, Langfuse or Tempo. Screenshots and video as evidence. | [Traces, prompts and screenshots](https://github.com/rinshadkk/selfbrowse/blob/main/docs/observability.md) |
| **MCP server** | `selfbrowse-mcp` gives Claude, VS Code and other MCP clients a browser, as one `browse(task)` tool or step by step. | [MCP server](https://github.com/rinshadkk/selfbrowse/blob/main/docs/mcp.md) |
| **Remote browsers** | Attach to any browser over CDP with `--cdp-url`, or start an Amazon Bedrock AgentCore session with `--cloud agentcore`. | [Remote browsers](https://github.com/rinshadkk/selfbrowse/blob/main/docs/remote-browsers.md) |
| **Page coverage** | Iframes (same and cross origin), open shadow roots, native dropdowns, new tabs and popups, JavaScript dialogs. | [What the agent can do](https://github.com/rinshadkk/selfbrowse/blob/main/docs/tools.md) |

Every option is in the [command line reference](https://github.com/rinshadkk/selfbrowse/blob/main/docs/cli.md).

## Use it as the browser for Claude or VS Code

```bash
pip install 'selfbrowse[mcp]'
claude mcp add selfbrowse -- selfbrowse-mcp --model ollama:qwen3.6 --headed
```

In task mode the assistant calls `browse(task)` and gets back only the answer. A cheap or local model reads the pages, so they never enter the assistant's context. In step mode the assistant drives the browser itself and reads the numbered list. `--modes task` offers only `browse`, so the assistant never reads a page; `--modes step` offers only the step tools, so Claude is the only model, and the pages go to Claude's cloud model. The protections (`--redact-pii`, `--block-risky`, `--watch-injection`, `--allow-domain`) are off until you pass them. Ready-made configs for VS Code, Claude Desktop and Claude Code, with six setups, are in the [MCP guide](https://github.com/rinshadkk/selfbrowse/blob/main/docs/mcp.md).

## Signing in without showing the model your password

```bash
export SELFBROWSE_SECRET_user='me@example.com'
read -s "SELFBROWSE_SECRET_pw?Password: " && export SELFBROWSE_SECRET_pw     # zsh

selfbrowse --headed --allow-domain example.com --secret-site pw=example.com --redact-pii \
  "Go to example.com/login, sign in with <secret:user> and <secret:pw>, then tell me my latest order number"
```

The model is told only the names. `--secret-site` ties the password to that site, `--allow-domain` keeps the whole run there, and `--redact-pii` hides what the account page shows back.

## Limits

Selfbrowse is early software (0.5). What we know it does not do well yet, or have not checked:

- **Not supported yet:** closed shadow roots, and vision (`--vision` is a stub, so canvas-only pages cannot be read).
- **Partly supported:** a saved flow cannot replay an upload or a drag. Drag does not cover sliders, canvas drawing, or drop targets that a library listens for at the page root. Custom dropdowns match visible text only, and choices that need scrolling inside the list are found only once they exist in the page. Uploads use only the files you pass with `--file`.
- **Learning has no measured saving yet.** In small tests on a demo shop with qwen3.8 and Claude Haiku 5.5, replay rarely triggered and we measured no reliable saving. Research-style tasks learn little.
- **Hard forms vary.** The same Google Flights prompt took 7 steps in one run and more than 30 in two others.
- **Guardrails reduce risk; they are not guarantees.** Pattern matching for personal data and injection misses things. A hosted model still sees any page text you do not mask. Only a local model keeps page content on your machine.
- **Secrets tied to a site are only as strong as the tie.** On the command line a secret is typed only on its own site or one the task names, but the check uses the address of the page in the tab, not frames inside it. In the Python library a secret with no site is still typed anywhere unless you pass `sensitive_sites` or `secrets_on_task_sites_only=True`. In the desktop app, a My info form with a Website field types its values only on that site and its subdomains; a form without one still types anywhere. Replaying a saved flow does not check the site yet.
- **Blocking local addresses has gaps.** A public address that redirects to a local one lets one request through before the agent is turned back, and a name that changes where it points between the check and the request could slip through. Requests a page makes by itself, such as images and scripts, are the browser's business.
- **The desktop app is unsigned.** The macOS build is for Apple Silicon only, needs Chrome installed, and macOS asks you to approve it on first open. The optional Presidio download works only after the add-on is published and its checksum is pinned in the app.
- **Untested against live accounts:** the AgentCore adapter and the Azure and Bedrock model routes are tested with stand-ins.
- **Benchmarks are small, and browser-use 1.0.9 used fewer tokens than Selfbrowse.** See the notes under the table above.

What comes next is in the [roadmap](https://github.com/rinshadkk/selfbrowse/blob/main/ROADMAP.md).

## Develop

```bash
git clone https://github.com/rinshadkk/selfbrowse && cd selfbrowse
python3 -m venv .venv && source .venv/bin/activate
pip install -e '.[dev]'
python -m pytest -q
```

Browser tests use local fixture pages and a faked model, so no API key is needed. See [CONTRIBUTING.md](https://github.com/rinshadkk/selfbrowse/blob/main/CONTRIBUTING.md).

## License

MIT.

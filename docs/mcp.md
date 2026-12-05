# Use it from Claude, VS Code and other MCP clients

Selfbrowse can run as an [MCP](https://modelcontextprotocol.io) server, so an assistant can use it as its browser:

```bash
pip install 'selfbrowse[mcp]'
playwright install chromium
```

It offers two kinds of tools, and `--modes` chooses which ones the assistant gets (see [Who sees the pages](#who-sees-the-pages-modes)):

- **`browse(task)`** (task mode). Selfbrowse runs its own model loop and returns only the answer, so the assistant never reads the pages. This is where most of the token saving is. It needs `--model`, for example `ollama:qwen3.6` (free, local) or `anthropic:claude-haiku-4-5`.
- **`browser_snapshot`, `browser_click`, `browser_type`, `browser_select`, `browser_goto`, `browser_read`, `browser_find`, `browser_scroll`, `browser_press`, `browser_back`, `browser_switch_tab`, `browser_close_tab`, `browser_drag`** (step mode), plus `browser_upload` when the server is started with `--file PATH` (repeatable; only those files can be attached). The assistant drives the browser and reads Selfbrowse's short numbered list instead of a screenshot. No model is needed on the server. We have not measured how this compares with other browser tools.

## Who sees the pages: `--modes`

`--modes` says which tools the server offers. It is the switch that decides whether the assistant ever reads a page.

| `--modes` | Tools offered | Who reads the pages | Model on the server |
|---|---|---|---|
| `task` | `browse` only | The model you start the server with, such as a local one. The assistant gets back only the answer. | Needed (`--model`) |
| `step` | the `browser_*` tools only | The assistant itself | Not needed |
| `task,step` (default) | both | Whichever tool the assistant picks | Needed for `browse` |

`--modes task` is the one that makes "the assistant never sees the pages" hold. With the default, an assistant can call `browser_snapshot` and read any page, whatever model you gave `browse`. Leaving out `step` removes those tools.

## What each setup sends

- **`--modes task` with a local model** (`ollama:...`). Page text goes to your local model and nowhere else. The assistant, which may be a cloud model, sees the task it wrote and the answer. If you turn on `--redact-pii`, the answer comes back with placeholders such as `<EMAIL_1>`, not real values.
- **`--modes task` with a hosted model** (`anthropic:...`). Page text goes to that provider, masked if redaction is on. The assistant sees only the answer.
- **`--modes step`**. Every page snapshot the assistant reads, masked if redaction is on, goes to the model behind the assistant. For Claude, that is Claude's cloud model. Selfbrowse cannot keep those pages local, because the assistant is the one reading them. Use `--modes task` with a local model if the pages must stay on your machine.

## Protections are off by default

Starting `selfbrowse-mcp` with no flags turns on only the fixed protections: web addresses only, no local or private addresses, and no model-written code. It does **not** mask personal data, warn about instructions in page text, block risky clicks, or limit the sites. Each of those is a flag:

| To get | Add |
|---|---|
| Emails, phones, SSNs, cards and passport numbers masked | `--redact-pii` (and `--redact-presidio` for names) |
| Warnings about instruction-like page text | `--watch-injection` |
| Risky clicks (Buy, Pay, Delete, Send, sign-out) refused | `--block-risky` |
| Only the sites you name | `--allow-domain example.com` (repeat for more) |
| A secret typed only on its own site | `--secret-site NAME=example.com` |

The flags work in both modes. `--block-risky` refuses and does not ask, because there is nobody to ask in a terminal.

## Ready-made setups

**1. Private: a local model reads the pages, the assistant sees only answers.**

```json
{
  "mcpServers": {
    "selfbrowse": {
      "command": "selfbrowse-mcp",
      "args": ["--modes", "task", "--model", "ollama:qwen3.6",
               "--redact-pii", "--block-risky", "--watch-injection",
               "--allow-domain", "example.com", "--headed"]
    }
  }
}
```

The same with Claude Code: `claude mcp add selfbrowse -- selfbrowse-mcp --modes task --model ollama:qwen3.6 --redact-pii --block-risky --watch-injection --allow-domain example.com --headed`

**2. Claude is the only model: no local model, no `--model`.**

```json
{
  "mcpServers": {
    "selfbrowse": {
      "command": "selfbrowse-mcp",
      "args": ["--modes", "step", "--redact-pii", "--block-risky",
               "--watch-injection", "--allow-domain", "example.com"]
    }
  }
}
```

Claude reads the numbered page list and picks each action. Nothing else is installed or run, but the pages go to Claude's cloud model (see above), and `--max-tokens` and `--max-seconds` do not apply here.

**3. A signed-in site, with the password kept out of the model.**

```json
{
  "mcpServers": {
    "selfbrowse": {
      "command": "selfbrowse-mcp",
      "args": ["--modes", "task", "--model", "ollama:qwen3.6",
               "--allow-domain", "example.com", "--secret-site", "pw=example.com",
               "--redact-pii", "--block-risky", "--headed"],
      "env": {"SELFBROWSE_SECRET_user": "me@example.com", "SELFBROWSE_SECRET_pw": "..."}
    }
  }
}
```

The assistant writes `browse("Sign in with <secret:user> and <secret:pw>, then report my latest order number")`. Put the real password in your client's secret store or environment, not in a file you commit.

**4. A research run on a budget.** Both limits apply to `browse` runs only.

```bash
claude mcp add selfbrowse -- selfbrowse-mcp --modes task --model anthropic:claude-haiku-4-5 \
  --allow-domain wikipedia.org --max-tokens 60000 --max-seconds 120 --no-learn
```

**5. Both modes, with the guardrails on.** The default `--modes task,step` suits a trusted assistant that sometimes wants to look at a page itself and sometimes wants a cheap model to do the whole task.

```bash
claude mcp add selfbrowse -- selfbrowse-mcp --model ollama:qwen3.6 --redact-pii --block-risky --allow-domain example.com
```

**6. Step by step, for an assistant that uploads a file.** Only the files you name can be attached.

```bash
claude mcp add selfbrowse -- selfbrowse-mcp --modes step --file ~/Documents/resume.pdf --allow-domain jobs.example.com --block-risky
```

**VS Code** (Copilot agent mode): add to `.vscode/mcp.json`:

```json
{
  "servers": {
    "selfbrowse": {
      "command": "selfbrowse-mcp",
      "args": ["--model", "ollama:qwen3.6", "--headed", "--channel", "chrome", "--allow-domain", "example.com"]
    }
  }
}
```

**Claude Code:** `claude mcp add selfbrowse -- selfbrowse-mcp --model ollama:qwen3.6 --headed`

**Claude Desktop** (`claude_desktop_config.json`): `{"mcpServers": {"selfbrowse": {"command": "selfbrowse-mcp", "args": ["--model", "ollama:qwen3.6"]}}}`

Client config formats change between versions, so check your client's MCP docs if one of these is rejected.

Things to know:

- **Guardrails apply.** Use `--allow-domain`, `--block-domain`, `--block-risky`, `--redact-pii` (with `--pii-kinds`), `--redact-presidio` (with `--presidio-entities` and `--presidio-model`), `--watch-injection` and `--allow-local`; `--max-tokens` and `--max-seconds` apply to `browse` only. They are all off until you pass them (see [Protections are off by default](#protections-are-off-by-default)). There is nobody to ask in a terminal, so a risky click is refused, not confirmed; your client's own tool-approval prompt is a second check.
- **Budgets limit `browse` only.** `--max-tokens` and `--max-seconds` stop a `browse` run. In step mode the assistant makes the calls, so Selfbrowse has nothing to count; use your client's own limits. `--max-steps` is also a `browse` setting.
- **Learning is `browse` only.** Selfbrowse reads and writes site knowledge (click sequences that worked) only inside `browse`. Step mode never learns. `--no-learn` turns it off for `browse` too; see [What the agent can do](tools.md#how-learning-works).
- **No terminal hand-off.** Stdout carries the protocol. When a CAPTCHA or login needs a person, the tool result says so; start the server with `--headed` so there is a window to finish it in.
- **Secrets:** set `SELFBROWSE_SECRET_<name>` in the server's environment; the assistant writes `<secret:name>` and never sees the value. Say which site each one belongs to with `--secret-site NAME=example.com`. Without that, `browser_type` types a secret only with `--allow-domain`, and `browse` only on a site its task names or one on the allow list. A task here is written by the calling assistant, so tie anything that matters.
- **One browser per server.** Task mode and step mode share it, so a `browse` run starts from the page your step tools left open.
- **Closing the window is fine.** The browser opens on the first tool call and stays open between calls, so tabs and logins carry over. If you close the window, the next call opens a fresh browser and the tool result says so. Tabs are gone; logins come back only if you set `--profile`.
- **`--idle-close MINUTES`** closes the browser after that many minutes without a tool call, and the next call opens it again. Off by default. Use it with `--profile` so you stay signed in.
- Only `mcp` 2.x was tested. Selfbrowse also tries the 1.x import, but that path is untested.

## Signing in to Google (and other strict sites)

Google refuses to sign in a browser it sees being driven by automation ("This browser or app may not be secure"). Typing the password in the window does not help. Sign in once yourself, outside Selfbrowse, in a real Chrome with its own profile folder, then let Selfbrowse reuse that folder:

1. Quit any Selfbrowse server (and Claude Desktop, if it runs the extension) so the folder is not in use.
2. Open Chrome with a separate profile folder and sign in. On a Mac:
   ```bash
   "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" --user-data-dir="$HOME/selfbrowse-chrome"
   ```
   On Windows: `"C:\Program Files\Google\Chrome\Application\chrome.exe" --user-data-dir="%USERPROFILE%\selfbrowse-chrome"`. Quit Chrome when you are signed in.
3. Start Selfbrowse with real Chrome and that folder: `selfbrowse-mcp --channel chrome --profile ~/selfbrowse-chrome --headed`. In the Claude Desktop extension, turn on **Use installed Chrome** and pick the folder as **Browser profile**.

`--channel chrome` matters: Chrome encrypts the saved login with its own key, which the bundled Chromium cannot read. Use a separate folder, not your everyday Chrome profile: Chrome does not allow automation of its default profile, and the agent should only see the accounts you signed in for it.


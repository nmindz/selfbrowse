"""Command line: ``selfbrowse "find the top story on Hacker News"``."""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

from selfbrowse import __version__, _about


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog=_about.NAME, description="Run a browser task described in plain language.")
    p.add_argument("task", nargs="*", help='the task, or "sites" / "forget <domain>" / "flow list|run|show <name or file>"')
    p.add_argument("-m", "--model", default=os.environ.get(f"{_about.ENV_PREFIX}MODEL", "anthropic:claude-haiku-4-5"),
                   help="provider:model (default: anthropic:claude-haiku-4-5), or your own model as module:Name or ./file.py:Name")
    p.add_argument("--headed", action="store_true", help="show the browser window")
    p.add_argument("--max-steps", type=int, default=100, help="stop after N tool calls (default: 100)")
    p.add_argument("--profile", help="folder to keep cookies/logins between runs")
    p.add_argument("--channel", help="use an installed browser: chrome or msedge")
    p.add_argument("--stealth", action="store_true", help="use Patchright to reduce bot detection")
    rb = p.add_argument_group("remote browser")
    rb.add_argument("--cdp-url", metavar="URL", default=os.environ.get(f"{_about.ENV_PREFIX}CDP_URL"),
                    help="attach to a running browser over CDP (wss://... from a cloud provider, or http://localhost:9222) "
                         "instead of launching one; $SELFBROWSE_CDP_URL also works")
    rb.add_argument("--cdp-header", action="append", default=[], metavar="NAME=VALUE", help="header for the CDP connection (repeatable)")
    rb.add_argument("--cloud", choices=["agentcore"], help="start a session on a managed browser: agentcore = Amazon Bedrock AgentCore (needs selfbrowse[aws])")
    rb.add_argument("--cloud-region", metavar="REGION", help="AWS region for --cloud agentcore (default: $AWS_REGION, else us-east-1)")
    rb.add_argument("--cloud-browser", metavar="ID", help="AgentCore browser id (default: aws.browser.v1)")
    p.add_argument("--page-text", type=int, default=0, metavar="N",
                   help="also send up to N characters of the text on screen with every page list (more tokens, fewer read calls)")
    p.add_argument("--max-output-tokens", type=int, default=2048, metavar="N",
                   help="cap on each model reply (raise for reasoning models that think at length; default 2048)")
    p.add_argument("--vision", action="store_true", help="allow screenshots (more tokens)")
    p.add_argument("--record-video", metavar="DIR",
                   help="record a video of the browser page (WebM) into DIR; saved when the run ends. Not redacted")
    p.add_argument("--screenshots", metavar="DIR",
                   help="save a screenshot after every step, plus an index.html, in a new folder under DIR (evidence; the images are not redacted and are not sent to the model)")
    g = p.add_argument_group("observability")
    g.add_argument("--trace", action="store_true", help="record the run to ~/.selfbrowse/traces/")
    g.add_argument("--show-prompts", action="store_true", help="print every model request to stderr")
    g.add_argument("--trace-hashes", action="store_true", help="trace sizes/hashes instead of prompt text")
    g.add_argument("--otel", metavar="URL", help="export spans to an OTLP/HTTP endpoint, e.g. http://localhost:4318")
    g.add_argument("--otel-content", action="store_true", help="also attach task/prompt text to spans")
    g.add_argument("--full", action="store_true", help="with 'trace show': include full prompts")
    r = p.add_argument_group("guardrails")
    r.add_argument("--allow-domain", action="append", default=[], metavar="DOMAIN", help="only visit these sites (repeatable)")
    r.add_argument("--block-domain", action="append", default=[], metavar="DOMAIN", help="never visit these sites (repeatable)")
    r.add_argument("--allow-local", action="store_true",
                   help="let the agent open addresses on this computer or a private network (localhost, 192.168.x.x, ...). "
                        "Without it, only hosts named in the task or given with --allow-domain")
    r.add_argument("--confirm-risky", action="store_true", help="ask before buy/pay/delete/send/sign-out clicks")
    r.add_argument("--redact-pii", action="store_true", help="mask emails, phones, SSNs, cards and labelled passport numbers in page text sent to the model")
    r.add_argument("--pii-kinds", default="", metavar="LIST",
                   help="with --redact-pii, which kinds to mask, comma-separated: card, ssn, phone, email, passport, and passport_any "
                        "(every passport-shaped value even without a label; also hides look-alike order and booking codes). "
                        "'all' is the default set, e.g. all,passport_any. Implies --redact-pii")
    r.add_argument("--redact-presidio", action="store_true",
                   help="also mask names and other personal data with Microsoft Presidio (needs selfbrowse[presidio])")
    r.add_argument("--presidio-entities", default="", metavar="LIST",
                   help="Presidio entities to mask, comma-separated (default: person, email, phone, card, ssn, ...)")
    r.add_argument("--presidio-model", default="en_core_web_sm", metavar="NAME",
                   help="spaCy model for Presidio (default en_core_web_sm; en_core_web_lg is more accurate)")
    r.add_argument("--no-restore", action="store_true",
                   help="with --redact-pii/--redact-presidio: mask for good as [email]. By default the model sees "
                        "<EMAIL_1>, the real value is typed back on the same site, and your answer shows the real values")
    r.add_argument("--review-payload", nargs="?", const="when-flagged", choices=["always", "when-flagged"], metavar="MODE",
                   help="stop and show the exact request before each model call. 'when-flagged' (the default if no mode is "
                        "given) stops only when something looks personal; 'always' stops every time. You send, send with the "
                        "flagged text masked, or stop. With no terminal the run stops")
    r.add_argument("--watch-injection", action="store_true", help="warn on instruction-like page text and confirm risky actions")
    r.add_argument("--max-tokens", type=int, metavar="N", help="stop the run past N total tokens")
    r.add_argument("--max-seconds", type=float, metavar="S", help="stop the run past S seconds")
    p.add_argument("--file", action="append", default=[], metavar="PATH",
                   help="a local file the agent may upload (repeatable). Without it the upload tool is not offered")
    p.add_argument("--secret", action="append", default=[], metavar="NAME",
                   help="make a secret available as <secret:NAME>; value comes from $SELFBROWSE_SECRET_NAME, "
                        "or is asked for without echo (repeatable)")
    p.add_argument("--secret-site", action="append", default=[], metavar="NAME=DOMAIN",
                   help="type secret NAME only on DOMAIN and its subdomains ('*' for any site). Without it, a secret is "
                        "typed only on a site named in the task or given with --allow-domain")
    p.add_argument("--permissions", default="", metavar="LIST",
                   help="grant browser permissions to every site, comma-separated, e.g. notifications,geolocation "
                        "(default: none)")
    p.add_argument("--dialogs", choices=["auto", "accept", "dismiss"], default="auto",
                   help="JavaScript alert/confirm/prompt: auto accepts alerts and declines choices (default)")
    p.add_argument("--no-handoff", action="store_true", help="never pause for a person (CAPTCHA, login, 2FA)")
    p.add_argument("--no-learn", action="store_true", help="do not read or write site knowledge")
    p.add_argument("--save-flow", metavar="NAME|FILE",
                   help="when the run succeeds, save every step as a flow that 'selfbrowse flow run NAME' replays with no model. "
                        "A bare NAME is kept in ~/.selfbrowse/flows/; a path (with a folder or .json) is used as given")
    fg = p.add_argument_group("flow run: optional model steps (off unless you pass them; both use -m)")
    fg.add_argument("--answer-with-model", action="store_true",
                    help="after the last step, send the text the flow read to the model (one call) and print its answer to the task")
    fg.add_argument("--repair-with-model", action="store_true",
                    help="if a step cannot find its element, let the model carry on from that page and finish the task")
    fg.add_argument("--repair-max-steps", type=int, default=15, metavar="N", help="with --repair-with-model: at most N actions (default 15)")
    fg.add_argument("--save-repaired", metavar="NAME|FILE", help="with --repair-with-model: save the flow, updated with what the model did, to FILE (never overwrites the original)")
    fg.add_argument("--ask", metavar="TEXT", help="with --answer-with-model or --repair-with-model: the question or task to give the model (default: the flow's description)")
    p.add_argument("--param", action="append", default=[], metavar="NAME=VALUE",
                   help="with 'flow run': set a flow parameter (repeatable); see 'flow show' for the names")
    p.add_argument("--json", action="store_true", help="print the result as JSON")
    p.add_argument("-q", "--quiet", action="store_true", help="do not print each step")
    p.add_argument("--version", action="version", version=f"{_about.NAME} {__version__}")
    args = p.parse_args(argv)

    home = Path(os.environ.get(f"{_about.ENV_PREFIX}HOME") or Path.home() / _about.HOME_DIRNAME)

    if args.task and args.task[0] == "sites":
        from selfbrowse.knowledge import SiteKnowledge
        domains = SiteKnowledge(home / "sites").domains()
        print("\n".join(domains) if domains else "No sites learned yet.")
        return 0
    if args.task and args.task[0] == "forget":
        from selfbrowse.knowledge import SiteKnowledge
        if len(args.task) < 2:
            p.error("usage: selfbrowse forget <domain>")
        print("forgot" if SiteKnowledge(home / "sites").forget(args.task[1]) else "nothing stored for that domain")
        return 0
    if args.task and args.task[0] == "flow":
        explicit_model = bool(os.environ.get(f"{_about.ENV_PREFIX}MODEL")) or any(
            a in ("-m", "--model") or a.startswith("--model=") for a in (argv if argv is not None else sys.argv[1:]))
        return _flow_command(args, p, explicit_model, home)
    if args.task and args.task[0] == "trace":
        return _trace_command(args.task[1:], home / "traces", args.full, p)
    if not args.task:
        p.error("give a task, e.g. selfbrowse \"open example.com and tell me the heading\"")

    secrets = _load_secrets(args.secret, p)
    secret_sites = _secret_sites(args.secret_site, secrets, p)

    from selfbrowse.agent import BrowseAgent
    from selfbrowse.browser import Browser, BrowserError
    from selfbrowse.llm import LLMError

    from selfbrowse import guardrails as gr

    guards = gr.build_guards(allow=args.allow_domain, block=args.block_domain, confirm_risky=args.confirm_risky,
                             redact_pii=args.redact_pii, watch_injection=args.watch_injection,
                             max_tokens=args.max_tokens, max_seconds=args.max_seconds,
                             presidio=args.redact_presidio,
                             presidio_entities=[x.strip() for x in args.presidio_entities.split(",") if x.strip()],
                             presidio_model=args.presidio_model, restore=not args.no_restore,
                             pii_kinds=_pii_kinds(args.pii_kinds, p))
    if args.no_restore and not (args.redact_pii or args.pii_kinds or args.redact_presidio):
        p.error("--no-restore needs --redact-pii or --redact-presidio")
    try:
        for g in guards:
            getattr(g, "check_ready", lambda: None)()
    except RuntimeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    from selfbrowse.agent import sites_in_text
    nowhere = [n for n in secrets if n not in secret_sites]
    if nowhere and not args.allow_domain and not sites_in_text(" ".join(args.task)) and not args.quiet:
        print(f"note: no site is given for secret(s) {', '.join(nowhere)}, so they will not be typed. Name the site in the "
              f"task, or add --secret-site {nowhere[0]}=example.com", file=sys.stderr)

    def show(step) -> None:
        if not args.quiet and not args.json:
            tag = (" (learned: replayed from saved flow, no model call)" if step.from_cache
                   else " (learned: used saved notes about this site)" if step.used_notes else "")
            tokens = f"  [{step.input_tokens:,} in / {step.output_tokens:,} out]" if step.input_tokens or step.output_tokens else "  [0 tokens]"
            print(f"  {step.number:>2}. {step.tool} {json.dumps(step.input, ensure_ascii=False)}{tokens}{tag}", file=sys.stderr)

    from selfbrowse.cloud import CloudError, remote_kwargs
    try:
        remote = remote_kwargs(cdp_url=args.cdp_url, headers=args.cdp_header, cloud=args.cloud,
                               region=args.cloud_region, identifier=args.cloud_browser)
    except CloudError as exc:
        p.error(str(exc))
    if remote and (args.record_video or args.profile or args.channel):
        p.error("--record-video, --profile and --channel do not apply to a remote browser (the provider runs it)")
    try:
        browser = Browser(headless=not args.headed, channel=args.channel, user_data_dir=args.profile, stealth=args.stealth,
                          permissions=[x.strip() for x in args.permissions.split(",") if x.strip()], dialogs=args.dialogs, record_video_dir=args.record_video,
                          **remote)
        agent = BrowseAgent(" ".join(args.task), llm=args.model, browser=browser, max_steps=args.max_steps,
                      learn=not args.no_learn, save_flow=args.save_flow, handoff=False if args.no_handoff else "auto", vision=args.vision, screenshots=args.screenshots, page_text=args.page_text, max_output_tokens=args.max_output_tokens, home=home,
                      on_step=show, guardrails=guards, allow_local=args.allow_local, sensitive=secrets, sensitive_sites=secret_sites, secrets_on_task_sites_only=True, files=args.file, trace=args.trace, show_prompts=args.show_prompts,
                      trace_content=not args.trace_hashes, otel=args.otel, otel_content=args.otel_content,
                      review_payload=(args.review_payload or "").replace("-", "_") or None)
        started = time.perf_counter()
        try:
            result = agent.run()
            elapsed = time.perf_counter() - started
            if browser.live_view_url and not args.quiet and not args.json:
                print("  (live view was: " + browser.live_view_url + ")", file=sys.stderr)
        finally:
            browser.close()
    except (LLMError, BrowserError, CloudError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(result.to_dict(), indent=2, ensure_ascii=False))
    else:
        print(result.output if result.success else f"FAILED: {result.error or result.output}")
        u = result.usage
        if agent.trace_path:
            print(f"[trace: {agent.trace_path}]", file=sys.stderr)
        if agent.flow_path:
            print(f"[flow saved: {agent.flow_path}  replay it with no model: selfbrowse flow run {args.save_flow}]", file=sys.stderr)
        elif args.save_flow and result.success:
            print("[no flow saved: the run had nothing worth replaying]", file=sys.stderr)
        if agent.screenshots_dir:
            print(f"[screenshots: {agent.screenshots_dir}]", file=sys.stderr)
        for v in (browser.video_paths() if args.record_video else []):
            print(f"[video: {v}]", file=sys.stderr)
        print(f"[{result.steps} steps, {u.calls} model calls, {u.total_input} in / {u.output_tokens} out tokens, {_elapsed(elapsed)}]", file=sys.stderr)
    return 0 if result.success else 1


def _flow_command(args: argparse.Namespace, parser: argparse.ArgumentParser, explicit_model: bool = False,
                  home: "Path | None" = None) -> int:
    """``selfbrowse flow list | show NAME | run NAME [--param NAME=VALUE]``: no model unless you ask for one.

    NAME is a flow saved by name (``<home>/flows/NAME.json``) or a path to a flow file."""
    home = home or Path(os.environ.get(f"{_about.ENV_PREFIX}HOME") or Path.home() / _about.HOME_DIRNAME)
    from selfbrowse import flow as fl

    rest = args.task[1:]
    if rest == ["list"]:
        found = fl.list_flows(home)
        if not found:
            print(f"No saved flows yet. Record one with --save-flow NAME (kept in {fl.flows_dir(home)}).")
        for path in found:
            try:
                d = fl.load_flow(path)
                print(f"{path.stem}  {d.get('description', '')[:70]}")
            except fl.FlowError:
                print(f"{path.stem}  (not a valid flow file)")
        return 0
    if len(rest) != 2 or rest[0] not in ("run", "show"):
        parser.error("usage: selfbrowse flow list | flow show NAME|FILE | flow run NAME|FILE [--param NAME=VALUE] [--headed]")
    flow_file = fl.resolve_flow_path(rest[1], home)
    try:
        data = fl.load_flow(flow_file)
    except fl.FlowError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if rest[0] == "show":
        print(f"{data.get('name', '')}: {data.get('description', '')}")
        print(f"sites:   {', '.join(data.get('domains', [])) or '-'}")
        params = data.get("params", {})
        print("params:  " + ("; ".join(f"{k}={v['default']!r}" if "default" in v else f"{k} (required)" for k, v in params.items()) or "-"))
        print(f"secrets: {', '.join(data.get('secrets', [])) or '-'}")
        print("steps:")
        defaults = {k: str(v.get("default", "")) for k, v in params.items()}
        for n, step in enumerate(data["steps"], 1):
            print(f"  {n:>2}. {fl.describe_step(step, defaults)}")
        return 0

    given: dict[str, str] = {}
    if args.secret_site:
        parser.error("--secret-site is for a task; a saved flow already stays on the sites it was recorded on")
    for item in args.param:
        name, eq, value = item.partition("=")
        if not eq:
            parser.error(f"--param {item!r}: use NAME=VALUE")
        given[name] = value
    for name, spec in data.get("params", {}).items():       # a value the flow needs and has no default for: ask
        if name not in given and "default" not in spec and sys.stdin.isatty():
            given[name] = input(f"Value for parameter '{name}': ")
    secrets = {k[len(f"{_about.ENV_PREFIX}SECRET_"):]: v for k, v in os.environ.items()
               if k.startswith(f"{_about.ENV_PREFIX}SECRET_") and len(k) > len(f"{_about.ENV_PREFIX}SECRET_")}

    from selfbrowse import guardrails as gr
    from selfbrowse.browser import Browser, BrowserError
    from selfbrowse.handoff import terminal_handler

    guards = gr.build_guards(allow=args.allow_domain, block=args.block_domain, max_seconds=args.max_seconds)
    uses_model = args.answer_with_model or args.repair_with_model
    llm = None
    if uses_model:
        if not explicit_model:                       # never fall back to the default model: that would spend money unasked
            print("error: --answer-with-model and --repair-with-model need a model: add -m provider:model (or set $SELFBROWSE_MODEL)",
                  file=sys.stderr)
            return 2
        from selfbrowse.llm import LLMError, make_llm
        try:
            llm = make_llm(args.model)
        except LLMError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
    elif args.save_repaired or args.ask:
        parser.error("--save-repaired and --ask need --repair-with-model or --answer-with-model")

    def show(n: int, total: int, text: str) -> None:
        if not args.quiet and not args.json:
            print(f"  {n:>2}/{total} {text}", file=sys.stderr)

    try:
        browser = Browser(headless=not args.headed, channel=args.channel, user_data_dir=args.profile, stealth=args.stealth,
                          permissions=[x.strip() for x in args.permissions.split(",") if x.strip()], dialogs=args.dialogs)
        try:
            browser.start()
            runner = fl.FlowRunner(data, browser, params=given, secrets=secrets, guardrails=guards,
                                   handler=terminal_handler if args.headed else None, on_step=show,
                                   llm=llm, answer_with_model=args.answer_with_model, repair_with_model=args.repair_with_model,
                                   repair_max_steps=args.repair_max_steps, task=args.ask, allow_local=args.allow_local)
            result = runner.run()
        finally:
            browser.close()
    except (fl.FlowError, BrowserError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:                          # a model that cannot be reached, a bad key
        if not uses_model:
            raise
        print(f"error: {exc}", file=sys.stderr)
        return 2

    saved = None
    if args.save_repaired and result.repaired_flow:
        if fl.resolve_flow_path(args.save_repaired, home).resolve() == flow_file.resolve():
            print("error: --save-repaired will not overwrite the original flow; give another file name", file=sys.stderr)
        else:
            saved = fl.save_flow(result.repaired_flow, fl.resolve_flow_path(args.save_repaired, home))

    if args.json:
        print(json.dumps(result.to_dict(), indent=2, ensure_ascii=False))
    else:
        print(result.output if result.success else f"FAILED: {result.error}")
        if result.repaired_by_model:
            print(f"[step {result.repaired_at} could not run, so the model took over for {result.repaired_steps} step(s)"
                  + (f"; repaired flow saved: {saved}" if saved else "; add --save-repaired FILE to keep the repaired flow") + "]", file=sys.stderr)
        if result.warning:
            print(f"[warning: {result.warning}]", file=sys.stderr)
        print(f"[{result.steps_run}/{result.total_steps} steps, {result.model_calls} model calls, {result.tokens:,} tokens, {_elapsed(result.seconds)}]", file=sys.stderr)
    return 0 if result.success else 1


def _elapsed(seconds: float) -> str:
    """``8.4s`` under a minute, ``2m 05s`` after."""
    if round(seconds, 1) < 60:
        return f"{seconds:.1f}s"
    m, s = divmod(int(round(seconds)), 60)
    return f"{m}m {s:02d}s"


def _load_secrets(names: list[str], parser: argparse.ArgumentParser) -> dict[str, str]:
    """Secrets from SELFBROWSE_SECRET_<NAME> env vars (all of them), plus any --secret NAME asked for without echo."""
    prefix = f"{_about.ENV_PREFIX}SECRET_"
    secrets = {k[len(prefix):]: v for k, v in os.environ.items() if k.startswith(prefix) and len(k) > len(prefix)}
    for name in names:
        if name in secrets:
            continue
        if not sys.stdin.isatty():
            parser.error(f"--secret {name}: set ${prefix}{name}, or run in a terminal to be asked")
        import getpass
        secrets[name] = getpass.getpass(f"Value for secret '{name}' (not shown): ")
    return secrets


def _secret_sites(items: list[str], secrets: dict[str, str], parser: argparse.ArgumentParser) -> dict[str, str]:
    """``--secret-site NAME=DOMAIN`` entries. A mistake stops the run: a silently ignored one would leave a secret loose."""
    from selfbrowse.agent import normalize_site

    sites: dict[str, str] = {}
    for item in items:
        name, _, value = item.partition("=")
        site = normalize_site(value)
        if not site:
            parser.error(f"--secret-site {item!r}: use NAME=DOMAIN, for example pw=example.com")
        if name not in secrets:
            parser.error(f"--secret-site {item!r}: there is no secret called {name!r}")
        if sites.get(name, site) != site:
            parser.error(f"--secret-site: {name!r} is given two sites; a secret belongs to one")
        sites[name] = site
    return sites


def _trace_command(rest: list[str], directory: Path, full: bool, parser: argparse.ArgumentParser) -> int:
    from selfbrowse import trace as tr

    if not rest or rest[0] not in ("list", "show"):
        parser.error("usage: selfbrowse trace list | selfbrowse trace show <run-id|latest> [--full]")
    if rest[0] == "list":
        rows = tr.summarize_dir(directory)
        if not rows:
            print("No traces yet. Run a task with --trace.")
        for r in rows:
            ok = {True: "ok  ", False: "FAIL", None: "?   "}[r["success"]]
            print(f"{r['id']}  {ok} {r['calls']} calls  {r['tokens'] or '?':>7} tokens  {str(r['task'])[:60]}")
        return 0
    path = tr.find(directory, rest[1] if len(rest) > 1 else "latest")
    if not path:
        print("no such trace", file=sys.stderr)
        return 1
    print(tr.render(tr.load(path), full=full))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


def _pii_kinds(value: str, p: argparse.ArgumentParser) -> "tuple[str, ...] | None":
    if not value.strip():
        return None
    from selfbrowse.guardrails import pii_kinds_from
    try:
        return pii_kinds_from(value)
    except ValueError as exc:
        p.error(f"--pii-kinds: {exc}")

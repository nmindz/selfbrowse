"""The agent loop."""
from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

from selfbrowse import _about
from selfbrowse.browser import dialog_note
from selfbrowse.flow import FlowError, FlowRecorder, resolve_flow_path, save_flow
from selfbrowse.guardrails import Action, AllowedDomains, Block, Confirm, Guardrail, Guards, PublicOnly, RunState, SafeUrls, _host, hostname, hosts_in_text
from selfbrowse.knowledge import SiteKnowledge, domain_of
from selfbrowse.llm import LLM, LLMError, make_llm
from selfbrowse.handoff import Handler, HandoffRequest, detect_block, terminal_handler
from selfbrowse.prompts import FULL_READ_CHARS, HUMAN_RULE, KEEP_READS, OLD_PAGE, OLD_READ, PAGE_SEP, READ_PREFIX, SYSTEM, date_note
from selfbrowse.tools import build_tools, extract_text_tool_call, looks_like_junk, normalize_args
from selfbrowse.trace import Tracer, TracingLLM
from selfbrowse.types import RunResult, Step, Usage

_SECRET_RE = re.compile(r"<secret:([A-Za-z0-9_\-]+)>")
_SITE_HOST = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}|localhost|\d{1,3}(?:\.\d{1,3}){3}")


def normalize_site(value: str) -> str:
    """``https://www.Shop.example/login`` -> ``shop.example``. Empty when it is not a website address.
    ``*`` stays ``*``: any site, said on purpose."""
    v = str(value).strip().lower()
    if not v:
        return ""
    if v == "*":
        return v
    try:
        host = (urlparse(v if "://" in v else "//" + v).hostname or "").removeprefix("www.")
    except ValueError:
        return ""
    return host if _SITE_HOST.fullmatch(host) else ""


def site_allows(site: str, url: str) -> bool:
    """Is ``url`` on ``site`` or one of its subdomains? (``www.`` and ports do not matter.) ``*`` is any site."""
    if site == "*":
        return True
    host = _host(url)
    return bool(site) and (host == site or host.endswith("." + site))


def sites_in_text(text: str) -> list[str]:
    """The websites written in a task: ``example.com``, ``https://shop.example/login``, ``localhost:3000``.
    An email address is not one: ``me@gmail.com`` does not name gmail.com."""
    return list(dict.fromkeys(site for host in hosts_in_text(text) if (site := normalize_site(host)) not in ("", "*")))


def secrets_refused(text: str, url: str, sites: dict[str, str], known: "set[str] | dict[str, str]",
                    named: "list[str] | None", guards: Guards) -> "list[tuple[str, str]]":
    """The secrets in ``text`` that must not be typed on the page at ``url``, as ``(name, why)``.

    A secret tied to a site (``sites``) is typed only there. When ``named`` is a list, a secret with no site is typed
    only on one of those sites or on a site of an ``AllowedDomains`` guardrail; ``None`` lets it be typed anywhere."""
    allowed = [g for g in guards.items if isinstance(g, AllowedDomains)]
    refused = []
    for name in dict.fromkeys(_SECRET_RE.findall(text)):
        if name in sites:
            if not site_allows(sites[name], url):
                refused.append((name, f"is saved for {sites[name]}"))
        elif name in known and named is not None:
            listed = bool(allowed) and bool(_host(url)) and all(g.check_url(url) is None for g in allowed)
            if not listed and not any(site_allows(s, url) for s in named):
                refused.append((name, "is not tied to a site, and the task does not name this one"))
    return refused


_NOT_LEARNED = ("Error:", "Blocked", "The person declined")
_DISMISS_RE = re.compile(r"\b(accept|agree|allow|close|dismiss|got it|no thanks|not now|reject|decline|ok|okay|continue)\b", re.I)
_NUDGE = "Reply with exactly one tool call (tools: {tools}). To finish, call done with your answer."
_CUT_OFF = ("Your reply was cut off before you chose an action. Think in one or two short sentences, "
            "then call exactly one tool (tools: {tools}).")
MAX_NUDGES = 3
MAX_ERROR_STREAK = 6


class BrowseAgent:
    """
    Args:
        task: what to do, in plain language.
        llm: ``"provider:model"`` string or any object implementing :class:`selfbrowse.llm.LLM`.
        browser: an existing :class:`selfbrowse.Browser`; one is created (headless) if omitted.
        max_steps: hard cap on tool calls.
        learn: read and write per-site knowledge (replay known flows, remember facts).
        vision: let the model request screenshots (off by default; costs tokens).
        screenshots: folder to save one image per step as evidence (``step-01.jpg``, ...) plus an
            ``index.html`` of the run, in a new sub-folder per run. The images show the page as it
            really is, so redaction guardrails do not apply to them. Not sent to the model.
        handoff: what to do when only a person can continue (CAPTCHA, login, 2FA...).
            ``"auto"`` (default): ask in the terminal if the browser window is visible, otherwise
            stop with a clear error; ``False``: never; or your own ``callable(HandoffRequest) -> bool``
            (return True once the person is done). Needs ``Browser(headless=False)`` / ``--headed``.
        max_handoffs: stop after this many hand-offs in one run.
        guardrails: list of :mod:`selfbrowse.guardrails` objects (domain limits, confirm-risky,
            PII redaction, budgets, your own). ``SafeUrls`` (http/https only) is always added unless
            ``safe_urls=False``.
        trace: record the run as JSON lines. ``True`` → ``<home>/traces``; or a folder path; or a
            :class:`selfbrowse.trace.Tracer`. See ``selfbrowse trace show latest``.
        show_prompts: print every model request (what is actually sent) to stderr.
        trace_content: ``False`` stores sizes and hashes instead of prompt text.
        redact_trace: ``callable(str) -> str`` applied to all text written to the trace.
        on_llm_request: ``callable(system=, messages=, tools=, n=)`` called before every model call.
        otel: OTLP endpoint (e.g. ``"http://localhost:4318"``) to export spans; needs ``selfbrowse[otel]``.
        otel_content: also attach task/prompt text to spans (off by default).
        max_output_tokens: cap on each model reply. Reasoning models that think at length may need more;
            a reply that hits the cap is answered with a request to be brief.
        page_text: send up to this many characters of on-screen text with every page list (0 = off).
            Fewer ``read`` calls, more tokens per step.
        files: local files the model may upload with the ``upload`` tool (paths). Only these can be uploaded;
            the model sees their names, never their folders. Without this the tool is not offered.
        sensitive: ``{"NAME": "value"}``. The model writes ``<secret:NAME>``; Selfbrowse substitutes the
            real value only when typing, so secrets never enter the model's context.
        sensitive_hints: ``{"NAME": "Shipping address > City"}``, a short description of each secret. When given, the
            model is not shown the list of secrets. It is told that saved details exist and may ask for one with the
            ``find_saved_detail`` tool, which returns only the matching placeholders. Without it, every secret name is
            listed in the task.
        sensitive_sites: ``{"NAME": "shop.example"}``, the site a secret belongs to. It is typed only on that site
            or its subdomains; anywhere else the agent is told no and nothing is typed. ``find_saved_detail`` offers
            only the secrets for the current page's site, plus those with no site. A secret not listed here can be
            typed anywhere, as before.
        secrets_on_task_sites_only: a secret with no entry in ``sensitive_sites`` is typed only on a site the task
            names, or on a site of an ``AllowedDomains`` guardrail. Off by default here; the command line and the MCP
            server turn it on. ``sensitive_sites={"NAME": "*"}`` lets one secret be typed anywhere.
        review_payload: stop and review the exact request before each model call. ``"always"``: every call stops.
            ``"when_flagged"`` (or ``True``): only when something looks personal (emails, phones, SSNs, cards,
            passport numbers, your ``sensitive`` values, and names too if Presidio is installed). Off by default. See :mod:`selfbrowse.review`.
        on_review: ``callable(PayloadReview) -> "send" | "redact" | "stop"`` that decides. Default: ask in the
            terminal (and stop when there is no terminal). ``True`` also means send; ``False`` or anything else stops.
        restore_answer: put the real values back into the final answer you get (default True; the model
            never sees them, and the recorded steps stay masked). Pass False if you forward the answer to
            another model or a log.
        save_flow: write the whole run as a *flow* when it succeeds, so it can be replayed with no model
            (``selfbrowse flow run NAME``). A bare name like ``kayak-fares`` goes to ``<home>/flows/``; a path
            (anything with a folder or ``.json``) is used as given. Typed values become parameters; secrets stay as names.
        allow_local: let the agent open addresses on this computer or a private network. Off by default, except for
            hosts named in the task, listed in ``AllowedDomains``, or already open in the browser you pass in.
            See :class:`selfbrowse.guardrails.PublicOnly`.
        home: data folder (default ``~/.selfbrowse``, or ``$SELFBROWSE_HOME``).
        on_step: callback receiving each :class:`selfbrowse.Step`.
    """

    def __init__(
        self,
        task: str,
        *,
        llm: "str | LLM" = "anthropic:claude-haiku-4-5",
        browser: Any = None,
        max_steps: int = 100,
        learn: bool = True,
        save_flow: "str | Path | None" = None,
        vision: bool = False,
        screenshots: "str | Path | None" = None,
        page_text: int = 0,
        max_output_tokens: int = 2048,
        files: "list[str | Path] | None" = None,
        sensitive: dict[str, str] | None = None,
        sensitive_hints: dict[str, str] | None = None,
        sensitive_sites: dict[str, str] | None = None,
        secrets_on_task_sites_only: bool = False,
        review_payload: "str | bool | None" = None,
        on_review: "Callable[[Any], Any] | None" = None,
        restore_answer: bool = True,
        handoff: "str | bool | Handler" = "auto",
        max_handoffs: int = 3,
        guardrails: "list[Guardrail] | None" = None,
        safe_urls: bool = True,
        allow_local: bool = False,
        trace: "bool | str | Path | Tracer" = False,
        show_prompts: bool = False,
        trace_content: bool = True,
        redact_trace: "Callable[[str], str] | None" = None,
        on_llm_request: "Callable[..., None] | None" = None,
        otel: "str | None" = None,
        otel_content: bool = False,
        home: str | Path | None = None,
        on_step: Callable[[Step], None] | None = None,
    ) -> None:
        import os

        self.task = task
        self._raw_llm = make_llm(llm)
        self.llm = self._raw_llm
        self._own_browser = browser is None
        self.browser = browser
        self.max_steps = max_steps
        self.vision = vision
        self._shots_root = Path(screenshots).expanduser() if screenshots else None
        self.screenshots_dir: Path | None = None
        self.page_text = max(0, int(page_text))
        self.max_output_tokens = max(256, int(max_output_tokens))
        self.files = [Path(f).expanduser().resolve() for f in (files or [])]
        for f in self.files:
            if not f.is_file():
                raise ValueError(f"files: {f} is not a file")
        self._drag_offered = False
        self.sensitive = dict(sensitive or {})
        if review_payload is True:
            review_payload = "when_flagged"
        if review_payload and review_payload not in ("always", "when_flagged"):
            raise ValueError('review_payload must be "always", "when_flagged", True or off')
        self._review_mode = review_payload or None
        self._on_review = on_review
        self.hints = {k: str(v)[:120] for k, v in (sensitive_hints or {}).items() if k in self.sensitive}
        self.sites = {k: site for k, v in (sensitive_sites or {}).items() if k in self.sensitive and (site := normalize_site(v))}
        self._named_sites = sites_in_text(task) if secrets_on_task_sites_only else None
        self.restore_answer = restore_answer
        self.on_step = on_step
        self._notes_shown = False
        self._step_usage = Usage()
        home_dir = Path(home or os.environ.get(f"{_about.ENV_PREFIX}HOME") or Path.home() / _about.HOME_DIRNAME).expanduser()
        self.knowledge = SiteKnowledge(home_dir / "sites") if learn else None
        self._save_flow = resolve_flow_path(save_flow, home_dir) if save_flow else None
        self._flow: FlowRecorder | None = None
        self.flow: dict[str, Any] | None = None            # the flow recorded by the last run, if save_flow was set
        self.flow_path: Path | None = None
        self._handoff_opt = handoff
        self.max_handoffs = max_handoffs
        self._handler: Handler | None = None
        self._handoffs = 0
        self._stop: str | None = None
        self.tools = build_tools(vision=vision, files=bool(self.files), drag=True, saved=bool(self.hints))
        user_guards = list(guardrails or [])
        if safe_urls and not any(isinstance(g, SafeUrls) for g in user_guards):
            user_guards.insert(0, SafeUrls())
        self._public_only: PublicOnly | None = None
        if not allow_local and not any(isinstance(g, PublicOnly) for g in user_guards):
            listed = [d for g in user_guards if isinstance(g, AllowedDomains) for d in g.domains]
            self._public_only = PublicOnly([*hosts_in_text(task), *listed])
            user_guards.append(self._public_only)         # last: the person's own rules answer first
        self.guards = Guards(user_guards)
        self._trace_opt, self._show_prompts = trace, show_prompts
        self._trace_content, self._redact_trace = trace_content, redact_trace
        self._on_llm_request = on_llm_request
        self._otel, self._otel_content = otel, otel_content
        self._traces_dir = home_dir / "traces"
        self.tracer: Tracer | None = None

    # ── public ─────────────────────────────────────────────────────────────────
    def run(self) -> RunResult:
        if self.browser is None:
            from selfbrowse.browser import Browser
            self.browser = Browser()
        for g in self.guards.items:                       # e.g. Presidio: fail now, not mid-run
            getattr(g, "check_ready", lambda: None)()
        self.browser.start()
        if self._public_only is not None:                 # a page the person already put the browser on is fine
            self._public_only.permit(hostname(getattr(self.browser, "url", "") or ""))
        self._guard_navigation()
        self._handler = self._resolve_handler()
        self.tools = build_tools(vision=self.vision, human=self._handler is not None, files=bool(self.files), drag=True, saved=bool(self.hints))
        self._system_text = SYSTEM + date_note() + (HUMAN_RULE if self._handler else "")
        self._handoffs, self._stop = 0, None
        if hasattr(self.browser, "on_dialog"):
            self.browser.on_dialog = self._dialog_veto
        self._setup_trace()
        self._start_screenshots()
        self._trace("run_start", task=self.task, model=getattr(self._raw_llm, "model", "?"),
                    headed=not getattr(self.browser, "headless", True), handoff=self._handler is not None,
                    guardrails=[g.name for g in self.guards.items])
        result: RunResult | None = None
        try:
            result = self._loop()
            return result
        except BaseException as exc:
            self._trace("run_end", success=False, error=f"{type(exc).__name__}: {exc}"[:300])
            raise
        finally:
            if result is not None:
                u = result.usage
                self._trace("run_end", success=result.success, steps=result.steps, error=result.error,
                            tokens_total=u.total_input + u.output_tokens, calls=u.calls)
            self._write_gallery(result)
            if self.tracer:
                self.tracer.close()
            if self._own_browser:
                self.browser.close()

    @property
    def trace_path(self) -> Path | None:
        """Where this run's trace was written (after ``run()``), if tracing to a file."""
        return self.tracer.path if self.tracer else None

    def _setup_trace(self) -> None:
        self._setup_tracing_llm()
        if self._review_mode:                              # the gate sits last, so it sees exactly what would be sent
            from selfbrowse.review import ReviewLLM
            self.llm = ReviewLLM(self.llm, mode=self._review_mode, on_review=self._on_review, secrets=self.sensitive,
                                 trace=self._trace)

    def _setup_tracing_llm(self) -> None:
        opt = self._trace_opt
        want = bool(opt) or self._show_prompts or self._otel or self._on_llm_request
        self.llm, self.tracer = self._raw_llm, None
        if not want:
            return
        if isinstance(opt, Tracer):
            self.tracer = opt
        else:
            directory = None
            if opt:
                directory = self._traces_dir if opt is True else Path(opt)
            sinks = []
            if self._otel:
                from selfbrowse.otel import OtelSink
                sinks.append(OtelSink(self._otel, content=self._otel_content))
            self.tracer = Tracer(directory, content=self._trace_content, redact=self._redact_trace,
                                 show_prompts=self._show_prompts, sinks=sinks)
        self.llm = TracingLLM(self._raw_llm, self.tracer, self._on_llm_request)

    def _trace(self, type: str, **data: Any) -> None:
        if self.tracer:
            self.tracer.event(type, **data)

    # ── internals ──────────────────────────────────────────────────────────────
    def _loop(self) -> RunResult:
        usage = Usage()
        history: list[Step] = []
        task_msg = f"Task: {self.task}" + self._secrets_note() + self._files_note() + (f"\n{self.guards.note()}" if self.guards.note() else "")
        messages: list[dict[str, Any]] = [{"role": "user", "content": task_msg}]
        system = [{"text": self._system_text, "cache": True}]
        recent: list[tuple[str, str, str]] = []
        replayed: set[str] = set()
        success, output, error = False, "", None
        first = True
        t0 = time.monotonic()
        nudges = 0
        err_streak = 0
        scroll_log: list[str] = []                           # scroll directions since the last non-scroll action
        click_log: list[tuple[str, str, str]] = []           # (url, role, label) of recent clicks
        type_log: list[tuple[str, str]] = []                 # (url, text) of recent type actions
        self._flow = FlowRecorder(self.task, self.browser.url) if self._save_flow else None
        self.flow = self.flow_path = None

        if (hit := self.guards.url(self.browser.url)) and self.browser.url not in ("about:blank", ""):
            self._trace("guardrail", guardrail=hit[0].name, decision="block", reason=hit[1].reason)
            return RunResult(False, "", 0, usage, history, f"guardrail {hit[0].name}: {hit[1].reason} (start page {self.browser.url})")

        for _ in range(self.max_steps):
            # Known flow for this page? Run it without asking the model.
            self._maybe_replay(history, replayed)

            if first:
                state = self._state()
                messages[0]["content"] = f"{task_msg}{PAGE_SEP}{state}"
                first = False
                if self._stop:
                    error = self._stop
                    break

            self._trim_old_pages(messages)
            self._trim_old_reads(messages)
            try:
                resp = self.llm.complete(system=system, messages=messages, tools=self._tools_now(), max_tokens=self.max_output_tokens)
            except LLMError as exc:
                error = str(exc)
                break
            except Exception as exc:                       # network, rate limit, bad key...
                error = f"model call failed: {exc}"
                break
            usage.add(resp.usage)
            self._step_usage.add(resp.usage)
            if (hit := self.guards.step(RunState(len(history), usage, time.monotonic() - t0))):
                self._trace("guardrail", guardrail=hit[0].name, decision="stop", reason=hit[1].reason)
                error = f"guardrail {hit[0].name}: {hit[1].reason}"
                break
            content = self._repair(resp.content, len(history))
            messages.append({"role": "assistant", "content": content or [{"type": "text", "text": "(no output)"}]})

            calls = [b for b in content if b["type"] == "tool_use"]
            if not calls:
                text = " ".join(b.get("text", "") for b in content if b["type"] == "text").strip()
                # A plain-text reply is only a real answer if the model has acted and is not imitating the transcript.
                if history and text and resp.stop_reason == "end_turn" and not looks_like_junk(text):
                    success, output = True, text
                    break
                nudges += 1
                if nudges > MAX_NUDGES:
                    error = ("the model's replies kept running past the output limit (raise --max-output-tokens or use a model "
                             "that does not think at length)" if resp.stop_reason == "max_tokens"
                             else "the model never produced a valid action")
                    break
                cut = resp.stop_reason == "max_tokens"
                self._trace("nudge", text=text[:200], cut_off=cut)
                messages.append({"role": "user", "content": (_CUT_OFF if cut else _NUDGE).format(tools=", ".join(t["name"] for t in self._tools_now()))})
                continue
            nudges = 0                                       # the limit is for consecutive misses

            results: list[dict[str, Any]] = []
            finished = False
            acted = False
            for call in calls:
                name, args = call["name"], call.get("input") or {}
                args, bad = self._validate(name, args)
                if name == "done" and not bad:
                    success, output = bool(args.get("success")), str(args.get("answer", ""))
                    history.append(self._step(history, name, args, output))
                    finished = True
                    break
                if acted:                                  # one page-changing action per turn
                    results.append(self._result(call["id"], "Skipped: one action per turn. Page unchanged; decide again."))
                    continue
                url_before = self.browser.url
                clicked = self._click_key(url_before, args) if name == "click" and not bad else None
                blocked = bad if bad is not None else self._pre_action(name, args)
                if blocked is not None:
                    text, changed = blocked, False
                    self._trace("tool_call", tool=name, args=args, blocked=True)
                    self._trace("tool_result", result=text, seconds=0)
                else:
                    self._trace("tool_call", tool=name, args=args)
                    started = time.perf_counter()
                    flow_target = self._flow_target(name, args)
                    text, changed = self._execute(name, args)
                    if refused := getattr(self.browser, "take_refused", lambda: [])():
                        text, changed = self._refused_note(refused), False
                    if dialogs := getattr(self.browser, "pop_dialogs", lambda: [])():
                        text += dialog_note(dialogs)
                        self._trace("dialog", dialogs=dialogs)
                    if changed and name != "ask_human":
                        text = self._post_url_check(text)
                    self._trace("tool_result", result=text.split(PAGE_SEP)[0][:500], seconds=round(time.perf_counter() - started, 3))
                acted = acted or changed
                step = self._step(history, name, args, text, url_before)
                history.append(step)
                if not text.startswith(_NOT_LEARNED):      # failed or blocked actions teach nothing
                    self._learn(url_before, name, args)
                    if self._flow is not None and blocked is None:
                        self._flow.add(name, args, url_before=url_before, url_after=self.browser.url, target=flow_target)
                suffix = ""
                if name == "scroll":
                    scroll_log.append(str(args.get("direction", "down")))
                else:
                    scroll_log.clear()                           # reading or acting ends the circle
                if clicked and not text.startswith(_NOT_LEARNED):
                    if clicked in click_log[-6:]:
                        suffix = (f'\n[You already clicked "{clicked[2][:40]}" on this page a moment ago. If that did not '
                                  "do what you expected, call read or try a different control.]")
                    click_log.append(clicked)
                if name == "type" and not text.startswith(_NOT_LEARNED) and not text.startswith("Error:"):
                    typed = (url_before, str(args.get("text", "")).strip().lower())
                    if typed[1] and typed in type_log[-8:]:
                        suffix = (f'\n[You already typed "{typed[1][:40]}" on this page a moment ago. Do not type it again: read the '
                                  "page list for the value or a suggestion to pick (click it, or press Enter), or try another control.]")
                    type_log.append(typed)
                if changed or name in ("wait", "scroll", "back"):
                    sig = (name, repr(sorted(args.items())), self.browser.url)
                    recent.append(sig)
                    if name == "scroll" and len(scroll_log) >= 4 and all(a != b for a, b in zip(scroll_log[-4:], scroll_log[-3:])):
                        suffix = ("\n[You are scrolling up and down in circles. Call read to see the text here, or find to jump "
                                  "to a word, then act.]")
                    elif name == "scroll" and sum(1 for r in recent[-4:] if r[0] == "scroll") >= 3:
                        suffix = "\n[You have scrolled several times without reading. Call read.]"
                    elif len(recent) >= 3 and len(set(recent[-3:])) == 1:
                        suffix = "\n[You repeated this action 3 times with no progress. Try something different.]"
                    text = f"{text}{suffix}{PAGE_SEP}{self._state()}"
                if text.startswith("Error:"):
                    err_streak += 1
                    if err_streak == 3:
                        text += "\n[3 failed actions in a row. Use only refs from the latest page list and the exact argument names.]"
                    if err_streak >= MAX_ERROR_STREAK:
                        self._stop = "the model keeps producing invalid or failing actions"
                else:
                    err_streak = 0
                results.append(self._result(call["id"], text))
            if finished:
                break
            messages.append({"role": "user", "content": results})
            if self._stop:
                error = self._stop
                break
        else:
            error = f"stopped after {self.max_steps} steps without finishing"

        if self.knowledge:
            self.knowledge.commit(success, self.task)
        if success and self._flow is not None and self._save_flow and self._flow.unsupported:
            self._trace("flow_not_saved", reason=f"the run used {', '.join(sorted(self._flow.unsupported))}, which a flow cannot replay yet")
        elif success and self._flow is not None and self._save_flow:
            try:
                self.flow = self._flow.build()
                self.flow_path = save_flow(self.flow, self._save_flow)
                self._trace("flow_saved", path=str(self.flow_path), steps=len(self.flow["steps"]))
            except FlowError as exc:                         # e.g. the run did nothing worth replaying
                self._trace("flow_not_saved", reason=str(exc))
        if self.restore_answer and output:
            output = self.guards.restore(output)[0]
        return RunResult(success=success, output=output, steps=len(history), usage=usage, history=history, error=error)

    def _flow_target(self, name: str, args: dict[str, Any]) -> dict[str, Any] | None:
        """How to find the element an action is about again (only while a flow is being recorded)."""
        if self._flow is None or name not in ("click", "type", "select"):
            return None
        try:
            return self.browser.locate_ref(int(args.get("ref", 0)))
        except (TypeError, ValueError):
            return None

    def _click_key(self, url: str, args: dict[str, Any]) -> tuple[str, str, str] | None:
        try:
            d = self.browser.describe_ref(int(args.get("ref", 0)))
        except (TypeError, ValueError):
            return None
        return (url, d["role"], d["text"]) if d and d["text"] else None

    def _state(self) -> str:
        prefix = ""
        snap = self.browser.snapshot()
        reason = self._detect_block(snap)
        while reason and not self._stop:                  # re-check: the person may not have got past it
            prefix = self._hand_off("challenge", reason) + "\n"
            snap = self.browser.snapshot()
            reason = self._detect_block(snap)
        text = snap.text
        if self.page_text:                                 # optional: facts on screen without a separate read call
            on_screen = self.browser.visible_text(self.page_text)
            if on_screen:
                text += "\n[text on screen]\n" + on_screen
        text = self.guards.page(text, self.browser.url)
        if self.knowledge:
            memo = self.knowledge.get_memo(self.browser.url)
            if memo:
                text += "\n[Notes for this site: " + "; ".join(memo) + "]"
                self._notes_shown = True
        return prefix + text

    def _detect_block(self, snap: Any) -> str | None:
        if self._stop:
            return None
        try:
            page_text = self.browser.visible_text(1500)
        except Exception:
            page_text = ""
        return detect_block(snap.title, page_text, len(snap.elements))

    def _resolve_handler(self) -> Handler | None:
        opt = self._handoff_opt
        if callable(opt):
            return opt
        if opt is False:
            return None
        return terminal_handler if not getattr(self.browser, "headless", True) else None

    def _hand_off(self, kind: str, reason: str) -> str:
        """Pause for a person. Returns a note for the model; sets self._stop if the run cannot go on."""
        url = self.browser.url
        self._trace("handoff", kind=kind, reason=reason, url=url, resumed=None)
        if self._handler is None:
            if kind == "challenge":
                self._stop = f"blocked: {reason} at {url}. Re-run with --headed so you can complete it yourself."
            else:
                self._stop = f"needs a person ({reason}) at {url}, but hand-off is unavailable. Re-run with --headed."
            return "[blocked: a person is needed but hand-off is unavailable]"
        if self._handoffs >= self.max_handoffs:
            self._stop = f"stopped after {self.max_handoffs} hand-offs without getting past: {reason}"
            return "[too many hand-offs]"
        self._handoffs += 1
        self.browser.bring_to_front()
        try:
            resumed = bool(self._handler(HandoffRequest(kind, reason, url)))
        except Exception as exc:
            resumed = False
            reason = f"{reason} (hand-off failed: {exc})"
        self._trace("handoff", kind=kind, reason=reason, url=url, resumed=resumed)
        if not resumed:
            self._stop = f"stopped: the person did not continue after: {reason}"
            return "[the person did not continue]"
        return "[The person handled it. Continue from the page below.]"

    def _step(self, history: list[Step], tool: str, args: dict, result: str, url: str = "", cached: bool = False) -> Step:
        shown = {k: ("<hidden>" if k == "text" and _SECRET_RE.search(str(v)) else v) for k, v in args.items()}
        step = Step(len(history) + 1, tool, shown, result.split(PAGE_SEP)[0][:300], url or self.browser.url, cached,
                    used_notes=self._notes_shown and not cached)
        if not cached:                                     # the model call(s) since the last step are this step's cost
            step.input_tokens, step.output_tokens = self._step_usage.total_input, self._step_usage.output_tokens
            self._step_usage = Usage()
            self._notes_shown = False
        step.screenshot = self._shoot(step.number)
        if self.on_step:
            self.on_step(step)
        return step

    def _start_screenshots(self) -> None:
        self.screenshots_dir = None
        if self._shots_root:
            stamp = time.strftime("run-%Y%m%d-%H%M%S")
            d, n = self._shots_root / stamp, 1
            while d.exists():
                n += 1
                d = self._shots_root / f"{stamp}-{n}"
            d.mkdir(parents=True, mode=0o700)
            self.screenshots_dir = d

    def _shoot(self, number: int) -> str:
        if not self.screenshots_dir or not hasattr(self.browser, "save_screenshot"):
            return ""
        path = self.screenshots_dir / f"step-{number:02d}.jpg"
        ok = self.browser.save_screenshot(path)
        if ok:
            self._trace("screenshot", step=number, path=str(path))
        return path.name if ok else ""

    def _write_gallery(self, result: "RunResult | None") -> None:
        """index.html next to the images: one row per step, so the folder reads as evidence."""
        if not self.screenshots_dir:
            return
        import html
        steps = result.history if result else []
        rows = "".join(
            f"<section><h2>{s.number}. {html.escape(s.tool)} <small>{html.escape(json.dumps(s.input, ensure_ascii=False))}</small></h2>"
            f"<p>{html.escape(s.url)}</p><p>{html.escape(s.result)}</p>"
            + (f'<img src="{html.escape(s.screenshot)}" alt="page after step {s.number}">' if s.screenshot else "<p><i>no screenshot</i></p>")
            + "</section>" for s in steps)
        outcome = "no result" if result is None else ("succeeded" if result.success else "failed")
        page = (f'<!doctype html><meta charset="utf-8"><title>Selfbrowse run</title>'
                '<style>body{font:15px system-ui;max-width:960px;margin:2rem auto;padding:0 1rem}'
                'img{max-width:100%;border:1px solid #888}small{font-weight:400;color:#666}'
                'section{margin:2rem 0}</style>'
                f"<h1>{html.escape(self.task)}</h1><p>The run {outcome}. Screenshots show the page after each step, "
                f"unredacted.</p>{rows}")
        try:
            (self.screenshots_dir / "index.html").write_text(page, encoding="utf-8")
        except OSError:
            pass

    @staticmethod
    def _result(tool_use_id: str, text: str) -> dict[str, Any]:
        return {"type": "tool_result", "tool_use_id": tool_use_id, "content": [{"type": "text", "text": text}]}

    @staticmethod
    def _trim_old_pages(messages: list[dict[str, Any]]) -> None:
        """Keep only the newest page list; older ones are dead weight (refs have changed)."""
        def has_live_page(msg: dict[str, Any]) -> bool:
            if msg["role"] != "user":
                return False
            if isinstance(msg["content"], str):
                return PAGE_SEP in msg["content"] and not msg["content"].endswith(OLD_PAGE)
            return any(
                part.get("type") == "text" and PAGE_SEP in part["text"] and not part["text"].endswith(OLD_PAGE)
                for block in msg["content"] if block.get("type") == "tool_result" for part in block["content"]
            )

        live = [i for i, m in enumerate(messages) if has_live_page(m)]
        keep = live[-1] if live else len(messages)
        for msg in messages[:keep]:
            if msg["role"] != "user":
                continue
            if isinstance(msg["content"], str):
                if PAGE_SEP in msg["content"]:
                    msg["content"] = msg["content"].split(PAGE_SEP)[0] + PAGE_SEP + OLD_PAGE
                continue
            for block in msg["content"]:
                if block.get("type") == "tool_result":
                    for part in block["content"]:
                        if part.get("type") == "text" and PAGE_SEP in part["text"]:
                            part["text"] = part["text"].split(PAGE_SEP)[0] + PAGE_SEP + OLD_PAGE
                        elif part.get("type") == "image":
                            part["type"], part["text"] = "text", "[older screenshot omitted]"
                            part.pop("source", None)

    @staticmethod
    def _trim_old_reads(messages: list[dict[str, Any]], keep: int = KEEP_READS) -> None:
        """Page text from `read` is large and is sent again with every later call, so only the newest few stay."""
        reads = [part for m in messages if m["role"] == "user" and not isinstance(m["content"], str)
                 for block in m["content"] if block.get("type") == "tool_result"
                 for part in block["content"] if part.get("type") == "text" and part["text"].startswith(READ_PREFIX)
                 and part["text"] != OLD_READ]
        for part in reads[:-keep] if keep else reads:
            part["text"] = OLD_READ

    # ── guardrails ─────────────────────────────────────────────────────────────
    def _validate(self, name: str, args: dict[str, Any]) -> tuple[dict[str, Any], str | None]:
        spec = next((t for t in self.tools if t["name"] == name), None)
        if spec is None:
            return args, f"Error: unknown tool {name!r}. Tools: {', '.join(t['name'] for t in self.tools)}."
        out, error = normalize_args(spec, args)
        if error is None and name == "type" and self.sensitive:
            out["text"] = self._as_secret_ref(str(out.get("text", "")))
        return out, error

    def _as_secret_ref(self, text: str) -> str:
        """A model that has been told a secret's name sometimes types the name itself (``WEBSITE_LOGIN_PASSWORD``,
        ``secret:WEBSITE_LOGIN_PASSWORD``) instead of the ``<secret:NAME>`` placeholder, which would put the name in
        the field. When the whole text is exactly one known name, treat it as that placeholder."""
        t = text.strip()
        m = re.fullmatch(r"[<{\[]*\s*(?:secret\s*:\s*)?([A-Za-z0-9_\-]+)\s*[>}\]]*", t)
        if m and m.group(1) in self.sensitive and (m.group(1) == t or t.lower().startswith(("<secret", "{secret", "secret", "[secret"))):
            return f"<secret:{m.group(1)}>"
        return text

    def _repair(self, content: list[dict[str, Any]], n: int) -> list[dict[str, Any]]:
        """If the model wrote a tool call as text, turn it into a real one."""
        if any(b["type"] == "tool_use" for b in content):
            return content
        text = " ".join(b.get("text", "") for b in content if b["type"] == "text")
        found = extract_text_tool_call(text, self.tools)
        if not found:
            return content
        name, args = found
        self._trace("repair", tool=name, args=args)
        return [{"type": "tool_use", "id": f"repaired-{n}", "name": name, "input": args}]

    def _make_action(self, name: str, a: dict[str, Any]) -> Action:
        act = Action(name, dict(a), self.browser.url)
        if name == "goto":
            raw = str(a.get("url", ""))
            act.target_url = raw if "://" in raw or raw.startswith(("about:", "data:", "javascript:")) else "https://" + raw
        elif name in ("click", "type", "hover", "select", "upload", "drag"):
            try:
                d = self.browser.describe_ref(int(a.get("ref", 0)))
            except (TypeError, ValueError):
                d = None
            if d:
                act.role, act.text = d["role"], d["text"]
        return act

    def _pre_action(self, name: str, a: dict[str, Any]) -> str | None:
        """Run guardrails before an action. Returns a message for the model if it must not run."""
        if not self.guards.items:
            return None
        act = self._make_action(name, a)
        if name == "goto" and (hit := self.guards.url(act.target_url)):
            g, d = hit
            self._trace("guardrail", guardrail=g.name, decision="block", reason=d.reason)
            return f"Blocked by guardrail {g.name}: {d.reason}. Choose another approach."
        hit = self.guards.action(act)
        if not hit:
            return None
        g, d = hit
        if isinstance(d, Block):
            self._trace("guardrail", guardrail=g.name, decision="block", reason=d.reason)
            return f"Blocked by guardrail {g.name}: {d.reason}. Choose another approach."
        # Confirm: ask a person
        self._trace("guardrail", guardrail=g.name, decision="confirm", reason=d.reason)
        if self._handler is None:
            return f"Blocked by guardrail {g.name}: {d.reason}, and no person is available to approve it. Choose another approach."
        self.browser.bring_to_front()
        try:
            ok = bool(self._handler(HandoffRequest("confirm", d.reason, act.url)))
        except Exception:
            ok = False
        self._trace("handoff", kind="confirm", reason=d.reason, url=act.url, resumed=ok)
        return None if ok else "The person declined this action. Choose another approach."

    def _dialog_veto(self, info: dict[str, Any]) -> bool | None:
        """Called only when a JavaScript dialog is about to be accepted. Returns False to dismiss instead."""
        act = Action("dialog", dict(info), self.browser.url, text=info.get("message", ""))
        hit = self.guards.action(act)
        if not hit:
            return None
        g, d = hit
        if isinstance(d, Block):
            self._trace("guardrail", guardrail=g.name, decision="block", reason=d.reason)
            return False
        self._trace("guardrail", guardrail=g.name, decision="confirm", reason=d.reason)
        if self._handler is None:
            return False
        try:
            ok = bool(self._handler(HandoffRequest("confirm", d.reason, act.url)))
        except Exception:
            ok = False
        return None if ok else False

    def _guard_navigation(self) -> None:
        """If a guardrail limits where the agent may go, have the browser refuse a forbidden navigation before it is requested."""
        if not hasattr(self.browser, "refuse_navigations"):
            return
        if not any(type(g).check_url is not Guardrail.check_url and not isinstance(g, SafeUrls) for g in self.guards.items):
            return                                        # nothing restricts sites: leave the browser's cache and speed alone
        def check(url: str) -> "tuple[str, str] | None":
            hit = self.guards.url(url)
            return (hit[0].name, hit[1].reason) if hit else None
        self.browser.refuse_navigations(check)

    def _refused_note(self, refused: "list[tuple[str, str, str]]") -> str:
        who, reason, url = refused[0]
        self._trace("guardrail", guardrail=who, decision="block", reason=f"{reason} (navigation to {url} refused)")
        if self.browser.url.startswith("chrome-error:"):  # a refused page load leaves the browser's error page behind
            try:
                self.browser.back()
                if self.browser.url.startswith("chrome-error:"):
                    self.browser.page.goto("about:blank")
            except Exception:
                pass
        return f"Blocked by guardrail {who}: {reason}. The page was not opened, and you are still on {self.browser.url}. Choose another approach."

    def _post_url_check(self, text: str) -> str:
        """After an action, make sure the browser did not land somewhere the guardrails forbid."""
        hit = self.guards.url(self.browser.url)
        if not hit or self.browser.url in ("about:blank", ""):
            return text
        g, d = hit
        self._trace("guardrail", guardrail=g.name, decision="block", reason=f"{d.reason} (landed on {self.browser.url})")
        try:
            self.browser.back()
            if self.guards.url(self.browser.url):
                self.browser.page.goto("about:blank")
        except Exception:
            try:
                self.browser.page.goto("about:blank")
            except Exception:
                pass
        return f"Blocked by guardrail {g.name}: {d.reason}. Went back to the previous page."

    def _tools_now(self) -> list[dict[str, Any]]:
        """The tools to show the model now. ``drag`` is only worth its tokens on a page that has something to drag;
        once it has been offered it stays, so earlier drag calls in the conversation still make sense."""
        if not self._drag_offered and getattr(self.browser, "has_drag_targets", lambda: False)():
            self._drag_offered = True
        return [x for x in self.tools if x["name"] != "drag" or self._drag_offered]

    def _files_note(self) -> str:
        if not self.files:
            return ""
        return "\nFiles you may upload (use the name exactly): " + ", ".join(f.name for f in self.files)

    def _resolve_file(self, wanted: str) -> Path | None:
        """Only a file the person allowed, found by its name or its full path. None if it is not one of them."""
        wanted = wanted.strip()
        exact = [f for f in self.files if wanted in (f.name, str(f))]
        if len(exact) == 1:
            return exact[0]
        part = [f for f in self.files if wanted and wanted.lower() in f.name.lower()]
        return part[0] if len(part) == 1 else None

    def _secrets_note(self) -> str:
        """Tell the model which secret names exist (never the values)."""
        if not self.sensitive:
            return ""
        if getattr(self, "hints", None):                  # on demand: say that they exist, not what they are
            return ("\nThe person has saved details (such as name, contact, address or logins). When a field needs one, call "
                    "find_saved_detail and type the placeholder it returns. Never guess a placeholder.")
        names = ", ".join(f"<secret:{n}>" for n in self.sensitive)
        return f"\nStored secrets you can type (use the placeholder exactly; you never see the value): {names}"

    _STOP = {"the", "my", "your", "of", "and", "for", "number", "field", "please", "need", "needs"}

    def _find_saved(self, what: str) -> str:
        """The placeholders that match what the model asked for. Only these descriptions reach the model.
        A detail saved for another site is not offered; one saved for this page's site ranks first."""
        words = [w for w in re.findall(r"[a-z0-9]+", what.lower()) if len(w) >= 3 and w not in self._STOP]
        url = getattr(getattr(self, "browser", None), "url", "") or ""
        sites = getattr(self, "sites", {})
        scored, elsewhere = [], False
        for name, desc in self.hints.items():
            site = sites.get(name)
            here = bool(site) and site_allows(site, url)
            hay = re.sub(r"[^a-z0-9]", "", f"{desc} {name}".lower())
            score = sum(1 for w in words if w in hay)
            if site and not here:
                elsewhere = elsewhere or score > 0
                continue
            score += 1 if here else 0
            if score:
                scored.append((-score, name, desc))
        if not scored:
            if elsewhere:
                return (f'The detail that matches "{what[:60]}" is saved for a different site, so it is not offered on this page. '
                        "If you need it, use ask_human.")
            return f'No saved detail matches "{what[:60]}". If you need it, use ask_human.'
        best = min(sc for sc, _, _ in scored)                # the closest matches only: "first name" is not "last name"
        return "\n".join(f"<secret:{n}> is {d}" for sc, n, d in sorted(scored)[:6] if sc == best)

    def _wrong_site(self, text: str, url: str) -> "list[tuple[str, str]]":
        """Secrets in ``text`` that must not be typed on the page at ``url``, as ``(name, why)``."""
        return secrets_refused(text, url, self.sites, self.sensitive, self._named_sites, self.guards)

    def _substitute_secrets(self, text: str) -> str:
        def sub(m: re.Match) -> str:
            if m.group(1) not in self.sensitive:
                raise KeyError(m.group(1))
            return self.sensitive[m.group(1)]
        return _SECRET_RE.sub(sub, text)

    def _execute(self, name: str, a: dict[str, Any]) -> tuple[str, bool]:
        """Run one tool. Returns (message for the model, whether the page may have changed)."""
        b = self.browser
        try:
            if name == "goto":
                return f"opened {b.goto(str(a['url']))}", True
            if name == "click":
                return b.click_ref(int(a["ref"])), True
            if name == "type":
                if wrong := self._wrong_site(str(a["text"]), b.url):
                    names = ", ".join(f"<secret:{n}>" for n, _ in wrong)
                    self._trace("guardrail", guardrail="SecretSite", decision="block",
                                reason=f"{', '.join(n for n, _ in wrong)} {wrong[0][1]}, page is on {_host(b.url) or b.url}")
                    return (f"Blocked: {names} {wrong[0][1]}, and this page is on {_host(b.url) or 'another site'}, so it is "
                            "not typed here. Do not look for another way to type it. If the person should decide, use ask_human."), False
                try:
                    text = self._substitute_secrets(str(a["text"]))
                except KeyError as exc:
                    return f"Unknown secret {exc}. Available: {', '.join(self.sensitive) or 'none'}.", False
                text, refused = self.guards.restore(text, b.url)
                if refused:
                    return (f"Blocked: {', '.join(refused)} came from a different site than this page, so it is not "
                            "filled in here. Type a value you were given, or ask the person."), False
                b.click_ref(int(a["ref"]))
                b.type_text(text, clear=True)
                if a.get("submit"):
                    b.press("Enter")
                shown = _SECRET_RE.sub(lambda m: m.group(0), str(a["text"]))
                return f'typed "{shown[:60]}"' + (" and pressed Enter" if a.get("submit") else ""), True
            if name == "select":
                return b.select_ref(int(a["ref"]), str(a["option"])), True
            if name == "upload":
                path = self._resolve_file(str(a["file"]))
                if path is None:
                    names = ", ".join(f.name for f in self.files) or "none"
                    return f'Error: "{a["file"]}" is not a file you may upload. Allowed: {names}.', False
                return b.upload_ref(int(a["ref"]), str(path)), True
            if name == "drag":
                return b.drag_ref(int(a["ref"]), int(a["to"])), True
            if name == "find":
                wanted, _ = self.guards.restore(str(a["text"]), b.url)
                return self.guards.page(b.find_text(wanted, int(a.get("nth", 1))), b.url), True
            if name == "switch_tab":
                return b.switch_tab(int(a["index"])), True
            if name == "close_tab":
                return b.close_tab(int(a["index"]) if a.get("index") is not None else None), True
            if name == "press":
                return b.press(str(a["key"])), True
            if name == "scroll":
                return b.scroll(str(a.get("direction", "down"))) + " (call read to see the text now on screen)", True
            if name == "back":
                return b.back(), True
            if name == "wait":
                return b.wait(float(a.get("seconds", 2))), True
            if name == "read":
                return "Visible text:\n" + self.guards.page(
                    b.visible_text(FULL_READ_CHARS, whole=True) if a.get("full") else b.visible_text(), b.url), False
            if name == "find_saved_detail":
                return self._find_saved(str(a.get("what", ""))), False
            if name == "ask_human":
                note = self._hand_off("model", str(a.get("reason", "the agent needs your help")))
                return note, True
            if name == "remember":
                if self.knowledge:
                    self.knowledge.remember(b.url, str(a.get("fact", "")))
                return "saved", False
            if name == "screenshot" and self.vision:
                return "(screenshot unavailable for this provider path)", False
            return f"Unknown tool {name!r}.", False
        except Exception as exc:                           # a failed action is feedback, not a crash
            msg = str(exc).splitlines()[0][:200] if str(exc) else type(exc).__name__
            return f"Error: {msg}", True

    def _learn(self, url_before: str, name: str, a: dict[str, Any]) -> None:
        if not self.knowledge:
            return
        if name == "click":
            desc = self.browser.describe_ref(int(a.get("ref", 0)))   # refs are still valid: no snapshot since the click
            if desc:
                # Only scaffolding is worth replaying: a click that moved to another page, or one that dismissed a
                # banner or dialog. A click that changed the page's state in place ("Add to cart") is the task's own
                # action; replaying it unchecked could do it twice or to the wrong item, so learning stops there.
                if self.browser.url != url_before or _DISMISS_RE.search(desc.get("text", "")):
                    self.knowledge.record(url_before, {"tool": "click", **desc})
                else:
                    self.knowledge.record(url_before, {"tool": "effect"})
        elif name == "press":
            self.knowledge.record(url_before, {"tool": "press", "key": str(a.get("key", ""))})
        elif name == "type":
            self.knowledge.record(url_before, {"tool": "type"})
        elif name == "back":
            self.knowledge.undo_last(self.browser.url)     # the click that left this page was a detour

    def _maybe_replay(self, history: list[Step], replayed: set[str]) -> None:
        """Replay a trusted learned flow for the current page, without calling the model."""
        if not self.knowledge or self.max_steps <= len(history):
            return
        url = self.browser.url
        if not url.startswith("http") or url in replayed:
            return
        steps = self.knowledge.get_steps(url, self.task)
        replayed.add(url)
        for s in steps:
            before = self.browser.url
            try:
                if s["tool"] == "click":
                    ref = self.browser.resolve_ref(s.get("role", ""), s.get("text", ""))
                    if ref is None:
                        raise LookupError("element not found")
                    act = Action("click", {"ref": ref}, before, role=s.get("role", ""), text=s.get("text", ""))
                    if self.guards.action(act):            # replay never asks anyone: leave it to the model
                        return
                    target = self._flow_target("click", {"ref": ref})
                    text = self.browser.click_ref(ref)
                    if self._flow is not None:
                        self._flow.add("click", {"ref": ref}, url_before=before, url_after=self.browser.url, target=target)
                elif s["tool"] == "press":
                    text = self.browser.press(s["key"])
                    if self._flow is not None:
                        self._flow.add("press", {"key": s["key"]}, url_before=before, url_after=self.browser.url)
                else:
                    continue
            except Exception:
                self.knowledge.record_miss(before)
                return
            history.append(self._step(history, s["tool"], {k: v for k, v in s.items() if k != "tool"}, text, before, True))
            self._trace("replay", tool=s["tool"], args={k: v for k, v in s.items() if k != "tool"}, url=before)
            if self.guards.url(self.browser.url):
                self._post_url_check("")
                return
            if domain_of(self.browser.url) != domain_of(before):
                return

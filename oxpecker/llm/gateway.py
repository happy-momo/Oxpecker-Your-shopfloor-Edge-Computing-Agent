"""LLMGateway — the Orchestration + nanobot SDK integration core.

Owns one nanobot `Nanobot` instance, routes requests between configured
providers (online strong model / offline Ollama) with automatic degradation,
injects controlled per-asset context via `add_context_provider`, and normalizes
results. Structured JSON is requested with an explicit schema instruction and
parsed defensively; we never mutate nanobot internals.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import re
import time
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Callable

from nanobot import Nanobot, RequestContext, RuntimeContextBlock
from nanobot.agent.hook import AgentHook

from ..config.model import AdviserConfig, ModelRole, ProviderSpec
from .context import ContextBuilder


class ProviderUnavailable(RuntimeError):
    """Raised when every configured provider fails (e.g. fully offline)."""


class _IterationBudgetHook(AgentHook):
    """Per-iteration watchdog: timeout_s budgets ONE agent turn, not the run.

    nanobot continues a truncated turn up to 3 iterations; thinking models
    routinely burn the first two on reasoning, so a whole-run wait_for kills
    healthy multi-turn work while a genuinely stuck turn still eats the full
    (large) ceiling before failing. This hook checks elapsed time at every
    iteration/model-request boundary and aborts a stalled turn fast; the
    outer wait_for stays as the TOTAL deadline for stalls no boundary sees
    (hung tools, silent streams). reraise=True lets the abort propagate
    through CompositeHook instead of being logged and swallowed.
    """

    def __init__(self, budget_s: float, label: str,
                 clock: Callable[[], float] = time.monotonic):
        super().__init__(reraise=True)
        self._budget = max(0.01, float(budget_s))
        self._label = label
        self._clock = clock
        self._mark = clock()

    def _check(self) -> None:
        elapsed = self._clock() - self._mark
        if elapsed > self._budget:
            raise ProviderUnavailable(
                f"provider {self._label} timed out after {elapsed:.0f}s "
                f"(single-iteration budget {self._budget:.0f}s)")

    async def before_iteration(self, context) -> None:
        self._check()
        self._mark = self._clock()

    async def before_model_request(self) -> None:
        # recovery requests inside one iteration share the same budget mark
        self._check()


# ------------------------------------------------------------------ #
# v0.8.4 governance: interactive priority lane + per-provider breaker
# ------------------------------------------------------------------ #
# Interactive (human-waiting) requests jump ahead of batch traffic inside
# the gateway's concurrency gate: QA answers a person standing at the HMI,
# learn/eval/report can wait a few seconds. Background jobs inherit "batch"
# even when spawned from an interactive request context (the scheduler
# resets the context explicitly), so a manual action cannot permanently
# starve cron work — it only wins the queue while a human is waiting.
LLM_PRIORITY: ContextVar[str] = ContextVar("LLM_PRIORITY", default="batch")

INTERACTIVE = "interactive"
BATCH = "batch"


@contextmanager
def interactive_llm_scope():
    """Mark LLM calls made inside this scope as human-interactive."""
    token = LLM_PRIORITY.set(INTERACTIVE)
    try:
        yield
    finally:
        LLM_PRIORITY.reset(token)


class _PrioritySemaphore:
    """Permit gate where interactive callers queue ahead of batch callers.

    Same-priority FIFO (arrival order); an interactive waiter is inserted
    before the first strictly lower-priority waiter. Cancellation-safe: a
    waiter granted a permit but cancelled while waking up returns it, so a
    cancelled request can never leak a permit.
    """

    def __init__(self, permits: int):
        self._free = permits
        # (priority, seq, future); seq keeps FIFO within a priority class
        self._waiters: list[tuple[int, int, asyncio.Future]] = []
        self._seq = 0

    async def acquire(self, priority: int = 0) -> None:
        if self._free > 0 and not self._waiters:
            self._free -= 1
            return
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        entry = (priority, self._seq, fut)
        self._seq += 1
        for i, (p, _s, _f) in enumerate(self._waiters):
            if p < priority:
                self._waiters.insert(i, entry)
                break
        else:
            self._waiters.append(entry)
        try:
            await fut
        except asyncio.CancelledError:
            if fut.done() and not fut.cancelled():
                # the permit was handed over right as the task got cancelled —
                # give it back or the semaphore leaks one permit per cancel
                self.release()
            elif entry in self._waiters:
                self._waiters.remove(entry)
            raise

    def release(self) -> None:
        while self._waiters:
            _prio, _seq, fut = self._waiters.pop(0)
            if not fut.cancelled() and not fut.done():
                fut.set_result(None)  # hand the permit over; waiter keeps it
                return
            # cancelled waiters clean themselves up in acquire's except arm
        self._free += 1

    def stats(self) -> dict[str, int]:
        """Queue watermark for /metrics: free permits + waiters per lane."""
        interactive = sum(1 for p, _s, _f in self._waiters if p > 0)
        batch = len(self._waiters) - interactive
        return {"free": self._free, "interactive": interactive, "batch": batch}


class _CircuitBreaker:
    """Per-provider consecutive-failure breaker with exponential cooldown.

    closed → threshold consecutive failures → open(cooldown × 2^(n-1), capped)
    open  → cooldown elapsed (checked lazily) → half-open (next request probes)
    half-open: success resets fully; one more failure re-opens (doubling).
    Rationale: without this, a dead online provider makes EVERY request pay
    the full timeout before degrading — the operator waits 30+ s per ask.
    """

    def __init__(self, threshold: int, cooldown_s: float,
                 clock: Callable[[], float] = time.monotonic,
                 max_cooldown_s: float = 900.0):
        self._threshold = max(1, threshold)
        self._cooldown_s = cooldown_s
        self._max_cooldown_s = max_cooldown_s
        self._clock = clock
        self._states: dict[str, dict[str, float]] = {}

    def _state(self, key: str) -> dict[str, float]:
        return self._states.setdefault(
            key, {"fails": 0.0, "open_until": 0.0, "opens": 0.0})

    def open(self, key: str) -> bool:
        """True while the provider's cooldown window is still active.

        Lazily transitions an expired window to half-open (returns False so
        the next request can probe the provider).
        """
        st = self._states.get(key)
        if not st or st["open_until"] <= 0:
            return False
        if self._clock() >= st["open_until"]:
            st["open_until"] = 0.0  # half-open: let the next request probe
            return False
        return True

    def success(self, key: str) -> None:
        st = self._state(key)
        st["fails"] = 0.0
        st["open_until"] = 0.0
        st["opens"] = 0.0

    def fail(self, key: str) -> None:
        st = self._state(key)
        st["fails"] += 1
        if st["fails"] >= self._threshold:
            st["opens"] += 1
            cd = self._cooldown_s * (2 ** (int(st["opens"]) - 1))
            st["open_until"] = self._clock() + min(cd, self._max_cooldown_s)

    def health(self) -> dict[str, dict[str, float]]:
        now = self._clock()
        return {
            key: {
                "consecutive_failures": st["fails"],
                "open": bool(st["open_until"] > 0 and now < st["open_until"]),
                "cooldown_s": max(0.0, st["open_until"] - now),
                "open_cycles": st["opens"],
            }
            for key, st in self._states.items()
        }


@dataclass
class LLMResult:
    content: str = ""
    used_provider: str = ""
    used_role: ModelRole | None = None
    degraded: bool = False
    error: str | None = None
    usage: dict = field(default_factory=dict)
    parsed_json: Any = None
    # provenance of the snapshot the answer was actually built from — the UI
    # trust badge must describe this, not whatever the live telemetry says at
    # render time (a fresh snapshot after the answer would rewrite history).
    # Populated by QAEngine/report paths that pass a read gate.
    snapshot_meta: dict = field(default_factory=dict)
    # v0.8.7: output budget enforcement. True when content exceeded the
    # provider spec's max_tokens budget and was hard-truncated by the gateway
    # (the nanobot SDK takes no per-call max_tokens). NOT an error — the
    # content is still usable, but downstream audit/UI must show the cut.
    truncated: bool = False
    # Optional, call-local task facts (currently learning). This is deliberately
    # not a shared "last result": concurrent runs keep their own metadata.
    result: dict[str, Any] | None = None


class LLMGateway:
    def __init__(self, config: AdviserConfig, context_builder: ContextBuilder,
                 *, clock: Callable[[], float] = time.monotonic):
        self.config = config
        self.ctx = context_builder
        self._bot: Nanobot | None = None
        self._context_unsubscribe: Any = None
        # pre-flight: does an online provider exist at all?
        self._online_spec = config.providers.get("online")
        self._offline_spec = config.providers.get("offline")
        self._routine_spec = config.providers.get("routine")
        # v0.8.4 governance: skip dead providers fast; gate all LLM calls
        # behind one priority semaphore (interactive > batch).
        self._breaker = _CircuitBreaker(
            threshold=config.provider_breaker_threshold,
            cooldown_s=config.provider_breaker_cooldown_s,
            clock=clock,
        )
        self._sema = _PrioritySemaphore(config.llm_max_concurrent)

    # ------------------------------------------------------------------ #
    # lifecycle
    # ------------------------------------------------------------------ #
    async def astart(self) -> None:
        if self._bot is not None:
            return
        self._bot = Nanobot.from_config(
            config_path=_materialize_runtime_config(self.config),
            workspace=self.config.workspace,
        )
        # register the runtime context provider once; reads RequestContext attributes
        self._context_unsubscribe = self._bot.runtime.add_context_provider(self._ctx_provider)

    async def aclose(self) -> None:
        if self._context_unsubscribe:
            self._context_unsubscribe()
            self._context_unsubscribe = None
        if self._bot is not None:
            await self._bot.aclose()
            self._bot = None

    async def __aenter__(self) -> LLMGateway:
        await self.astart()
        return self

    async def __aexit__(self, *exc: Any) -> None:
        await self.aclose()

    async def _ctx_provider(self, request: RequestContext) -> RuntimeContextBlock | Any:
        """Dispatch to ContextBuilder.provide."""
        return await self.ctx.provide(request)

    # ------------------------------------------------------------------ #
    # routing + degradation
    # ------------------------------------------------------------------ #
    def _role_for(self, role: ModelRole) -> list[ProviderSpec]:
        """Candidate presets for a role, ordered best-first, ending on the other."""
        if role == ModelRole.ONLINE:
            primary, fallback = self._online_spec, self._offline_spec
        elif role == ModelRole.ROUTINE:
            primary = self._routine_spec or self._offline_spec
            fallback = self._online_spec
        else:  # OFFLINE explicit
            primary, fallback = self._offline_spec, self._online_spec
        cands = [c for c in (primary, fallback) if c is not None]
        return cands or []

    async def run(
        self,
        prompt: str,
        *,
        role: ModelRole = ModelRole.ROUTINE,
        session_key: str = "adviser:default",
        blocks: list[RuntimeContextBlock] | None = None,
        parse_json: bool = False,
        model_preset: str | None = None,
        attributes: dict[str, Any] | None = None,
        ephemeral: bool = False,
    ) -> LLMResult:
        """Run the agent with automatic degradation.

        Tries each candidate preset in order; on error or empty result, moves to
        the next. `degraded=True` is set when the first (preferred) provider fails.

        v0.8.4: providers sitting in breaker cooldown are skipped without
        paying their timeout; the whole candidate loop holds one gateway
        permit, and callers inside `interactive_llm_scope()` jump the queue.

        A2: `ephemeral=True` marks a stateless single-turn task — the SDK then
        neither persists the turn nor compacts session history, so batch
        report/QA prompts cannot bloat the session or replay stale turns.
        """
        candidates = self._role_for(role)
        if model_preset:
            # an explicit preset goes FIRST, not alone: if it fails we still
            # degrade through the role's remaining providers instead of giving
            # up ("automatic degradation" must hold for every entry point)
            forced = ProviderSpec(role=ModelRole.ROUTINE, model_preset=model_preset)
            candidates = [forced] + [c for c in candidates
                                     if c.model_preset != model_preset]
        # If we have no configured providers at all, surface a clear error.
        if not candidates:
            raise ProviderUnavailable(
                "No provider configured for role. Add providers.online/offline/routine."
            )

        attrs = dict(attributes or {})
        if blocks is not None:
            attrs["ea_blocks"] = blocks

        priority = 1 if LLM_PRIORITY.get() == INTERACTIVE else 0
        # acquire sits OUTSIDE the try: if cancelled while queued, acquire
        # itself returns the (never-granted) wait slot — release must not run.
        await self._sema.acquire(priority)
        try:
            last_err: str | None = None
            skipped: list[str] = []
            for idx, spec in enumerate(candidates):
                # Breaker key includes the ROLE: two providers sharing a preset
                # name (e.g. an online and an offline spec pointing at the same
                # preset string) must not open each other's circuits, or a
                # single dead provider silently amputates the degradation chain.
                key = f"{role.value}:{spec.model_preset or spec.model or 'default'}"
                if self._breaker.open(key):
                    # dead provider: skip fast instead of eating timeout_s
                    skipped.append(key)
                    last_err = f"provider {key} in circuit-breaker cooldown"
                    continue
                try:
                    res = await self._run_once(prompt, spec, session_key,
                                               parse_json=parse_json, attributes=attrs,
                                               ephemeral=ephemeral)
                    if res.error:
                        raise RuntimeError(res.error)
                    # An EMPTY reply is a provider failure, not a success — the
                    # docstring always promised "on error or empty result, moves
                    # to the next". Silently returning "" without degraded=True
                    # breaks the honest-refusal contract downstream.
                    if not res.content.strip():
                        raise RuntimeError(
                            f"provider {key} returned an empty response")
                    self._breaker.success(key)
                    res.degraded = idx > 0
                    res.used_role = role
                    return res
                except (TimeoutError, ProviderUnavailable, RuntimeError) as exc:
                    last_err = str(exc)
                    self._breaker.fail(key)
                    # try next preset
            if len(skipped) == len(candidates):
                return LLMResult(
                    error=f"all providers skipped (circuit open): {last_err}")
            return LLMResult(error=f"all providers failed: {last_err}")
        finally:
            self._sema.release()

    def provider_health(self) -> dict[str, dict[str, float]]:
        """Per-provider breaker state (tests + /metrics + /stats)."""
        return self._breaker.health()

    def queue_stats(self) -> dict[str, int]:
        """Concurrency-gate watermark (v0.8.6): permits free + queued waiters
        split by lane, so a saturated gateway is visible before humans notice
        the queue delay."""
        return self._sema.stats()

    async def _run_once(
        self,
        prompt: str,
        spec: ProviderSpec,
        session_key: str,
        *,
        parse_json: bool,
        attributes: dict[str, Any],
        ephemeral: bool = False,
    ) -> LLMResult:
        bot = self._bot
        if bot is None:
            raise ProviderUnavailable("gateway not started")
        if parse_json:
            prompt = _json_prompt(prompt)
        label = spec.model_preset or spec.model
        run_kwargs: dict[str, Any] = dict(
            session_key=session_key,
            model_preset=spec.model_preset or None,
            model=spec.model or None,
            attributes=attributes,
            ephemeral=ephemeral,
        )
        # Per-iteration watchdog rides the SDK's public hooks surface. Test
        # doubles without a hooks parameter keep the legacy total-timeout-only
        # behavior — production Nanobot always accepts hooks. Probed once per
        # bot instance, not per request.
        accepts_hooks = getattr(self, "_hooks_ok", None)
        if accepts_hooks is None:
            try:
                accepts_hooks = "hooks" in inspect.signature(bot.run).parameters
            except (TypeError, ValueError):
                accepts_hooks = False
            self._hooks_ok = accepts_hooks
        if accepts_hooks:
            run_kwargs["hooks"] = [_IterationBudgetHook(spec.timeout_s, label)]
        # Total ceiling: explicit total_timeout_s, else one budget per possible
        # continuation turn (nanobot caps truncated-output continuation at 3).
        total = spec.total_timeout_s if spec.total_timeout_s > 0 else spec.timeout_s * 3
        try:
            result = await asyncio.wait_for(
                bot.run(prompt, **run_kwargs),
                timeout=total,
            )
        except TimeoutError:
            raise ProviderUnavailable(
                f"provider {label} timed out (total budget {total:.0f}s)")
        except Exception as exc:
            raise ProviderUnavailable(f"provider {label} error: {exc}")

        if result.error:
            raise ProviderUnavailable(result.error)

        content = result.content or ""
        # B9: agents deliver documents through the message() tool — the final
        # assistant text is then a chat acknowledgement ("报告已生成并发送。")
        # while the real document sits in the tool-call arguments. Archiving
        # the acknowledgement loses the report (observed live: 4k-char report
        # in message(), 101-char receipt returned). Recover the LAST document
        # payload when it is substantially larger than the final text; a
        # genuinely direct answer stays untouched because it is the longest.
        delivered = _last_message_payload(getattr(result, "messages", None))
        if delivered and len(delivered) > max(len(content) * 2, 500):
            content = delivered
        # Output budget enforcement. nanobot's SDK takes no per-call
        # max_tokens (generation settings come from the model preset), so the
        # configured spec.max_tokens cannot be plumbed into the wire call.
        # What we CAN do honestly: hard-truncate runaway output past the
        # budget and flag it, so a learn pass rewriting the whole MEMORY.md
        # can never silently exceed the operator's configured ceiling.
        budget = max(1, int(getattr(spec, "max_tokens", 0) or 0))
        truncated = False
        if budget and len(content) > budget * 4:  # ~4 chars/token heuristic
            content = content[:budget * 4]
            truncated = True
        parsed = None
        if parse_json:
            parsed = _parse_json(content)
            if parsed is None and content.strip():
                # non-JSON but had response: degrade would fail; treat as content
                pass
        # nanobot reports usage as an LLMUsage dataclass (no .get) — normalize
        # at the boundary so LLMResult.usage stays a plain dict for the runlog
        # writers and JSON serializers downstream.
        raw_usage = result.usage
        to_dict = getattr(raw_usage, "to_dict", None)
        usage = to_dict() if callable(to_dict) else (raw_usage or {})
        return LLMResult(
            content=content,
            used_provider=spec.model_preset or spec.model or "",
            usage=usage,
            parsed_json=parsed,
            truncated=truncated,
        )

    # shorthand
    @property
    def bot(self) -> Nanobot:
        if self._bot is None:
            raise RuntimeError("gateway not started")
        return self._bot


def _resolve_config_path(config: AdviserConfig) -> Any:
    raw = config.defaults.get("config_path")
    if raw is None:
        return None
    from pathlib import Path

    p = Path(raw)
    if not p.is_absolute():
        # resolve relative to the adviser config location when known
        src = config.defaults.get("_source_file")
        if src:
            p = Path(src).parent / p
    return p


def _materialize_runtime_config(config: AdviserConfig) -> Any:
    """Resolve the nanobot runtime config, applying deployment-time overrides.

    Container/compose deployments reach Ollama at a service hostname, not
    127.0.0.1, but the checked-in runtime config must keep the bare-metal
    default. OXPECKER_OLLAMA_API_BASE overrides every provider's apiBase
    whose host is loopback (an explicitly configured remote gateway is left
    alone). The merged copy lands OUTSIDE the workspace — nanobot refuses a
    config inside its own workspace ("session storage must be outside the
    agent workspace"), so it goes next to the workspace directory; when that
    parent is not writable (container root), fall back to a sibling sessions
    dir under the process CWD. Without overrides the original path is used.
    """
    import os

    p = _resolve_config_path(config)
    override = os.environ.get("OXPECKER_OLLAMA_API_BASE", "").strip()
    if p is None or not override:
        return p
    from pathlib import Path
    from urllib.parse import urlparse

    src = Path(p)
    if not src.is_file():
        return p
    try:
        raw = json.loads(src.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        # a broken runtime config is nanobot's error to report, not ours
        return p
    changed = False
    for prov in (raw.get("providers") or {}).values():
        if not isinstance(prov, dict):
            continue
        base = prov.get("apiBase") or ""
        host = urlparse(base).hostname
        if host in ("127.0.0.1", "localhost", "::1"):
            prov["apiBase"] = override
            changed = True
    if not changed:
        return p
    ws = Path(config.workspace)
    candidates = [
        ws.parent / "nanobot.runtime.effective.json",
        Path.cwd() / "sessions" / "nanobot.runtime.effective.json",
    ]
    payload = json.dumps(raw, ensure_ascii=False, indent=2) + "\n"
    for out in candidates:
        try:
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(payload, encoding="utf-8")
            return out
        except OSError:
            continue
    # no writable location — nanobot will surface the original config's error
    return p


def _json_prompt(prompt: str) -> str:
    return (
        "Return ONLY a single valid JSON object. Do not wrap in ```json fences, "
        "do not add commentary. Follow the schema described in the task.\n\n"
        f"{prompt}"
    )


def _last_message_payload(messages: Any) -> str:
    """The content of the LAST message() tool call in a captured turn (B9).

    nanobot's SDKCaptureHook records the turn's message list; a document the
    model delivered via message(content=...) lives in the assistant message's
    tool_calls arguments, not in the final text. Only the last call counts —
    earlier ones may be drafts the model revised. Defensive parsing: any
    malformed record is skipped, never raised.
    """
    if not messages:
        return ""
    for m in reversed(messages):
        if not isinstance(m, dict) or m.get("role") != "assistant":
            continue
        for tc in reversed(m.get("tool_calls") or []):
            fn = tc.get("function") if isinstance(tc, dict) else None
            if not isinstance(fn, dict) or fn.get("name") != "message":
                continue
            args = fn.get("arguments")
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except ValueError:
                    continue
            if isinstance(args, dict):
                text = args.get("content")
                if isinstance(text, str) and text.strip():
                    return text
    return ""


def _parse_json(content: str) -> Any:
    content = content.strip()
    # strip possible code fences
    m = re.search(r"```(?:json)?\s*(.*?)```", content, re.DOTALL)
    if m:
        content = m.group(1).strip()
    try:
        return json.loads(content)
    except json.JSONDecodeError:
        # Robust fallback: many small/local models wrap a JSON object in prose
        # or trailing text. Scan for the first balanced { ... } block and try to
        # decode just that span so a single valid object can still be recovered.
        start = content.find("{")
        if start >= 0:
            depth = 0
            for i in range(start, len(content)):
                ch = content[i]
                if ch == "{":
                    depth += 1
                elif ch == "}":
                    depth -= 1
                    if depth == 0:
                        try:
                            return json.loads(content[start:i + 1])
                        except json.JSONDecodeError:
                            return None
        return None
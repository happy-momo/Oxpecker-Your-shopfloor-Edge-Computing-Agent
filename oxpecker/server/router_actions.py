"""Write-side actions + SSE streams.

Write actions (run-now / report / learn / ask) reuse the exact same deterministic
services the CLI drives, and every one goes through the freshness gate — a missing
or stale snapshot is refused with ``ok=false`` and a human-readable reason, never
used to drive the model. This keeps the "no data → refuse to guess" guarantee the
industrial contract demands.

The SSE streams:
  * ``/stream/telemetry``  — every new snapshot (Monitor page live curves).
  * ``/stream/alerts``    — real state changes worth the operator's attention
                            (deduped + debounced; planned-downtime exempt).
  * ``/stream/task/{token}`` — progress/result of a write action the UI triggered.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, Literal
from uuid import uuid4

from fastapi import APIRouter, BackgroundTasks, Request
from pydantic import BaseModel, Field

from ..config.model import ModelRole
from ..errors import _MSG
from ..core.bus import KIND_ALERT, KIND_SNAPSHOT, KIND_TASK, make_snapshot_event
from ..llm.gateway import interactive_llm_scope
from .deps import AppState
from .schemas import fail, ok
from .streaming import stream_bus

router = APIRouter(tags=["actions"])

# Background report/learn tasks run unattended: a provider that hangs (socket
# stuck in a retry chain) would otherwise hold phase=start forever and the
# task SSE stream never reaches a terminal state. 10 minutes covers a slow
# provider chain (timeout_s × degradation hops); beyond that the task is
# genuinely wedged and must be terminated so the client sees phase=timeout.
TASK_TIMEOUT_S = 600.0


async def _state(request: Request) -> AppState:
    return request.app.state.edge


def _sse_auth(request: Request, state: AppState) -> Any:
    """Liveness closure for stream_bus: re-verify the bearer/query token against
    the LIVE credential generation on every loop turn, so PIN rotation/logout
    ends open SSE streams instead of leaking data until the socket dies.
    None when the PIN gate is disabled (nothing to revoke)."""
    if state.config.hmi_pin in ("", "none", None):
        return None
    from .security import verify_token
    auth = request.headers.get("authorization", "")
    token = auth[7:] if auth.lower().startswith("bearer ") else \
        request.query_params.get("token", "")
    secret = state.auth_secret

    def _check() -> bool:
        return verify_token(token, secret, gen=state.auth_gen)
    return _check


# --------------------------------------------------------------------------- #
#  SSE streams
# --------------------------------------------------------------------------- #
@router.get("/stream/telemetry")
async def stream_telemetry(request: Request) -> Any:
    state: AppState = await _state(request)
    return await stream_bus(state.bus, [KIND_SNAPSHOT], replay=True,
                            auth_check=_sse_auth(request, state))


@router.get("/stream/alerts")
async def stream_alerts(request: Request) -> Any:
    state: AppState = await _state(request)
    return await stream_bus(state.bus, [KIND_ALERT], replay=True,
                            auth_check=_sse_auth(request, state))


@router.get("/stream/task/{token}")
async def stream_task(request: Request, token: str) -> Any:
    state: AppState = await _state(request)
    # Only deliver task events whose token matches — each action gets a unique
    # token from _task, so a client subscribed to its own stream never sees
    # unrelated background tasks. (Legacy tokens were the bare kind string, which
    # still matches for old clients since start/done used the same value.)
    def _match(ev: dict) -> bool:
        payload = ev.get("payload") or {}
        return payload.get("token") == token
    return await stream_bus(state.bus, [KIND_TASK], replay=True, predicate=_match,
                            auth_check=_sse_auth(request, state))


# --------------------------------------------------------------------------- #
#  Write-side actions
# --------------------------------------------------------------------------- #
async def _publish_snapshot(state: AppState, asset_id: str, snap: dict[str, Any]) -> None:
    try:
        await state.bus.publish(KIND_SNAPSHOT, asset_id, payload=make_snapshot_event(asset_id, snap))
    except Exception:  # noqa: BLE001
        pass


@router.post("/api/assets/{asset_id}/run-now")
async def run_now(request: Request, asset_id: str) -> Any:
    state: AppState = await _state(request)
    asset = state.config.asset(asset_id)
    if asset is None:
        return fail(_MSG["cfg_unknown_asset"], code="cfg_unknown_asset")
    async with _task(state, asset_id, "run-now") as task:
        started = time.time()
        snap = await state.supervisor.run_once(asset)
        if isinstance(snap, dict) and snap.get("error"):
            task.mark_failed()
            return fail(f"run not OK: {snap.get('error')}", data={"token": task.token})
        from .alerts import publish_alert
        await _publish_snapshot(state, asset_id, snap)
        await publish_alert(state, asset_id, snap)
        # audit the manual run so it is distinguishable from scheduler ticks
        from ..core.runlog import log_run_event
        log_run_event(state.store, asset_id, "run_now", "ok", actor="hmi",
                      elapsed_s=round(time.time() - started, 3),
                      window_end=snap.get("window_end", ""))
        snap["token"] = task.token
        return ok(data=snap)


@router.post("/api/assets/{asset_id}/report")
async def report(request: Request, asset_id: str,
                 background: BackgroundTasks) -> Any:
    """Trigger a deep report; returns the task token IMMEDIATELY.

    A deep report can hold the event loop for minutes (LLM timeouts × provider
    chain). Inline awaiting it made the browser time out and retry → double
    execution. The token + /stream/task/{token} SSE already exist; the client
    watches the stream for phase=done/failed instead of holding the HTTP call.
    """
    state: AppState = await _state(request)
    asset = state.config.asset(asset_id)
    if asset is None:
        return fail(_MSG["cfg_unknown_asset"], code="cfg_unknown_asset")

    token = uuid4().hex  # minted HERE so the client's stream matches the task
    async def _run() -> None:
        # v0.8.4: the operator clicked this button and is watching the task
        # stream — a manual report/learn is interactive traffic even though it
        # runs as a background task. Scope INSIDE the coroutine: BackgroundTasks
        # run after the endpoint returns, when the request contextvar is gone.
        with interactive_llm_scope():
            async with _task(state, asset_id, "report", token=token) as task:
                started = time.time()
                try:
                    res = await asyncio.wait_for(
                        state.supervisor.run_deep_report(asset), timeout=TASK_TIMEOUT_S)
                    from ..core.runlog import log_run_event
                    if isinstance(res, dict) and res.get("error"):
                        log_run_event(state.store, asset_id, "deep_report", "gated",
                                      reason=res["error"][:200], actor="hmi",
                                      elapsed_s=round(time.time() - started, 3))
                        task.mark_failed(res["error"])
                        return
                    log_run_event(state.store, asset_id, "deep_report", "ok",
                                  reason=f"provider={res.get('used_provider', res.get('provider', ''))}",
                                  actor="hmi",
                                  elapsed_s=round(time.time() - started, 3),
                                  detail=str(res.get("report_dir", ""))[:200],
                                  usage=res.get("usage"))
                except TimeoutError:
                    from ..core.runlog import log_run_event
                    log_run_event(state.store, asset_id, "deep_report", "exception",
                                  reason=f"task timeout after {TASK_TIMEOUT_S}s", actor="hmi",
                                  elapsed_s=round(time.time() - started, 3))
                    task.mark_timed_out(_MSG["task_timeout"].format(limit=TASK_TIMEOUT_S),
                        code="task_timeout")
                except Exception as exc:  # noqa: BLE001 — must not kill the worker
                    task.mark_failed(str(exc))

    background.add_task(_run)
    await state.bus.publish(KIND_TASK, asset_id,
                            payload={"token": token, "kind": "report", "phase": "queued"})
    return ok(data={"token": token, "queued": True})


@router.post("/api/assets/{asset_id}/learn")
async def learn(request: Request, asset_id: str,
                background: BackgroundTasks) -> Any:
    """Trigger a learn pass; returns the task token IMMEDIATELY (same rationale
    as /report — a learn call can hold the loop for minutes).

    Operator feedback recorded BEFORE this call is consumed deterministically:
    the notes land verbatim in MEMORY.md's 运维反馈记录 section even when the
    model pass fails, is gated, or its rewrite is rejected. There is NO
    auto-trigger on feedback submission (each learn costs a model call) — run
    learn (cron learn_cron, default 03:00, or this endpoint) to absorb new
    notes. Poll /knowledge or the task stream for the outcome."""
    state: AppState = await _state(request)
    asset = state.config.asset(asset_id)
    if asset is None:
        return fail(_MSG["cfg_unknown_asset"], code="cfg_unknown_asset")

    token = uuid4().hex
    async def _run() -> None:
        # v0.8.4: manual learn is interactive traffic (operator watching the
        # task stream) — same rationale as /report above.
        with interactive_llm_scope():
            async with _task(state, asset_id, "learn", token=token) as task:
                started = time.time()
                try:
                    res = await asyncio.wait_for(
                        state.supervisor.run_learn(asset), timeout=TASK_TIMEOUT_S)
                    from ..core.runlog import log_run_event
                    result = res.result
                    if res.error:
                        if result and result.get("outcome") == "validation_rejected":
                            # Validation codes live in structured result metadata;
                            # the UI never has to parse an English error string.
                            task.mark_failed(res.error,
                                             code="learn_validation_failed", result=result)
                            return
                        # A1: a context-budget refusal was already audited as
                        # prompt_too_large by the learner — pass the code through
                        # untouched instead of mislabelling it a provider fault.
                        if res.error.startswith("prompt_too_large"):
                            task.mark_failed(res.error, result=result)
                            return
                        err = res.error if res.error.startswith(("no_", "insufficient_data")) \
                            else f"provider_failed: {res.error}"
                        log_run_event(state.store, asset_id, "learn", "gated",
                                      reason=err[:200], actor="hmi",
                                      elapsed_s=round(time.time() - started, 3))
                        task.mark_failed(err, result=result)
                        return
                    task.result = result
                    log_run_event(state.store, asset_id, "learn", "ok", actor="hmi",
                                  elapsed_s=round(time.time() - started, 3),
                                  usage=res.usage)
                except TimeoutError:
                    from ..core.runlog import log_run_event
                    log_run_event(state.store, asset_id, "learn", "exception",
                                  reason=f"task timeout after {TASK_TIMEOUT_S}s", actor="hmi",
                                  elapsed_s=round(time.time() - started, 3))
                    task.mark_timed_out(_MSG["task_timeout"].format(limit=TASK_TIMEOUT_S),
                        code="task_timeout")
                except Exception as exc:  # noqa: BLE001
                    task.mark_failed(str(exc))

    background.add_task(_run)
    await state.bus.publish(KIND_TASK, asset_id,
                            payload={"token": token, "kind": "learn", "phase": "queued"})
    return ok(data={"token": token, "queued": True})


class AskIn(BaseModel):
    question: str
    # allow the caller to request a stale snapshot explicitly (operator override);
    # default False keeps the strict fresh-data contract.
    allow_stale: bool = False


@router.post("/api/assets/{asset_id}/ask")
async def ask(request: Request, asset_id: str, body: AskIn) -> Any:
    state: AppState = await _state(request)
    asset = state.config.asset(asset_id)
    if asset is None:
        return fail(_MSG["cfg_unknown_asset"], code="cfg_unknown_asset")
    if not body.question.strip():
        return fail("question is required")
    started = time.time()
    # B3: freshness gate lives in QAEngine.ask itself; we surface its refusal
    # without driving the model when there is no fresh snapshot. v0.8.4: the
    # ask is THE interactive path (a person waiting) — mark it so the gateway
    # priority lane puts it ahead of learn/eval/report traffic.
    with interactive_llm_scope():
        res = await state.qa.ask(asset, body.question, role=ModelRole.ROUTINE,
                                 allow_stale=body.allow_stale)
    elapsed = round(time.time() - started, 3)
    # QAEngine.ask returns a Chinese *explanation* content even on a gate refusal,
    # but always sets error="no_fresh_snapshot: ...". The refusal must not look
    # like a real answer, so the HMI surfaces it as ok=false and does NOT render it
    # as an LLM answer. The model was never called in this path.
    # "degraded_read" is NOT a refusal: the model answered, with degraded=True and
    # a low-confidence prefix on the content. Before this fix the blanket
    # `if res.error:` turned every gate-admitted degraded answer (and every
    # allow_stale override) into a failure at this layer — the annotation
    # never reached the HMI.
    if res.error and not res.error.startswith("degraded_read"):
        # audit the refusal too: a spike of gate refusals is an ops signal
        from ..core.runlog import log_run_event
        # A1: prompt_too_large was already audited by QAEngine's pre-flight —
        # don't double-log it as "gated", and pass the code through untouched
        # so the UI can tell "prompt over budget" from "model unavailable".
        if not res.error.startswith("prompt_too_large"):
            log_run_event(state.store, asset_id, "qa", "gated",
                          reason=res.error[:200], actor="hmi", elapsed_s=elapsed,
                          detail=body.question[:150])
        # QAEngine returns error="no_fresh_snapshot: ..." for gate refusals;
        # anything else is a provider outage. Pass the code through untouched so
        # the UI can distinguish "no data to assess" from "model unavailable".
        return fail(res.error if res.error.startswith(("no_fresh_snapshot", "prompt_too_large"))
                    else f"provider_failed: {res.error}")
    # audit every QA call: without this row, "who asked what and what did the
    # system answer" is unanswerable — a core requirement for an audited HMI.
    from ..core.runlog import log_run_event
    log_run_event(state.store, asset_id, "qa", "ok",
                  reason=f"provider={res.used_provider}", actor="hmi",
                  elapsed_s=elapsed, detail=body.question[:150], usage=res.usage)
    return ok(data={
        "content": res.content,
        "used_provider": res.used_provider,
        "used_role": res.used_role.value if res.used_role else None,
        "degraded": res.degraded,
        "degraded_reason": (res.error or "").split(":")[-1]
            if (res.error or "").startswith("degraded_read:") else "",
        "elapsed_s": elapsed,
        # provenance of the snapshot the answer was actually built from — the
        # UI badge uses this instead of guessing from live telemetry
        "snapshot": res.snapshot_meta or None,
    })


class TriageIn(BaseModel):
    # optional alert context: entering from an alert row carries its ts so the
    # card anchors on that episode; absent → triage the latest snapshot.
    alert_ts: float | None = None
    lang: Literal["zh", "en"] = "zh"


@router.post("/api/assets/{asset_id}/triage")
async def triage(request: Request, asset_id: str, body: TriageIn) -> Any:
    state: AppState = await _state(request)
    asset = state.config.asset(asset_id)
    if asset is None:
        return fail(_MSG["cfg_unknown_asset"], code="cfg_unknown_asset")
    started = time.time()
    # interactive path (a worker waiting at the machine): same priority lane
    # as ask. The read gate lives inside TriageService.build — a missing/stale
    # snapshot refuses without driving the model.
    with interactive_llm_scope():
        card = await state.triage.build(asset, alert_ts=body.alert_ts, lang=body.lang,
                                        role=ModelRole.ROUTINE)
    elapsed = round(time.time() - started, 3)
    from ..core.runlog import log_run_event
    err = card.get("error")
    if err:
        if not str(err).startswith("prompt_too_large"):
            log_run_event(state.store, asset_id, "triage", "gated",
                          reason=str(err)[:200], actor="hmi", elapsed_s=elapsed)
        return fail(err if str(err).startswith(("no_fresh_snapshot", "prompt_too_large"))
                    else f"provider_failed: {err}")
    log_run_event(state.store, asset_id, "triage",
                  "degraded" if card.get("degraded") else "ok",
                  reason=f"provider={card.get('used_provider')}", actor="hmi",
                  elapsed_s=elapsed)
    card["elapsed_s"] = elapsed
    return ok(data=card)


class TriageVoteIn(BaseModel):
    verdict: Literal["useful", "not_useful"]
    alert_ts: float | None = None
    # zero-burden: a signature is optional (unlike ack). Present → attributed.
    operator: str = Field(default="", max_length=64)


@router.post("/api/assets/{asset_id}/triage/vote")
async def triage_vote(request: Request, asset_id: str, body: TriageVoteIn) -> Any:
    state: AppState = await _state(request)
    if state.config.asset(asset_id) is None:
        return fail(_MSG["cfg_unknown_asset"], code="cfg_unknown_asset")
    started = time.time()
    from ..qa.triage import vote_note
    from .alerts import clean_operator
    subject = ""
    if body.alert_ts is not None:
        alert = next((a for a in state.store.read_alerts(asset_id)
                      if abs(float(a.get("ts", 0)) - body.alert_ts) < 1e-6), None)
        subject = str((alert or {}).get("subject") or "")
    note = vote_note(body.verdict, subject)
    op = clean_operator(body.operator)
    # kind="triage_vote": the learner filters these out of the handling ledger
    # (a UI signal, not an operator correction), but the row still lands in
    # feedback.jsonl + runlog for audit and future relevance weighting.
    state.feedback.record(asset_id, note, kind="triage_vote",
                          verdict=body.verdict, subject=subject, operator=op)
    from ..core.runlog import log_run_event
    log_run_event(state.store, asset_id, "triage_vote", "ok",
                  actor=f"hmi:{op}" if op else "hmi",
                  detail=note[:200], elapsed_s=round(time.time() - started, 3))
    return ok(data={"recorded": True, "verdict": body.verdict})


# A tiny context manager so write actions are traceable in the task stream.
class _task:
    def __init__(self, state: AppState, asset_id: str, kind: str,
                 token: str | None = None):
        self.state = state
        self.asset_id = asset_id
        self.kind = kind
        # token is shared with the endpoint that announced it (report/learn
        # return the token BEFORE the background task runs) so the client's
        # /stream/task/{token} subscription matches start/done. run-now and
        # other inline callers let _task mint its own.
        self.token = token or uuid4().hex  # unique per action so /stream/task/{token} can isolate it
        self.failed = False  # set by handlers returning fail() so __aexit__ reports it
        self.error = ""      # gate/provider reason — the UI must say WHY it failed
        self.code: str = ""  # stable machine code for the terminal error (oxpecker/errors.py)
        self.result: dict[str, Any] | None = None
        self.terminal_phase: str | None = None

    async def __aenter__(self):
        await self.state.bus.publish(KIND_TASK, self.asset_id,
                                     payload={"token": self.token, "kind": self.kind,
                                              "phase": "start"})
        # journal the in-flight task so a restart can answer for it (the
        # client's SSE watchdog would otherwise blame the provider). Defensive
        # access: minimal test stand-ins without a journal stay functional.
        journal = getattr(self.state, "task_journal", None)
        if journal is not None:
            journal.append({"token": self.token, "kind": self.kind,
                            "asset_id": self.asset_id, "status": "running"})
        return self

    def mark_failed(self, error: str = "", *, code: str = "",
                    result: dict[str, Any] | None = None) -> None:
        self.failed = True
        self.terminal_phase = "failed"
        if error:
            self.error = error
        self.code = code
        self.result = result

    def mark_timed_out(self, error: str, code: str = "") -> None:
        self.failed = True
        self.terminal_phase = "timeout"
        self.error = error
        self.code = code

    async def __aexit__(self, exc_type, exc, tb):
        phase = self.terminal_phase or ("failed" if (exc or self.failed) else "done")
        payload: dict[str, Any] = {"token": self.token, "kind": self.kind, "phase": phase}
        if exc_type is not None:
            payload["error"] = str(exc)
            # OxError raised through a task keeps its machine code for the UI
            payload["code"] = getattr(exc, "code", None) or ""
        elif self.error:
            # a gated/provider failure must carry its reason — "failed" alone is
            # unactionable for the operator and unanswerable in an audit
            payload["error"] = self.error
            if self.code:
                payload["code"] = self.code
        if self.result is not None:
            payload["result"] = self.result
        await self.state.bus.publish(KIND_TASK, self.asset_id, payload=payload)
        # terminal journal row: the startup replay must see this token closed
        journal = getattr(self.state, "task_journal", None)
        if journal is not None:
            record = {"token": self.token, "kind": self.kind,
                      "asset_id": self.asset_id, "status": phase,
                      "error": payload.get("error", "")}
            if self.result is not None:
                record["result"] = self.result
            journal.append(record)

async def recover_pending_tasks(state: AppState) -> int:
    """Startup: journal entries still `running` from a previous process get an
    honest terminal failed event — the client's watchdog would otherwise blame
    the provider for an operator-side restart. Returns the recovered count."""
    journal = state.task_journal
    pending = journal.open_tasks()
    for rec in pending:
        await state.bus.publish(
            KIND_TASK, rec.get("asset_id", ""),
            payload={"token": rec["token"], "kind": rec.get("kind", ""),
                     "phase": "failed",
                     "error": _MSG["task_recovered_after_restart"],
                     "code": "task_recovered_after_restart"})
    journal.mark_recovered([r["token"] for r in pending])
    journal.compact()  # M-1: bound the journal's growth per restart cycle
    return len(pending)

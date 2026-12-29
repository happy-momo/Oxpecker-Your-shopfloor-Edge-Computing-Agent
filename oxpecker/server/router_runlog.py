"""Read-side API: feedback + audit runlog for an asset.

Auditing is a first-class contract: every state-changing HTTP action (ack,
feedback, ask, run-now, threshold edit) lands in runlog.jsonl with actor +
duration, and the runlog itself supports cursor pagination + CSV export so an
auditor can reconcile "what happened" beyond the newest N rows.
"""

from __future__ import annotations

import time
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field

from .deps import AppState
from .schemas import fail, ok
from ..errors import _MSG

router = APIRouter(prefix="/api", tags=["runlog"])


async def _state(request: Request) -> AppState:
    return request.app.state.edge


def _actor(operator: str) -> str:
    """Audit actor with an optional operator signature: "hmi:张三".

    The shared-PIN terminal cannot authenticate individuals; the signature is
    the shift-crew attribution layer (WHO handled the 03:00 critical) — an
    audit attribution, not an identity claim. Other write actions may still
    omit a signature; acknowledgement validates it before calling this helper.
    """
    from .alerts import clean_operator
    name = clean_operator(operator)
    return f"hmi:{name}" if name else "hmi"


def _signed(operator: str, note: str) -> str:
    """Prefix a feedback note with the operator's signature so the learn loop
    (and MEMORY.md's 运维反馈记录) can attribute the correction to a person."""
    from .alerts import clean_operator
    name = clean_operator(operator)
    return f"【{name}】{note}" if name else note


@router.get("/assets/{asset_id}/feedback")
async def list_feedback(request: Request, asset_id: str) -> Any:
    state: AppState = await _state(request)
    if state.config.asset(asset_id) is None:
        return fail(_MSG["cfg_unknown_asset"], code="cfg_unknown_asset")
    return ok(data=state.store.read_feedback(asset_id))


class FeedbackIn(BaseModel):
    # bounded + sanitized: a note flows into the learn prompt (injection
    # surface) and onto every SSE subscriber; an unbounded 10MB note is a
    # memory/disk/bandwidth lever. 2000 chars covers any real operator note.
    note: str = Field(..., min_length=1, max_length=2000)
    # optional on the standalone feedback API (ack requires a signature)
    operator: str = Field(default="", max_length=64)


@router.post("/assets/{asset_id}/feedback")
async def add_feedback(request: Request, asset_id: str, body: FeedbackIn) -> Any:
    state: AppState = await _state(request)
    if state.config.asset(asset_id) is None:
        return fail(_MSG["cfg_unknown_asset"], code="cfg_unknown_asset")
    started = time.time()
    note = body.note.strip()
    if not note:
        return fail("note is required")
    recorded = _signed(body.operator, note)
    state.feedback.record(asset_id, recorded)
    await state.bus.publish("feedback", asset_id, payload={"note": recorded})
    from ..core.runlog import log_run_event
    log_run_event(state.store, asset_id, "feedback", "ok", actor=_actor(body.operator),
                  detail=recorded[:200], elapsed_s=round(time.time() - started, 3))
    return ok(data={"recorded": True})


@router.get("/assets/{asset_id}/runlog")
async def list_runlog(request: Request, asset_id: str, limit: int = 200,
                      before: int = 0) -> Any:
    """Audit rows, newest-first, offset-cursor paginated.

    ``before`` is the number of rows already consumed from the newest end
    (page N returns rows[N*limit:(N+1)*limit] of the newest-first sequence).
    A timestamp cursor breaks when several rows share one second
    (``timespec='seconds'``); an offset against the retention-bounded ledger
    is stable for audit browsing. ``limit`` is clamped to [1, 1000] — an
    unbounded limit on a 10k-row ledger is a memory + loop-stall lever.
    """
    state: AppState = await _state(request)
    if state.config.asset(asset_id) is None:
        return fail(_MSG["cfg_unknown_asset"], code="cfg_unknown_asset")
    limit = max(1, min(1000, limit))
    offset = max(0, int(before))
    all_rows = list(reversed(state.store.read_runlog(asset_id, limit=0)))  # newest-first
    rows = all_rows[offset: offset + limit]
    next_before = offset + limit if offset + limit < len(all_rows) else None
    return ok(data={"rows": rows, "next_before": next_before, "total": len(all_rows)})


@router.get("/assets/{asset_id}/runlog.csv")
async def export_runlog_csv(request: Request, asset_id: str) -> Any:
    """Full audit ledger as CSV for external reconciliation (audit requirement)."""
    state: AppState = await _state(request)
    if state.config.asset(asset_id) is None:
        return fail(_MSG["cfg_unknown_asset"], code="cfg_unknown_asset")
    rows = state.store.read_runlog(asset_id, limit=0)
    import csv
    import io
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["timestamp", "date", "kind", "outcome", "reason", "detail", "actor"])
    for r in rows:
        writer.writerow([_csv_safe(r.get("timestamp", "")), _csv_safe(r.get("date", "")),
                         _csv_safe(r.get("kind", "")),
                         _csv_safe(r.get("outcome", "")), _csv_safe(r.get("reason", "")),
                         _csv_safe((r.get("detail") or "").replace("\n", " ")),
                         _csv_safe(r.get("actor", ""))])
    return PlainTextResponse(
        buf.getvalue(), media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition":
                 f'attachment; filename="{asset_id}-runlog.csv"'})


def _csv_safe(v: Any) -> Any:
    """Neutralize CSV formula injection.

    Note/feedback fields are operator free-text that lands in the audit ledger;
    opened in Excel/WPS, a cell starting with ``=``/``+``/``-``/``@`` evaluates
    as a formula (=cmd() etc). Prefixing a quote renders it inert while normal
    text passes through untouched.
    """
    s = str(v)
    if s[:1] in ("=", "+", "-", "@"):
        return "'" + s
    return s


@router.get("/assets/{asset_id}/alerts")
async def list_alerts(request: Request, asset_id: str, include_acked: bool = False) -> Any:
    state: AppState = await _state(request)
    if state.config.asset(asset_id) is None:
        return fail(_MSG["cfg_unknown_asset"], code="cfg_unknown_asset")
    from .alerts import list_alerts as _list
    return ok(data=_list(state, asset_id, include_acked=include_acked))


def _ack_operator(body: AckIn | AckAllIn | None) -> str:
    """Return the sanitized, required acknowledgement signature."""
    from .alerts import clean_operator
    return clean_operator(body.operator if body else "")


def _operator_required() -> Any:
    return fail(_MSG["ack_operator_required"], status=400,
                code="ack_operator_required")


class AckIn(BaseModel):
    ts: float
    # how the alert was handled — persisted on the alert AND fed to the learn
    # loop via the feedback ledger, closing the alert→action→knowledge chain
    note: str = Field(default="", max_length=2000)
    # WHO handled it — persisted as ack_by + runlog actor (shift-crew audit).
    # Empty is rejected after sanitation, including a missing request body.
    operator: str = Field(default="", max_length=64)


@router.post("/assets/{asset_id}/alerts/{ts}/ack")
async def ack_alert(request: Request, asset_id: str, ts: float, body: AckIn | None = None) -> Any:
    state: AppState = await _state(request)
    if state.config.asset(asset_id) is None:
        return fail(_MSG["cfg_unknown_asset"], code="cfg_unknown_asset")
    started = time.time()
    note = (body.note.strip() if body and body.note else "")
    operator = _ack_operator(body)
    if not operator:
        return _operator_required()
    from .alerts import acknowledge
    ok_res = await acknowledge(state, asset_id, ts, note=note, operator=operator)
    # audit: who acknowledged what, when, and (optionally) how it was handled.
    # Without this row, "who confirmed the 03:00 critical" is unanswerable.
    from ..core.runlog import log_run_event
    log_run_event(state.store, asset_id, "ack", "ok" if ok_res else "no_data",
                  actor=_actor(operator),
                  reason=f"ts={ts}" + (f" note={note[:150]}" if note else ""),
                  elapsed_s=round(time.time() - started, 3))
    if ok_res and note:
        # the operator's handling note is exactly the correction the learner
        # consumes — record it as feedback so the next learn pass sees it
        state.feedback.record(asset_id, _signed(operator, f"【告警处理】{note}"))
    return ok(data={"acked": ok_res})


class AckAllIn(BaseModel):
    subject: str | None = Field(default=None,
                                description="optional filter: ack only this subject (warn/critical/offline/stale)")
    note: str = Field(default="", max_length=2000)
    operator: str = Field(default="", max_length=64)


@router.post("/assets/{asset_id}/alerts/ack-all")
async def ack_all(request: Request, asset_id: str, body: AckAllIn | None = None) -> Any:
    """Bulk-acknowledge unacked alerts of one asset, optionally filtered by subject."""
    state: AppState = await _state(request)
    if state.config.asset(asset_id) is None:
        return fail(_MSG["cfg_unknown_asset"], code="cfg_unknown_asset")
    started = time.time()
    subject = body.subject if body and body.subject else None
    note = (body.note.strip() if body and body.note else "")
    operator = _ack_operator(body)
    if not operator:
        return _operator_required()
    from .alerts import acknowledge_many
    n = await acknowledge_many(state, asset_id, subject=subject, note=note, operator=operator)
    from ..core.runlog import log_run_event
    log_run_event(state.store, asset_id, "ack", "ok" if n else "no_data",
                  actor=_actor(operator),
                  reason=f"bulk n={n}" + (f" subject={subject}" if subject else "")
                  + (f" note={note[:150]}" if note else ""),
                  elapsed_s=round(time.time() - started, 3))
    if n and note:
        state.feedback.record(asset_id, _signed(
            operator,
            f"【告警处理】批量确认 {n} 条{('[' + subject + ']') if subject else ''}：{note}"))
    return ok(data={"acked": n})


@router.post("/alerts/ack-all")
async def ack_all_fleet(request: Request, body: AckAllIn | None = None) -> Any:
    """Fleet-wide bulk ack — the post-outage sweep across every asset at once."""
    state: AppState = await _state(request)
    started = time.time()
    subject = body.subject if body and body.subject else None
    note = (body.note.strip() if body and body.note else "")
    operator = _ack_operator(body)
    if not operator:
        return _operator_required()
    from .alerts import acknowledge_many
    total = 0
    from ..core.runlog import log_run_event
    for asset in state.config.assets:
        n = await acknowledge_many(state, asset.asset_id, subject=subject, note=note,
                                   operator=operator)
        total += n
        # the handling note must only feed the learn loop for assets that
        # actually had alerts acknowledged — a blanket record would inject
        # unrelated "handling" text into every asset's knowledge base
        if n and note:
            state.feedback.record(
                asset.asset_id, _signed(
                    operator,
                    f"【告警处理】批量确认 {n} 条{('[' + subject + ']') if subject else ''}：{note}"))
        log_run_event(state.store, asset.asset_id, "ack",
                      "ok" if n else "no_data", actor=_actor(operator),
                      reason=f"fleet-bulk n={n}",
                      elapsed_s=round(time.time() - started, 3))
    return ok(data={"acked": total})


# ------------------------------------------------------- agent self alerts --
# The system ledger (assets/_system/alerts.jsonl) is NOT a config asset, so
# the /assets/{id} routes above intentionally refuse it. These dedicated
# routes expose the SAME read/ack semantics without a config entry — and
# never feed handling notes to the learner (agent trouble is not machine
# maintenance knowledge).


@router.get("/self/alerts")
async def list_self_alerts(request: Request, include_acked: bool = False) -> Any:
    state: AppState = await _state(request)
    from ..core.selfmon import SYSTEM_ASSET_ID
    from .alerts import list_alerts as _list
    return ok(data=_list(state, SYSTEM_ASSET_ID, include_acked=include_acked))


@router.post("/self/alerts/{ts}/ack")
async def ack_self_alert(request: Request, ts: float, body: AckIn | None = None) -> Any:
    state: AppState = await _state(request)
    started = time.time()
    note = (body.note.strip() if body and body.note else "")
    operator = _ack_operator(body)
    if not operator:
        return _operator_required()
    from ..core.selfmon import SYSTEM_ASSET_ID
    from .alerts import acknowledge
    ok_res = await acknowledge(state, SYSTEM_ASSET_ID, ts, note=note, operator=operator)
    from ..core.runlog import log_run_event
    log_run_event(state.store, SYSTEM_ASSET_ID, "ack", "ok" if ok_res else "no_data",
                  actor=_actor(operator),
                  reason=f"ts={ts}" + (f" note={note[:150]}" if note else ""),
                  elapsed_s=round(time.time() - started, 3))
    return ok(data={"acked": ok_res})


@router.post("/self/alerts/ack-all")
async def ack_all_self(request: Request, body: AckAllIn | None = None) -> Any:
    """Bulk-ack self alerts (always subject=self — agent incidents only)."""
    state: AppState = await _state(request)
    started = time.time()
    note = (body.note.strip() if body and body.note else "")
    operator = _ack_operator(body)
    if not operator:
        return _operator_required()
    from ..core.selfmon import SYSTEM_ASSET_ID
    from .alerts import acknowledge_many
    n = await acknowledge_many(state, SYSTEM_ASSET_ID, subject="self",
                               note=note, operator=operator)
    from ..core.runlog import log_run_event
    log_run_event(state.store, SYSTEM_ASSET_ID, "ack", "ok" if n else "no_data",
                  actor=_actor(operator),
                  reason=f"bulk n={n}" + (f" note={note[:150]}" if note else ""),
                  elapsed_s=round(time.time() - started, 3))
    return ok(data={"acked": n})

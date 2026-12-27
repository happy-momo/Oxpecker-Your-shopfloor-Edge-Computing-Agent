"""Point discovery + LLM mapping suggestion APIs.

Three-phase flow for connector auto-configuration:

1. ``POST /api/connectors/scan`` — background scan (OPC UA browse / Modbus
   range probe / MQTT wildcard observe), returns a task token immediately;
   progress phases flow on the existing ``/stream/task/{token}`` SSE and the
   result is cached in memory (bounded, TTL) for retrieval.
2. ``GET /api/connectors/scan/{token}`` — fetch the discovered points.
3. ``POST /api/connectors/suggest`` — LLM mapping suggestions for a scan
   result (fail-closed validated; never written to configuration directly).

Scans never mutate configuration: the operator confirms mappings in the HMI
and saves through the existing PUT/POST asset endpoints.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from typing import Any

from fastapi import APIRouter, BackgroundTasks, Request
from loguru import logger
from pydantic import BaseModel, Field

from ..core.bus import KIND_TASK
from ..core.runlog import log_run_event
from ..ingest.discovery import (
    DEFAULT_MAX_POINTS,
    HARD_MAX_POINTS,
    scan_modbus,
    scan_mqtt,
    scan_opcua,
    scan_rest,
)
from ..llm.discovery_suggest import suggest_metric_mappings
from .schemas import fail, ok
from ..errors import OxError, _MSG, safe_error_params, safe_error_text

router = APIRouter(prefix="/api", tags=["discovery"])

_SCAN_CACHE_LIMIT = 32
_SCAN_TTL_S = 600.0
_SCAN_TIMEOUT_S = 120.0
_SUGGEST_MAX_POINTS = 5000


class ScanInput(BaseModel):
    kind: str
    url: str = ""
    topic: str = ""
    params: dict[str, Any] = Field(default_factory=dict)
    credential_id: str = ""
    max_points: int = DEFAULT_MAX_POINTS
    observe_s: float = 10.0
    modbus_ranges: list[dict[str, Any]] | None = None


class SuggestInput(BaseModel):
    token: str = ""
    intent: str = ""
    points: list[dict[str, Any]] | None = None


class _ScanStore:
    """Bounded TTL cache of scan results keyed by task token."""

    def __init__(self) -> None:
        self._entries: dict[str, tuple[float, dict[str, Any]]] = {}

    def put(self, token: str, payload: dict[str, Any]) -> None:
        self._prune()
        self._entries[token] = (time.monotonic(), payload)
        while len(self._entries) > _SCAN_CACHE_LIMIT:
            oldest = min(self._entries, key=lambda k: self._entries[k][0])
            del self._entries[oldest]

    def get(self, token: str) -> dict[str, Any] | None:
        self._prune()
        entry = self._entries.get(token)
        if entry is None:
            return None
        return entry[1]

    def _prune(self) -> None:
        now = time.monotonic()
        stale = [key for key, (stamp, _) in self._entries.items()
                 if now - stamp > _SCAN_TTL_S]
        for key in stale:
            del self._entries[key]


def _scan_store(state: Any) -> _ScanStore:
    store = getattr(state, "scan_results", None)
    if not isinstance(store, _ScanStore):
        store = _ScanStore()
        state.scan_results = store
    return store


async def _state(request: Request) -> Any:
    return request.app.state.edge


async def _publish_phase(state: Any, token: str, phase: str,
                         kind: str, **extra: Any) -> None:
    try:
        await state.bus.publish(
            KIND_TASK, "",
            payload={"token": token, "kind": kind, "phase": phase, **extra},
        )
    except Exception:  # noqa: BLE001 — progress is best-effort
        pass


async def _run_scan(state: Any, token: str, body: ScanInput) -> None:
    started = time.time()
    kind = body.kind
    try:
        credentials: dict[str, str] = {}
        if body.credential_id:
            credentials = state.credential_vault.get(body.credential_id) or {}
        await _publish_phase(state, token, "scanning", "scan")
        if kind == "opcua":
            points = await scan_opcua(
                body.url, body.params, credentials,
                max_points=body.max_points, timeout_s=_scan_timeout(body),
            )
        elif kind == "modbus":
            points = await scan_modbus(
                body.url, _modbus_unit_id(body), _modbus_ranges(body),
                timeout_s=_scan_timeout(body), max_points=body.max_points,
            )
        elif kind == "mqtt":
            points = await scan_mqtt(
                body.url, body.topic, body.observe_s, credentials,
                timeout_s=_scan_timeout(body), max_points=body.max_points,
                qos=_mqtt_qos(body),
            )
        elif kind == "rest":
            spec = _rest_scan_spec(body, credentials)
            points = await scan_rest(spec, max_points=body.max_points)
        else:
            raise OxError("disc_protocol_unsupported")
        payload = {
            "kind": kind,
            "points": [point.to_dict() for point in points],
            "found_n": len(points),
            "scanned_at": time.time(),
        }
        _scan_store(state).put(token, payload)
        await _publish_phase(
            state, token, "done", "scan", found_n=len(points))
        _audit(state, kind, "ok", started, found_n=len(points))
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 — surfaced to the task stream
        await _publish_phase(
            state, token, "failed", "scan",
            error=f"Scan failed: {safe_error_text(exc)}"[:300],
            code=exc.code if isinstance(exc, OxError) else "",
            error_params=safe_error_params(exc),
        )
        # The ledger keeps a stable code (plus the validated safe params) or
        # just the exception type name — never a raw provider message that
        # could embed URLs, credentials or response bodies.
        reason = exc.code if isinstance(exc, OxError) else type(exc).__name__
        params = safe_error_params(exc)
        if params:
            reason += " " + ",".join(f"{k}={v}" for k, v in sorted(params.items()))
        _audit(state, kind, "failed", started, reason=reason)


def _scan_timeout(body: ScanInput) -> float:
    value = body.params.get("timeout_s", 10)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise OxError("disc_scan_timeout_range")
    return float(value)


def _rest_scan_spec(body: ScanInput, credentials: dict[str, str]) -> Any:
    """Validate a discovery target with the same asset validator as test/save."""
    from ..config.model import SourceKind
    from .router_configuration import AssetInput, MetricInput, SourceInput, _validate_asset
    # Discovery profiles the response before a runnable mapping exists. Keep
    # validating every connection parameter, but never let an old or unfinished
    # manual mapping prevent the operator from replacing it with a fresh scan.
    params = dict(body.params)
    params.update({"response_path": "", "timestamp_field": "ts",
                   "field_map": {"probe": "value"}})
    source = SourceInput(kind=SourceKind.REST, url=body.url, credential_id=body.credential_id,
                         params=params)
    _, spec = _validate_asset(AssetInput(
        asset_id="scan-probe", name="REST discovery probe", sample_freq_s=1,
        window_s=60, enabled=False, metrics=[MetricInput(key="probe", min_samples=0)],
        source=source,
    ))
    from dataclasses import replace
    return replace(spec, credentials=credentials)


def _mqtt_qos(body: ScanInput) -> int:
    value = body.params.get("qos", 0)
    if isinstance(value, bool) or not isinstance(value, int) or value not in (0, 1, 2):
        raise OxError("cfg_source_qos")
    return value


def _modbus_unit_id(body: ScanInput) -> int:
    unit_id = body.params.get("unit_id", 1)
    if isinstance(unit_id, bool) or not isinstance(unit_id, int) \
            or not 0 <= unit_id <= 255:
        raise OxError("ingest_modbus_unit_id")
    return unit_id


def _modbus_ranges(body: ScanInput) -> list[dict[str, Any]]:
    if body.modbus_ranges is None:
        return [{"area": "holding_registers", "start": 0,
                 "count": 125}]
    return body.modbus_ranges


def _audit(state: Any, kind: str, outcome: str, started: float,
           *, found_n: int | None = None, reason: str = "") -> None:
    try:
        detail = ""
        if found_n is not None:
            detail = f"found={found_n}"
        log_run_event(
            state.store, "connectors", "scan", outcome, reason=reason,
            actor="hmi", elapsed_s=round(time.time() - started, 3),
            detail=detail, connector_kind=kind,
        )
    except Exception:  # noqa: BLE001 — audit is best-effort
        logger.warning("scan audit write failed for {k}", k=kind)


@router.post("/connectors/scan")
async def start_scan(request: Request, body: ScanInput,
                     background: BackgroundTasks) -> Any:
    state = await _state(request)
    if body.kind not in ("opcua", "modbus", "mqtt", "rest"):
        return fail(f"Protocol {body.kind} does not support scanning", status=400,
                code="disc_protocol_unsupported")
    if isinstance(body.max_points, bool) or body.max_points < 1 \
            or body.max_points > HARD_MAX_POINTS:
        return fail(f"Point limit must be between 1 and {HARD_MAX_POINTS}", status=400,
                code="disc_points_limit")
    if not body.url.strip():
        return fail("Target address is required", status=400,
                code="disc_target_required")
    if body.credential_id and not body.credential_id.strip():
        return fail("Credential ID is invalid", status=400,
                code="cfg_credential_id_format")
    token = uuid.uuid4().hex
    background.add_task(_run_scan, state, token, body)
    await state.bus.publish(
        KIND_TASK, "",
        payload={"token": token, "kind": "scan", "phase": "queued"},
    )
    return ok(data={"token": token, "queued": True})


@router.get("/connectors/scan/{token}")
async def get_scan(request: Request, token: str) -> Any:
    state = await _state(request)
    payload = _scan_store(state).get(token)
    if payload is None:
        return fail("Scan result not found or expired (10 minutes)", status=404,
                code="disc_scan_expired")
    return ok(data=payload)


@router.post("/connectors/suggest")
async def suggest(request: Request, body: SuggestInput) -> Any:
    state = await _state(request)
    intent = (body.intent or "").strip()
    if not intent:
        return fail(_MSG["disc_intent_required"], status=400,
                code="disc_intent_required")
    points: list[Any] | None = body.points
    kind = ""
    if body.token:
        scan = _scan_store(state).get(body.token)
        if scan is None:
            return fail("Scan result not found or expired; scan again", status=404,
                code="disc_scan_expired")
        kind = scan.get("kind", "")
        points = scan.get("points") or []
    if points is None:
        return fail("Provide a scan token or a point list", status=400,
                code="disc_points_required")
    if len(points) > _SUGGEST_MAX_POINTS:
        return fail(f"Point count exceeds the suggestion cap ({_SUGGEST_MAX_POINTS})", status=400,
                code="disc_points_limit")
    from ..config.model import ModelRole
    from ..llm.gateway import interactive_llm_scope
    # v0.8.4: an operator is waiting on this suggestion — interactive lane.
    with interactive_llm_scope():
        result = await suggest_metric_mappings(
            kind, points, intent, state.gateway, role=ModelRole.ROUTINE)
    return ok(data=result)

"""Asset and connector configuration APIs."""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import json
import math
import re
import time
from datetime import datetime, timedelta, UTC
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlparse

from fastapi import APIRouter, Request
from fastapi.responses import Response
from loguru import logger
from pydantic import BaseModel, Field

from ..config.loader import asset_from_dict
from ..config.model import AssetSpec, SourceKind, SourceSpec
from ..core.runlog import log_run_event
from ..ingest import create_source
from ..server.deps import AppState
from .schemas import asset_to_dict, fail, is_secret_name, ok, source_to_dict
from ..errors import OxError, _MSG, safe_error_params, safe_error_text

router = APIRouter(prefix="/api", tags=["configuration"])
_ASSET_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_METRIC_KEY = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]{0,63}$")
# kinds the asset form may enable today (REST needs credentials; others are
# validated in _validate_asset below)
_ENABLED_SOURCE_KINDS: tuple[SourceKind, ...] = (
    SourceKind.REST, SourceKind.MQTT,
    SourceKind.OPCUA, SourceKind.MODBUS,
)
_ALLOWED_HEADERS = {"authorization", "x-api-key"}


class MetricInput(BaseModel):
    key: str
    unit: str = ""
    description: str = ""
    norm_min: float | None = None
    norm_max: float | None = None
    warn_min: float | None = None
    warn_max: float | None = None
    crit_min: float | None = None
    crit_max: float | None = None
    persist: int = 1
    min_samples: int = 0


class SourceInput(BaseModel):
    kind: SourceKind
    url: str = ""
    topic: str = ""
    poll_interval_s: float = 1.0
    params: dict[str, Any] = Field(default_factory=dict)
    credential_id: str = ""


class AssetInput(BaseModel):
    asset_id: str
    name: str
    kind: str = "machine"
    description: str = ""
    sample_freq_s: float = 1.0
    window_s: int = 60
    downtime_windows: list[dict[str, Any]] = Field(default_factory=list)
    scenario_notes: list[str] = Field(default_factory=list)
    enabled: bool = True
    metrics: list[MetricInput]
    source: SourceInput


class CredentialInput(BaseModel):
    headers: dict[str, str] = Field(default_factory=dict)
    username: str | None = None
    password: str | None = None
    private_key_password: str | None = None


class TestConnectorInput(BaseModel):
    asset_id: str
    name: str = "connector test"
    kind: str = "machine"
    sample_freq_s: float = 1.0
    window_s: int = 60
    metrics: list[MetricInput]
    source: SourceInput


class DeleteInput(BaseModel):
    expected_revision: str


async def _state(request: Request) -> AppState:
    return request.app.state.edge


def _config_path(state: AppState) -> Path:
    path = state.config.defaults.get("_source_file")
    if not path or not Path(path).is_file():
        raise RuntimeError("configuration file is unavailable; editing is disabled")
    return Path(path)


def _read_raw(state: AppState) -> dict[str, Any]:
    try:
        raw = json.loads(_config_path(state).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"cannot read configuration: {exc}") from exc
    if not isinstance(raw, dict):
        raise RuntimeError("configuration root must be a JSON object")
    raw.setdefault("assets", [])
    raw.setdefault("sources", [])
    if not isinstance(raw["assets"], list) or not isinstance(raw["sources"], list):
        raise RuntimeError("configuration assets and sources must be arrays")
    return raw


def _write_raw(state: AppState, raw: dict[str, Any],
               asset: AssetSpec | None = None) -> None:
    path = _config_path(state)
    payload = json.dumps(raw, ensure_ascii=False, indent=2)
    state.store.persist_configuration(path, payload, asset)


def _source_record(source: SourceSpec) -> dict[str, Any]:
    return source_to_dict(source)


def _model_dict(model: BaseModel) -> dict[str, Any]:
    dump = getattr(model, "model_dump", None)
    if callable(dump):
        return dump()
    return model.dict()


def _asset_record(body: AssetInput) -> dict[str, Any]:
    return {
        "asset_id": body.asset_id,
        "name": body.name,
        "kind": body.kind,
        "description": body.description,
        "sample_freq_s": body.sample_freq_s,
        "window_s": body.window_s,
        "downtime_windows": body.downtime_windows,
        "scenario_notes": body.scenario_notes,
        "enabled": body.enabled,
        "metrics": [_model_dict(metric) for metric in body.metrics],
    }


def _validate_asset(body: AssetInput) -> tuple[AssetSpec, SourceSpec]:
    if not _ASSET_ID.fullmatch(body.asset_id):
        raise OxError("cfg_asset_id_invalid")
    if not body.name.strip():
        raise OxError("cfg_asset_name_required")
    if not math.isfinite(body.sample_freq_s) or body.sample_freq_s <= 0:
        raise OxError("cfg_sample_freq_s_invalid")
    if body.window_s < 1 or body.window_s > 86400:
        raise OxError("cfg_window_s_range")
    if not body.metrics:
        raise OxError("cfg_metric_required")
    keys: set[str] = set()
    for metric in body.metrics:
        if not _METRIC_KEY.fullmatch(metric.key):
            raise OxError("cfg_metric_key_invalid", key=metric.key)
        if metric.key in keys:
            raise OxError("cfg_metric_key_dup", key=metric.key)
        keys.add(metric.key)
        if metric.persist < 1 or metric.min_samples < 0:
            raise OxError("cfg_metric_sample_req", key=metric.key)
        values = [getattr(metric, name) for name in (
            "norm_min", "norm_max", "warn_min", "warn_max", "crit_min", "crit_max")]
        if any(value is not None and not math.isfinite(value) for value in values):
            raise OxError("cfg_metric_threshold_finite", metric=metric.key)
        if metric.warn_min is not None and metric.warn_max is not None \
                and metric.warn_min > metric.warn_max:
            raise OxError("cfg_metric_threshold_order", metric=metric.key, band="warn")
        if metric.crit_min is not None and metric.crit_max is not None \
                and metric.crit_min > metric.crit_max:
            raise OxError("cfg_metric_threshold_order", metric=metric.key, band="critical")
        # shared overlap predicate (same rules as the threshold PATCH): crit
        # must not intersect warn, and must not sit inside the norm band
        from .band_check import validate_band_overlap
        bands = {name: getattr(metric, name) for name in (
            "norm_min", "norm_max", "warn_min", "warn_max", "crit_min", "crit_max")}
        overlap_err = validate_band_overlap(bands, metric_key=metric.key)
        if overlap_err:
            if "normal band" in overlap_err:
                raise OxError("cfg_metric_norm_overlap", metric=metric.key)
            raise OxError("cfg_metric_band_overlap", metric=metric.key)

    source = body.source
    source_kind = source.kind
    if source_kind not in _ENABLED_SOURCE_KINDS:
        raise OxError("cfg_source_kind_not_enabled", kind=source_kind.value)
    if source.credential_id and not _ASSET_ID.fullmatch(source.credential_id):
        raise OxError("cfg_credential_id_format")
    if source.kind == SourceKind.REST:
        parsed = urlparse(source.url)
        if len(source.url) > 2048 or parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise OxError("cfg_rest_url_invalid")
        try:
            port = parsed.port
        except ValueError as exc:
            raise OxError("cfg_source_url_port") from exc
        if port is not None and not 1 <= port <= 65535:
            raise OxError("cfg_source_url_port")
        if parsed.username or parsed.password or parsed.fragment:
            raise OxError("cfg_rest_url_parts")
        if parsed.hostname.lower() == "metadata.google.internal":
            raise OxError("cfg_source_metadata")
        try:
            address = ipaddress.ip_address(parsed.hostname)
        except ValueError:
            address = None
        if address and (address.is_link_local or address.is_unspecified or address.is_multicast):
            raise OxError("cfg_source_link_local")
        if any(is_secret_name(key) for key, _ in parse_qsl(parsed.query)):
            raise OxError("cfg_rest_url_credentials")
        allowed_params = {
            "timeout_s", "start_param", "end_param", "timestamp_field",
            "response_path", "field_map",
        }
        unknown_params = set(source.params) - allowed_params
        if unknown_params:
            raise OxError("cfg_source_unsupported_params_named", kind="REST", params=', '.join(sorted(unknown_params)))
        # M-3 (0.8.8): no poll_interval_s validation here — REST pulls one
        # window per scheduler tick and never polls. Its cadence is
        # monitor_interval_s. The field is only meaningful for the
        # PollingSource kinds (opcua/modbus).
        if not str(source.params.get("start_param", "start")).strip() \
                or not str(source.params.get("end_param", "end")).strip() \
                or source.params.get("start_param", "start") == source.params.get("end_param", "end"):
            raise OxError("cfg_rest_start_end")
        field_map = source.params.get("field_map", {})
        if not isinstance(field_map, dict):
            raise OxError("cfg_field_map_object", kind="REST")
        unknown_metrics = set(field_map) - keys
        if unknown_metrics:
            raise OxError("cfg_field_map_unknown_metrics", kind="REST", params=', '.join(sorted(unknown_metrics)))
        if any(not isinstance(value, str) or not value.strip() for value in field_map.values()):
            raise OxError("cfg_field_map_empty_field", kind="REST")
        timestamp_field = source.params.get("timestamp_field", "ts")
        response_path = source.params.get("response_path", "")
        if not isinstance(timestamp_field, str) or not timestamp_field.strip() \
                or not isinstance(response_path, str):
            raise OxError("cfg_rest_paths_invalid")
        if any(any(not part for part in value.split("."))
               for value in (timestamp_field, *field_map.values())) \
                or response_path and any(not part for part in response_path.split(".")):
            raise OxError("cfg_rest_paths_empty_segment")
        if source.credential_id and not _ASSET_ID.fullmatch(source.credential_id):
            raise OxError("cfg_credential_id_format")
        timeout_s = source.params.get("timeout_s", 10)
        if isinstance(timeout_s, bool) or not isinstance(timeout_s, (int, float)) \
                or not math.isfinite(timeout_s) or not 1 <= timeout_s <= 30:
            raise OxError("cfg_source_timeout_range")
    elif source.kind == SourceKind.MQTT:
        parsed = urlparse(source.url)
        if len(source.url) > 2048 or parsed.scheme not in ("mqtt", "mqtts") or not parsed.hostname:
            raise OxError("ingest_mqtt_url_invalid")
        try:
            port = parsed.port
        except ValueError as exc:
            raise OxError("ingest_mqtt_url_port") from exc
        if port is not None and not 1 <= port <= 65535:
            raise OxError("ingest_mqtt_url_port")
        if parsed.username or parsed.password or parsed.path not in ("", "/") \
                or parsed.query or parsed.fragment:
            raise OxError("ingest_mqtt_url_parts")
        topic = source.topic.strip()
        if not topic or len(topic.encode("utf-8")) > 65535 or "\x00" in topic:
            raise OxError("cfg_mqtt_topic_invalid")
        levels = topic.split("/")
        if any(("#" in level and level != "#") or ("+" in level and level != "+")
               for level in levels) or any(
                   level == "#" for level in levels[:-1]
               ):
            raise OxError("cfg_mqtt_topic_wildcard")
        # M-3 (0.8.8): no poll_interval_s validation — MQTT buffers a live
        # subscription and never polls; its cadence is monitor_interval_s.
        allowed_params = {
            "timeout_s", "qos", "timestamp_field", "response_path", "field_map",
        }
        unknown_params = set(source.params) - allowed_params
        if unknown_params:
            raise OxError("cfg_source_unsupported_params_named", kind="MQTT", params=', '.join(sorted(unknown_params)))
        timeout_s = source.params.get("timeout_s", 10)
        if isinstance(timeout_s, bool) or not isinstance(timeout_s, (int, float)) \
                or not math.isfinite(timeout_s) or not 1 <= timeout_s <= 30:
            raise OxError("cfg_source_timeout_range")
        qos = source.params.get("qos", 0)
        if isinstance(qos, bool) or not isinstance(qos, int) or qos not in (0, 1, 2):
            raise OxError("cfg_source_qos")
        timestamp_field = source.params.get("timestamp_field", "ts")
        response_path = source.params.get("response_path", "")
        if not isinstance(timestamp_field, str) or not timestamp_field.strip() \
                or not isinstance(response_path, str):
            raise OxError("cfg_mqtt_paths_invalid")
        if any(not part for part in timestamp_field.split(".")) \
                or (response_path and any(not part for part in response_path.split("."))):
            raise OxError("cfg_mqtt_paths_empty_segment")
        field_map = source.params.get("field_map", {})
        if not isinstance(field_map, dict):
            raise OxError("cfg_field_map_object", kind="MQTT")
        unknown_metrics = set(field_map) - keys
        if unknown_metrics:
            raise OxError("cfg_field_map_unknown_metrics", kind="MQTT", params=', '.join(sorted(unknown_metrics)))
        if any(not isinstance(value, str) or not value.strip() for value in field_map.values()):
            raise OxError("cfg_field_map_empty_field", kind="MQTT")
        if any(any(not part for part in value.split(".")) for value in field_map.values()):
            raise OxError("cfg_mqtt_field_path_empty_segment")
        if source.credential_id and not _ASSET_ID.fullmatch(source.credential_id):
            raise OxError("cfg_credential_id_format")
    elif source.kind == SourceKind.OPCUA:
        parsed = urlparse(source.url)
        if len(source.url) > 2048 or parsed.scheme != "opc.tcp" or not parsed.hostname:
            raise OxError("ingest_opcua_url_invalid")
        try:
            port = parsed.port
        except ValueError as exc:
            raise OxError("ingest_opcua_url_port") from exc
        if port is not None and not 1 <= port <= 65535:
            raise OxError("ingest_opcua_url_port")
        if parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise OxError("ingest_opcua_url_parts")
        if parsed.hostname.lower() == "metadata.google.internal":
            raise OxError("ingest_opcua_metadata")
        try:
            address = ipaddress.ip_address(parsed.hostname)
        except ValueError:
            address = None
        if address and (
            address.is_link_local or address.is_unspecified or address.is_multicast
        ):
            raise OxError("ingest_opcua_link_local")
        if source.poll_interval_s < 0.1 or source.poll_interval_s > 3600 \
                or not math.isfinite(source.poll_interval_s):
            raise OxError("ingest_opcua_poll_interval")
        allowed_params = {
            "timeout_s", "node_map", "security_mode", "client_certificate",
            "client_private_key", "server_certificate",
        }
        unknown_params = set(source.params) - allowed_params
        if unknown_params:
            raise OxError("cfg_source_unsupported_params_named", kind="OPC UA", params=', '.join(sorted(unknown_params)))
        timeout_s = source.params.get("timeout_s", 10)
        if isinstance(timeout_s, bool) or not isinstance(timeout_s, (int, float)) \
                or not math.isfinite(timeout_s) or not 1 <= timeout_s <= 30:
            raise OxError("ingest_opcua_timeout_range")
        node_map = source.params.get("node_map")
        if not isinstance(node_map, dict) or set(node_map) != keys:
            raise OxError("cfg_source_node_map")
        if any(not isinstance(node_id, str) or not node_id.strip() for node_id in node_map.values()):
            raise OxError("cfg_opcua_nodeid_empty")
        security_mode = source.params.get("security_mode", "none")
        if not isinstance(security_mode, str) \
                or security_mode not in {"none", "sign", "sign_and_encrypt"}:
            raise OxError("ingest_opcua_security_mode")
        certificate_fields = (
            source.params.get("client_certificate", ""),
            source.params.get("client_private_key", ""),
            source.params.get("server_certificate", ""),
        )
        if security_mode == "none" and any(certificate_fields):
            raise OxError("ingest_opcua_no_security_certs")
        if security_mode != "none" and not all(
            isinstance(path, str) and path.strip() for path in certificate_fields
        ):
            raise OxError("ingest_opcua_secure_needs_certs")
        if source.credential_id and not _ASSET_ID.fullmatch(source.credential_id):
            raise OxError("cfg_credential_id_format")
    elif source.kind == SourceKind.MODBUS:
        if source.credential_id:
            raise OxError("ingest_modbus_no_creds")
        register_map = source.params.get("register_map")
        if not isinstance(register_map, dict) or set(register_map) != keys:
            raise OxError("cfg_source_register_map")
        # mirror ModbusSource's opt-in watchdog range so a bad value is
        # rejected at save time, not at the next scheduler tick
        frozen_after_s = source.params.get("frozen_after_s", 0)
        if isinstance(frozen_after_s, bool) or not isinstance(frozen_after_s, (int, float)) \
                or not math.isfinite(frozen_after_s) \
                or (frozen_after_s != 0 and not 1 <= frozen_after_s <= 3600):
            raise OxError("modbus_frozen_after_range")
    asset = asset_from_dict(_asset_record(body))
    spec = SourceSpec(
        kind=source.kind,
        asset_id=body.asset_id,
        params=source.params,
        url=source.url,
        topic=source.topic,
        poll_interval_s=source.poll_interval_s,
        credential_id=source.credential_id,
    )
    return asset, spec


def _revision(asset: dict[str, Any], source: dict[str, Any] | None) -> str:
    raw = json.dumps({"asset": asset, "source": source}, sort_keys=True,
                     ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _audit_configuration_change(
    state: AppState, asset_id: str, reason: str,
) -> str | None:
    try:
        log_run_event(
            state.store, asset_id, "asset_config", "ok", actor="hmi", reason=reason,
        )
    except OSError as exc:
        logger.error("configuration audit write failed for {a}: {e}", a=asset_id, e=exc)
        return _MSG["cfg_audit_write_failed"]
    return None


def _find_pair(state: AppState, asset_id: str) -> tuple[AssetSpec | None, SourceSpec | None]:
    asset = state.config.asset(asset_id)
    source = next((s for s in state.config.sources if s.asset_id == asset_id), None)
    return asset, source


@router.get("/configuration")
async def configuration(request: Request) -> Any:
    state = await _state(request)
    assets = []
    for asset in state.config.assets:
        source = next((s for s in state.config.sources if s.asset_id == asset.asset_id), None)
        assets.append({
            **asset_to_dict(asset),
            "source": source_to_dict(source, redact_secrets=True) if source else None,
            "credential_configured": bool(source and source.credential_id),
        })
    return ok(data={
        "assets": assets,
        "credential_store_available": state.credential_vault.available,
        "protocols": {
            "rest": "ready",
            "mqtt": "ready", "opcua": "ready", "modbus": "ready",
        },
    })


@router.put("/connector-credentials/{credential_id}")
async def put_credentials(request: Request, credential_id: str, body: CredentialInput) -> Any:
    state = await _state(request)
    if not _ASSET_ID.fullmatch(credential_id):
        return fail(_MSG["cfg_credential_id_format"], status=400,
                    code="cfg_credential_id_format")
    cleaned: dict[str, str] = {}
    if body.headers and (
        body.username is not None or body.password is not None
        or body.private_key_password is not None
    ):
        return fail("REST header credentials and protocol username/password cannot be submitted together", status=400,
                    code="cred_mixed_forms")
    if body.headers:
        for name, value in body.headers.items():
            key = name.lower().strip()
            if key not in _ALLOWED_HEADERS:
                return fail(f"Unsupported auth header: {name}", status=400,
                        code="cred_header_unsupported")
            if not value or len(value) > 4096 or "\r" in value or "\n" in value:
                return fail("Auth value must not be empty, contain line breaks, or exceed 4096 characters", status=400,
                    code="cred_value_invalid")
            cleaned[key] = value
    elif body.username is not None or body.password is not None \
            or body.private_key_password is not None:
        if (body.username is None) != (body.password is None):
            return fail("MQTT/OPC UA username and password must be provided together", status=400,
                    code="cred_pair_required")
        if body.username is not None and (not body.username or not body.password):
            return fail("Username and password must not be empty", status=400,
                    code="cred_pair_required")
        if body.private_key_password is not None and not body.private_key_password:
            return fail("Private-key passphrase must not be empty", status=400,
                    code="cred_value_invalid")
        values = [
            value for value in (body.username, body.password, body.private_key_password)
            if value is not None
        ]
        if not values:
            return fail("Provide at least one protocol credential", status=400,
                    code="cred_value_invalid")
        if any(len(value) > 4096 or "\r" in value or "\n" in value for value in values):
            return fail("Auth value must not contain line breaks or exceed 4096 characters", status=400,
                    code="cred_value_invalid")
        if body.username is not None and body.password is not None:
            cleaned = {"username": body.username, "password": body.password}
        if body.private_key_password is not None:
            cleaned["private_key_password"] = body.private_key_password
    else:
        return fail("Provide REST auth headers, MQTT/OPC UA username/password, or a private-key passphrase", status=400,
                    code="cred_empty")
    async with state.configuration_lock:
        if any(source.credential_id == credential_id for source in state.config.sources):
            return fail(_MSG["cfg_credential_id_bound"], status=409,
                        code="cfg_credential_id_bound")
        try:
            state.credential_vault.put(credential_id, cleaned)
        except (RuntimeError, ValueError, OSError) as exc:
            return fail(str(exc), status=400, code=getattr(exc, "code", None))
    return ok(data={"credential_id": credential_id, "configured": True})


@router.delete("/connector-credentials/{credential_id}")
async def delete_credentials(request: Request, credential_id: str) -> Any:
    state = await _state(request)
    if not _ASSET_ID.fullmatch(credential_id):
        return fail(_MSG["cfg_credential_id_format"], status=400,
                    code="cfg_credential_id_format")
    async with state.configuration_lock:
        if any(source.credential_id == credential_id for source in state.config.sources):
            return fail("Credential is still referenced by an asset; it cannot be deleted", status=409,
                    code="cred_in_use")
        try:
            state.credential_vault.delete(credential_id)
        except (RuntimeError, ValueError, OSError) as exc:
            return fail(str(exc), status=400, code=getattr(exc, "code", None))
    return ok(data={"deleted": True})


@router.post("/connectors/test")
async def test_connector(request: Request, body: TestConnectorInput) -> Any:
    state = await _state(request)
    if body.window_s < 5 or body.window_s > 300:
        return fail("Test window must be between 5 and 300 seconds", status=400,
                    code="cfg_test_window")
    if body.source.kind not in (
        SourceKind.REST, SourceKind.MQTT,
        SourceKind.OPCUA, SourceKind.MODBUS,
    ):
        return fail("This protocol is not wired up yet", status=400,
                    code="cfg_source_kind")
    try:
        test_asset = AssetInput(
            asset_id=body.asset_id, name=body.name, kind=body.kind,
            sample_freq_s=body.sample_freq_s, window_s=body.window_s,
            metrics=body.metrics, source=body.source,
        )
        asset, spec = _validate_asset(test_asset)
        credentials = state.credential_vault.get(spec.credential_id) if spec.credential_id else {}
        src = create_source(spec, credentials=credentials)
    except (KeyError, RuntimeError, TypeError, ValueError, NotImplementedError) as exc:
        return fail(str(exc), status=400, code=getattr(exc, "code", None))

    checks: list[dict[str, Any]] = []
    total_samples = 0
    issues: list[str] = []
    preview_samples: list[dict[str, Any]] = []
    latest_timestamp: datetime | None = None
    metric_sample_counts = {metric.key: 0 for metric in asset.metrics}
    now = datetime.now(UTC)
    try:
        realtime_source = spec.kind in (
            SourceKind.MQTT, SourceKind.OPCUA, SourceKind.MODBUS,
        )
        run_count = 1 if realtime_source else 3
        test_timeout = min(float(spec.params.get("timeout_s", 10)), 30)
        # Let the source's own deadline classify the failure before the outer
        # guard cancels it; the guard still bounds a stalled connector.
        test_timeout += 0.25
        realtime_deadline = asyncio.get_running_loop().time() + min(
            max(asset.sample_freq_s * 2, 3), 30,
        )
        for index in range(run_count):
            if realtime_source:
                samples: list = []
                while not samples:
                    end = datetime.now(UTC) + timedelta(seconds=1)
                    start = end - timedelta(seconds=body.window_s)
                    try:
                        samples = await asyncio.wait_for(
                            src.pull(start, end),
                            timeout=test_timeout,
                        )
                    except Exception as exc:
                        # Outer guard won the race with the source's own
                        # deadline: keep the same actionable timeout code.
                        if isinstance(exc, TimeoutError):
                            exc = OxError(f"disc_{spec.kind.value}_timeout")
                        code = exc.code if isinstance(exc, OxError) else ""
                        error = safe_error_text(exc)
                        issues.append(error if code else f"Run {index + 1} failed")
                        checks.append({
                            "run": index + 1, "ok": False, "error": error,
                            "code": code, "error_params": safe_error_params(exc),
                            **({} if code else {
                                "issue_code": "test_run_failed",
                                "issue_params": {"run": index + 1},
                            }),
                        })
                        break
                    if samples or asyncio.get_running_loop().time() >= realtime_deadline:
                        break
                    await asyncio.sleep(0.2)
                if not samples:
                    if not checks or checks[-1]["run"] != index + 1:
                        no_data = OxError(f"disc_{spec.kind.value}_no_data")
                        issues.append(str(no_data))
                        checks.append({
                            "run": index + 1, "ok": False,
                            "error": str(no_data), "code": no_data.code,
                            "error_params": {},
                        })
                    continue
            else:
                end = now - timedelta(seconds=body.window_s * (2 - index))
                start = end - timedelta(seconds=body.window_s)
                try:
                    samples = await asyncio.wait_for(
                        src.pull(start, end),
                        timeout=test_timeout,
                    )
                except Exception as exc:
                    # The outer test deadline can win the race with the REST
                    # source's own timeout; preserve the same actionable code.
                    if isinstance(exc, TimeoutError):
                        exc = OxError(f"disc_{spec.kind.value}_timeout")
                    code = exc.code if isinstance(exc, OxError) else ""
                    error = safe_error_text(exc)
                    issues.append(error if code else f"Run {index + 1} failed")
                    checks.append({
                        "run": index + 1, "ok": False, "error": error,
                        "code": code, "error_params": safe_error_params(exc),
                        **({} if code else {
                            "issue_code": "test_run_failed",
                            "issue_params": {"run": index + 1},
                        }),
                    })
                    continue
            total_samples += len(samples)
            preview_samples = [
                {key: row[key] for key in ("ts", *metric_sample_counts) if key in row}
                for row in samples[-5:]
            ]
            run_issues: list[str] = []
            # stable codes + safe interpolation values ride alongside the
            # English text (same index) so the HMI localizes deterministically;
            # old clients keep reading the plain issues list
            run_issue_codes: list[str] = []
            run_issue_params: list[dict[str, Any]] = []

            def _issue(text: str, issue_code: str,
                       _texts: list[str] = run_issues,
                       _codes: list[str] = run_issue_codes,
                       _params: list[dict[str, Any]] = run_issue_params,
                       **params: Any) -> None:
                _texts.append(text)
                _codes.append(issue_code)
                _params.append(params)

            parsed_times: list[datetime] = []
            metric_counts = {metric.key: 0 for metric in asset.metrics}
            expected_samples = (
                1 if realtime_source
                else max(1, math.ceil(body.window_s / asset.sample_freq_s))
            )
            sample_coverage = len(samples) / expected_samples
            if sample_coverage < state.config.coverage_threshold:
                _issue(
                    f"Run {index + 1} coverage below threshold: "
                    f"{sample_coverage:.0%}/{state.config.coverage_threshold:.0%}",
                    "test_run_coverage", run=index + 1,
                    coverage=f"{sample_coverage:.0%}",
                    threshold=f"{state.config.coverage_threshold:.0%}")
            for row in samples:
                stamp = row.get("ts")
                try:
                    parsed = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
                    if parsed.tzinfo is None:
                        parsed = parsed.replace(tzinfo=UTC)
                    parsed_times.append(parsed.astimezone(UTC))
                except (TypeError, ValueError):
                    _issue("Timestamp missing or invalid", "test_ts_invalid")
                    continue
                if parsed < start or parsed >= end:
                    _issue("Sample timestamp outside the requested window",
                           "test_ts_outside_window")
                if latest_timestamp is None or parsed > latest_timestamp:
                    latest_timestamp = parsed
                for metric in asset.metrics:
                    value = row.get(metric.key)
                    if value is None:
                        continue
                    if (
                        isinstance(value, bool) or not isinstance(value, (int, float))
                        or not math.isfinite(value)
                    ):
                        run_issues.append(f"Metric {metric.key} has a non-numeric value")
                        run_issue_codes.append("test_metric_non_numeric")
                        run_issue_params.append({"metric": metric.key})
                    else:
                        metric_counts[metric.key] += 1
                        metric_sample_counts[metric.key] += 1
            if not samples:
                _issue("No samples in the collection window", "test_no_samples")
            if parsed_times and parsed_times != sorted(parsed_times):
                _issue("Sample timestamps out of order", "test_ts_out_of_order")
            if len(set(parsed_times)) != len(parsed_times):
                _issue("Duplicate sample timestamps", "test_ts_duplicate")
            for metric in asset.metrics:
                required = metric.min_samples
                if metric_counts[metric.key] < required:
                    _issue(
                        f"Metric {metric.key} has too few valid samples: {metric_counts[metric.key]}/{required}",
                        "test_metric_few_samples", metric=metric.key,
                        count=metric_counts[metric.key], required=required)
                metric_coverage = metric_counts[metric.key] / expected_samples
                if metric_coverage < state.config.coverage_threshold:
                    _issue(
                        f"Metric {metric.key} coverage below threshold: "
                        f"{metric_coverage:.0%}/{state.config.coverage_threshold:.0%}",
                        "test_metric_coverage", metric=metric.key,
                        coverage=f"{metric_coverage:.0%}",
                        threshold=f"{state.config.coverage_threshold:.0%}")
            issues.extend(run_issues)
            checks.append({
                "run": index + 1,
                "ok": not run_issues,
                "sample_count": len(samples),
                "coverage": round(sample_coverage, 3),
                "metric_coverage": {
                    metric.key: round(metric_counts[metric.key] / expected_samples, 3)
                    for metric in asset.metrics
                },
                "issues": run_issues,
                "issue_codes": run_issue_codes,
                "issue_params": run_issue_params,
            })
    finally:
        await src.aclose()

    now = datetime.now(UTC)
    # summary-level diagnostics keep the same text+code+params pairing
    issue_codes: dict[str, str] = {}
    issue_params: dict[str, dict[str, Any]] = {}
    for check in checks:
        # success checks carry parallel arrays; uncoded failure checks carry a
        # single issue_code/issue_params pair instead
        if "issues" in check:
            for text, issue_code, params in zip(
                    check.get("issues", []), check.get("issue_codes", []),
                    check.get("issue_params", []), strict=True):
                issue_codes.setdefault(text, issue_code)
                issue_params.setdefault(text, params)
        if check.get("issue_code"):
            issue_codes.setdefault(check["error"], check["issue_code"])
            issue_params.setdefault(check["error"], check.get("issue_params", {}))
    if latest_timestamp is not None:
        age_s = (now - latest_timestamp).total_seconds()
        if age_s > state.config.data_freshness_s:
            stale = f"Latest sample is stale: {int(age_s)} s old"
            issues.append(stale)
            issue_codes[stale] = "test_stale"
            issue_params[stale] = {"age_s": int(age_s)}
    for metric in asset.metrics:
        if metric_sample_counts[metric.key] == 0:
            no_values = f"Metric {metric.key} received no valid values"
            issues.append(no_values)
            issue_codes[no_values] = "test_metric_no_values"
            issue_params[no_values] = {"metric": metric.key}
    unique_issues = list(dict.fromkeys(issues))
    return ok(data={
        "ok": not issues and total_samples > 0,
        "runs": checks,
        "total_samples": total_samples,
        "issues": unique_issues,
        "issue_codes": [issue_codes.get(text, "") for text in unique_issues],
        "issue_params": [issue_params.get(text, {}) for text in unique_issues],
        "sample_preview": preview_samples,
    })


@router.post("/assets")
async def create_asset(request: Request, body: AssetInput) -> Any:
    state = await _state(request)
    try:
        asset, source = _validate_asset(body)
    except ValueError as exc:
        return fail(str(exc), status=400, code=getattr(exc, "code", None))
    async with state.configuration_lock:
        if state.config.asset(asset.asset_id):
            return fail("Asset ID already exists", status=409,
                    code="cfg_asset_exists")
        try:
            prepared = state.supervisor.prepare_source(source)
            if not asset.enabled:
                await prepared.aclose()
            raw = _read_raw(state)
            raw["assets"].append(_asset_record(body))
            raw["sources"] = [s for s in raw["sources"] if s.get("asset_id") != asset.asset_id]
            raw["sources"].append(_source_record(source))
            _write_raw(state, raw, asset)
        except (OSError, RuntimeError, ValueError, KeyError, TypeError, NotImplementedError) as exc:
            return fail(str(exc), status=400, code=getattr(exc, "code", None))
        state.config.assets.append(asset)
        state.config.sources = [s for s in state.config.sources if s.asset_id != asset.asset_id]
        state.config.sources.append(source)
        warnings: list[str] = []
        if asset.enabled:
            warning = await state.supervisor.install_source(asset.asset_id, prepared)
            if warning:
                warnings.append(warning)
        audit_warning = _audit_configuration_change(state, asset.asset_id, "asset created")
        if audit_warning:
            warnings.append(audit_warning)
    return ok(data={"asset_id": asset.asset_id, "warnings": warnings})


@router.put("/assets/{asset_id}/configuration")
async def update_asset(request: Request, asset_id: str, body: AssetInput) -> Any:
    state = await _state(request)
    if asset_id != body.asset_id:
        return fail("URL asset ID does not match the configuration body", status=400,
                    code="cfg_asset_id_mismatch")
    try:
        asset, source = _validate_asset(body)
    except ValueError as exc:
        return fail(str(exc), status=400, code=getattr(exc, "code", None))
    async with state.configuration_lock:
        old_asset, old_source = _find_pair(state, asset_id)
        if old_asset is None:
            return fail(_MSG["cfg_unknown_asset"], status=404,
                    code="cfg_unknown_asset")
        try:
            prepared = state.supervisor.prepare_source(source)
            if not asset.enabled:
                await prepared.aclose()
            raw = _read_raw(state)
            raw["assets"] = [
                _asset_record(body) if item.get("asset_id") == asset_id else item
                for item in raw["assets"]
            ]
            raw["sources"] = [s for s in raw["sources"] if s.get("asset_id") != asset_id]
            raw["sources"].append(_source_record(source))
            _write_raw(state, raw, asset)
        except (OSError, RuntimeError, ValueError, KeyError, TypeError, NotImplementedError) as exc:
            return fail(str(exc), status=400, code=getattr(exc, "code", None))
        index = state.config.assets.index(old_asset)
        state.config.assets[index] = asset
        state.config.sources = [s for s in state.config.sources if s.asset_id != asset_id]
        state.config.sources.append(source)
        warnings: list[str] = []
        if asset.enabled:
            warning = await state.supervisor.install_source(asset_id, prepared)
            if warning:
                warnings.append(warning)
        else:
            warning = await state.supervisor.remove_source(asset_id)
            if warning:
                warnings.append(warning)
        if old_source and old_source.credential_id \
                and old_source.credential_id != source.credential_id \
                and not any(s.credential_id == old_source.credential_id for s in state.config.sources):
            try:
                state.credential_vault.delete(old_source.credential_id)
            except (RuntimeError, ValueError, OSError) as exc:
                logger.warning("orphaned connector credential could not be removed: {e}", e=exc)
                warnings.append("Previous credential could not be cleaned up; an administrator should check the vault")
        audit_warning = _audit_configuration_change(state, asset_id, "asset updated")
        if audit_warning:
            warnings.append(audit_warning)
    return ok(data={"asset_id": asset_id, "warnings": warnings})


@router.get("/assets/{asset_id}/backup.json")
async def download_asset_backup(request: Request, asset_id: str) -> Any:
    state = await _state(request)
    asset, source = _find_pair(state, asset_id)
    if asset is None:
        return fail(_MSG["cfg_unknown_asset"], status=404,
                    code="cfg_unknown_asset")
    asset_record = asset_to_dict(asset)
    source_record = _source_record(source) if source else None
    revision = _revision(asset_record, source_record)
    backup_source = (
        source_to_dict(source, redact_secrets=True, include_credential_id=False)
        if source else None
    )
    payload = {
        "format": "oxpecker-asset-backup",
        "version": 1,
        "config_revision": revision,
        "asset": asset_record,
        "source": backup_source,
        "credentials_included": False,
    }
    return Response(
        content=json.dumps(payload, ensure_ascii=False, indent=2),
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="{asset_id}-backup.json"'},
    )


@router.get("/workspace/knowledge.json")
async def download_workspace_knowledge(request: Request) -> Any:
    """W3: export the learned knowledge of EVERY configured asset.

    Knowledge only (MEMORY/claims/conflicts/feedback/learn_state/ASSET.md) —
    no credentials, no config, no regenerable snapshots. This is the file an
    operator carries to replacement hardware.
    """
    state = await _state(request)
    from ..core.knowledge_backup import export_workspace
    started = time.time()
    payload = await asyncio.to_thread(
        export_workspace, state.store,
        [a.asset_id for a in state.config.assets])
    log_run_event(state.store, "_system", "knowledge_export", "ok",
                  actor="hmi", reason=f"assets={len(payload['assets'])}",
                  elapsed_s=round(time.time() - started, 3))
    return Response(
        content=json.dumps(payload, ensure_ascii=False, indent=2),
        media_type="application/json",
        headers={"Content-Disposition":
                 'attachment; filename="oxpecker-knowledge.json"'},
    )


class KnowledgeRestoreInput(BaseModel):
    # the exported bundle itself (plain JSON) + the restore mode
    bundle: dict
    mode: str = Field(default="replace", pattern="^(replace|merge)$")
    operator: str = Field(default="", max_length=64)


@router.post("/workspace/knowledge/restore")
async def restore_workspace_knowledge(request: Request, body: KnowledgeRestoreInput) -> Any:
    """W3: restore learned knowledge from an exported bundle.

    replace = disaster recovery / version rollback (bundle wins);
    merge = keep current knowledge, append unseen feedback rows only.
    Whole-bundle validation runs BEFORE the first write.
    """
    state = await _state(request)
    from ..core.knowledge_backup import restore_workspace
    from .router_runlog import _actor
    started = time.time()
    async with state.configuration_lock:
        try:
            result = await asyncio.to_thread(
                restore_workspace, state.store, body.bundle,
                [a.asset_id for a in state.config.assets], mode=body.mode)
        except OxError as exc:
            return fail(str(exc), status=400, code=exc.code)
        except (OSError, ValueError, TypeError) as exc:
            return fail(str(exc), status=400, code="knowledge_body_invalid")
        log_run_event(state.store, "_system", "knowledge_restore", "ok",
                      actor=_actor(body.operator),
                      reason=f"mode={body.mode} assets={len(result['restored'])}",
                      elapsed_s=round(time.time() - started, 3))
    return ok(data=result)


@router.delete("/assets/{asset_id}/configuration")
async def delete_asset(request: Request, asset_id: str, body: DeleteInput) -> Any:
    state = await _state(request)
    async with state.configuration_lock:
        asset, source = _find_pair(state, asset_id)
        if asset is None:
            return fail(_MSG["cfg_unknown_asset"], status=404,
                    code="cfg_unknown_asset")
        asset_record = asset_to_dict(asset)
        source_record = _source_record(source) if source else None
        if body.expected_revision != _revision(asset_record, source_record):
            return fail(_MSG["cfg_config_changed"], status=409,
                        code="cfg_config_changed")
        try:
            raw = _read_raw(state)
            raw["assets"] = [a for a in raw["assets"] if a.get("asset_id") != asset_id]
            raw["sources"] = [s for s in raw["sources"] if s.get("asset_id") != asset_id]
            _write_raw(state, raw)
        except (OSError, RuntimeError, ValueError) as exc:
            return fail(str(exc), status=400, code=getattr(exc, "code", None))
        state.config.assets = [a for a in state.config.assets if a.asset_id != asset_id]
        state.config.sources = [s for s in state.config.sources if s.asset_id != asset_id]
        warnings: list[str] = []
        warning = await state.supervisor.remove_source(asset_id)
        if warning:
            warnings.append(warning)
        if source and source.credential_id \
                and not any(s.credential_id == source.credential_id for s in state.config.sources):
            try:
                state.credential_vault.delete(source.credential_id)
            except (RuntimeError, ValueError, OSError) as exc:
                logger.warning("orphaned connector credential could not be removed: {e}", e=exc)
                warnings.append("Credential could not be cleaned up; an administrator should check the vault")
        audit_warning = _audit_configuration_change(
            state, asset_id, "asset removed; history retained",
        )
        if audit_warning:
            warnings.append(audit_warning)
    return ok(data={"asset_id": asset_id, "history_preserved": True, "warnings": warnings})

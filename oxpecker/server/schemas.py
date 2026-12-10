"""Shared response schemas + helpers for the HMI API.

The backend returns a uniform envelope ``{ok: bool, data: ...|None, error: str|None}``
so the frontend can reason about success/failure without inspecting HTTP codes for
every endpoint. Writes (run/report/learn/ask) that are refused by the freshness
gate still return HTTP 200 with ``ok=false`` and a human-readable ``error`` — that
is a *deterministic refusal*, not a server fault, and the UI renders it as
"no fresh snapshot, refused to answer/report" rather than an exception.
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from fastapi.responses import JSONResponse

from ..config.model import SourceKind


def envelope(ok: bool, data: Any = None, error: str | None = None,
             status: int = 200, code: str | None = None) -> JSONResponse:
    # `code` is a stable machine identifier (see oxpecker/errors.py) the HMI
    # uses for localization; it appears ONLY when set so old clients and
    # success responses keep the exact envelope shape.
    body: dict[str, Any] = {"ok": ok, "data": data, "error": error}
    if code:
        body["code"] = code
    return JSONResponse(body, status_code=status)


def ok(data: Any = None) -> JSONResponse:
    return envelope(True, data=data)


def fail(error: str, status: int = 200, data: Any = None,
         code: str | None = None) -> JSONResponse:
    return envelope(False, data=data, error=error, status=status, code=code)


def metric_to_dict(m: Any) -> dict[str, Any]:
    """MetricSpec → JSON-friendly dict (norm/warn/crit bands + persist + min_samples)."""
    return {
        "key": m.key,
        "unit": m.unit,
        "description": m.description,
        "norm_min": m.norm_min,
        "norm_max": m.norm_max,
        "warn_min": m.warn_min,
        "warn_max": m.warn_max,
        "crit_min": m.crit_min,
        "crit_max": m.crit_max,
        "persist": m.persist,
        "min_samples": m.min_samples,
    }


def asset_to_dict(a: Any) -> dict[str, Any]:
    """AssetSpec → JSON-friendly dict."""
    return {
        "asset_id": a.asset_id,
        "name": a.name,
        "kind": a.kind,
        "description": a.description,
        "sample_freq_s": a.sample_freq_s,
        "window_s": a.window_s,
        "downtime_windows": a.downtime_windows,
        "enabled": a.enabled,
        "scenario_notes": a.scenario_notes,
        "metrics": [metric_to_dict(m) for m in a.metrics],
    }


# Per-kind params that survive GET /api/configuration / backup.json redaction.
# Mirrors the authoritative allowlists enforced by
# router_configuration._validate_asset (REST L248, MQTT L276, OPC UA L334,
# simulator L374) and the Modbus register_map contract (set(register_map) ==
# metric keys). None of these are secrets — credentials live in the vault and
# are never echoed — they are mapping configuration the editor must re-fill
# on edit; stripping them broke re-save (OPC UA / Modbus) or silently dropped
# the mapping (MQTT).
_REDACT_ALLOWED_PARAMS: dict[str, set[str]] = {
    SourceKind.REST.value: {
        "timeout_s", "start_param", "end_param", "timestamp_field",
        "response_path", "field_map",
    },
    SourceKind.MQTT.value: {
        "timeout_s", "qos", "timestamp_field", "response_path", "field_map",
    },
    SourceKind.OPCUA.value: {
        "timeout_s", "node_map", "security_mode", "client_certificate",
        "client_private_key", "server_certificate",
    },
    SourceKind.MODBUS.value: {
        "timeout_s", "unit_id", "register_map",
    },
    SourceKind.SIMULATOR.value: {"regime", "sample_freq_s"},
}


def source_to_dict(source: Any, *, redact_secrets: bool = False,
                   include_credential_id: bool = True) -> dict[str, Any]:
    """SourceSpec → JSON-safe form, optionally redacting URL and credential details.

    Redaction is for SECRET material only: URL query secrets and credentials
    never leave this function. params are configuration data, so the filter
    below is a per-kind allowlist that must mirror the backend's own param
    validation (router_configuration._validate_asset). When a new connector
    gains a param, extend BOTH places — an allowlist that lags behind the
    validator silently strips mappings (node_map / register_map / field_map)
    from GET /api/configuration, and the editor then refuses to re-save
    ("one NodeId per metric") or silently drops the mapping on MQTT.
    """
    url = source.url
    params = dict(source.params)
    if redact_secrets:
        try:
            parts = urlsplit(url)
            host = parts.hostname or ""
            if ":" in host and not host.startswith("["):
                host = f"[{host}]"
            if parts.port:
                host = f"{host}:{parts.port}"
            query = [
                (key, value) for key, value in parse_qsl(parts.query, keep_blank_values=True)
                if not is_secret_name(key)
            ]
            url = urlunsplit((parts.scheme, host, parts.path, urlencode(query), ""))
        except ValueError:
            url = ""
        allowed_params = _REDACT_ALLOWED_PARAMS.get(source.kind.value, set())
        params = {key: value for key, value in params.items() if key in allowed_params}
    result = {
        "kind": source.kind.value,
        "asset_id": source.asset_id,
        "params": params,
        "url": url,
        "topic": source.topic,
        "poll_interval_s": source.poll_interval_s,
    }
    if include_credential_id:
        result["credential_id"] = source.credential_id
    return result


def is_secret_name(name: str) -> bool:
    normalized = re.sub(r"[^a-z0-9]", "", name.lower())
    return normalized.endswith("key") or normalized in {"sig", "signature", "cookie"} or any(
        marker in normalized
        for marker in ("token", "apikey", "password", "secret", "auth", "credential")
    )
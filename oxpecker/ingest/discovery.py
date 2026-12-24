"""Point discovery for connector auto-configuration.

Deterministic, protocol-native point scans used by the configuration UI:

- OPC UA: browse the server address space from ``Objects`` and record the
  numeric variable nodes actually readable at scan time.
- Modbus TCP: bulk-read requested register/coil ranges and keep addresses
  that look live (heuristic, honestly flagged as such).
- MQTT: subscribe to a wildcard topic and observe traffic for a short window.

The output is a plain list of :class:`DiscoveredPoint`; nothing here writes
configuration, credentials are passed in memory and never logged.

URL validation reuses the production Source constructors (SSRF / scheme /
port checks) instead of duplicating them — a throwaway spec is constructed,
validated, and discarded before any network activity.
"""

from __future__ import annotations

import asyncio
import json
import math
import ssl as _ssl
from dataclasses import asdict, dataclass, field
from datetime import datetime, UTC
from typing import Any
from urllib.parse import urlparse

from pymodbus.client import AsyncModbusTcpClient

from ..config.model import SourceKind, SourceSpec
from ..errors import OxError

DEFAULT_MAX_POINTS = 500
HARD_MAX_POINTS = 5000
_OPCUA_BROWSE_DEPTH = 10
_MODBUS_PDU_REGISTERS = 125
_MODBUS_PDU_COILS = 2000
_MODBUS_MAX_TOTAL_REGISTERS = 2000
_MQTT_MIN_OBSERVE_S = 3.0
_MQTT_MAX_OBSERVE_S = 60.0
_MQTT_CONNECT_TIMEOUT_S = 10.0
_MQTT_PAYLOAD_PREVIEW = 256
_TIMEOUT_MIN_S = 1.0
_TIMEOUT_MAX_S = 30.0


def _validate_timeout_s(timeout_s: float) -> float:
    if isinstance(timeout_s, bool) or not isinstance(timeout_s, (int, float)) \
            or not math.isfinite(float(timeout_s)) \
            or not _TIMEOUT_MIN_S <= float(timeout_s) <= _TIMEOUT_MAX_S:
        raise OxError("disc_scan_timeout_range")
    return float(timeout_s)

# OPC UA numeric data types (NodeId ns=0 identifiers) we consider metrics.
_OPCUA_NUMERIC_TYPES = {
    3: "sbyte", 4: "byte", 5: "int16", 6: "uint16", 7: "int32", 8: "uint32",
    9: "int64", 10: "uint64", 11: "float", 12: "double",
}


@dataclass
class DiscoveredPoint:
    """One discovered point in a protocol-native form."""

    ref: str                 # OPC UA NodeId; Modbus "area:address"; MQTT topic
    path: str                # human-readable browse path / topic
    value_type: str          # "float" | "int" | "uint" | "bool" | "json" | ...
    current_value: Any = None
    writable_hint: bool = False
    evidence: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _guard_max_points(max_points: int) -> int:
    if isinstance(max_points, bool) or not isinstance(max_points, int) \
            or max_points < 1:
        raise OxError("disc_points_limit")
    return min(max_points, HARD_MAX_POINTS)


def _validate_scan_target(kind: str, url: str, topic: str = "",
                           params: dict[str, Any] | None = None,
                           credentials: dict[str, str] | None = None) -> SourceSpec:
    """Run the production constructor checks for a scan target.

    Builds a throwaway ``SourceSpec`` and instantiates the matching DataSource
    purely for its __init__ validation (URL shape, SSRF guards, scheme and
    parameter legality). The instance is discarded immediately — no network
    activity happens during construction.
    """
    from . import create_source
    probe_params = dict(params or {})
    # constructors validate protocol-specific maps; the scan carries no map
    # yet, so inject a minimal valid probe map purely for validation.
    if kind == "opcua":
        probe_params.setdefault("node_map", {"probe": "i=2258"})
    elif kind == "modbus":
        probe_params.setdefault("register_map", {"probe": {
            "area": "holding_registers", "address": 0, "type": "uint16"}})
    spec = SourceSpec(
        kind=SourceKind(kind),
        asset_id="scan-probe",
        params=probe_params,
        url=url,
        topic=topic,
        poll_interval_s=1.0,
        credential_id="",
        credentials=dict(credentials or {}),
    )
    # OpcUaSource and ModbusSource reject credentials in some shapes; the
    # probe passes them through the constructor checks unmodified so the
    # same rules apply to scanning as to production pulls.
    source = create_source(spec)
    # instantiate-only validation; nothing to keep
    del source
    return spec


def _topic_prefix_to_filter(topic_prefix: str) -> str:
    cleaned = topic_prefix.strip().strip("/")
    return f"{cleaned}/#" if cleaned else "#"


# --------------------------------------------------------------------------- #
# OPC UA discovery
# --------------------------------------------------------------------------- #

async def connect_opcua_client(url: str, params: dict[str, Any],
                               credentials: dict[str, str],
                               timeout_s: float) -> Any:
    """Build a configured asyncua ``Client`` (shared by scan + OpcUaSource)."""
    from asyncua import Client
    from asyncua.crypto.security_policies import SecurityPolicyBasic256Sha256
    from asyncua import ua

    client = Client(url, timeout=timeout_s)
    security_mode = str(params.get("security_mode", "none"))
    if security_mode != "none":
        certificate = str(params.get("client_certificate", ""))
        private_key = str(params.get("client_private_key", ""))
        server_certificate = str(params.get("server_certificate", ""))
        if not all((certificate, private_key, server_certificate)):
            raise OxError("disc_opcua_secure_needs_certs")
        modes = {
            "sign": ua.MessageSecurityMode.Sign,
            "sign_and_encrypt": ua.MessageSecurityMode.SignAndEncrypt,
        }
        if security_mode not in modes:
            raise OxError("disc_opcua_security_mode")
        client.set_security(
            SecurityPolicyBasic256Sha256,
            certificate,
            private_key,
            private_key_password=credentials.get("private_key_password"),
            server_certificate=server_certificate,
            mode=modes[security_mode],
        )
    username = credentials.get("username")
    password = credentials.get("password")
    if username and password:
        client.set_user(username)
        client.set_password(password)
    return client


async def _read_engineering_unit(child: Any) -> str:
    """Best-effort read of the standard OPC UA ``EngineeringUnit`` property.

    Servers commonly attach an EUInformation (or a plain string, as many
    simulators do) carrying the physical unit. The property lives in the
    server's own namespace, so resolve it via the QualifiedName instead of
    guessing a namespace index. Missing/malformed → empty string: the unit
    is a hint, never a reason to drop an otherwise readable point.
    """
    try:
        for prop in await child.get_properties():
            qname = await prop.read_browse_name()
            if qname.Name != "EngineeringUnit":
                continue
            value = await prop.read_value()
            display = getattr(value, "DisplayName", None)
            text = getattr(display, "Text", None)
            if text is None and isinstance(value, str):
                text = value
            return str(text).strip()[:32] if text else ""
    except Exception:
        pass
    return ""


async def scan_opcua(url: str, params: dict[str, Any],
                     credentials: dict[str, str],
                     *, max_points: int = DEFAULT_MAX_POINTS,
                     timeout_s: float = 10.0) -> list[DiscoveredPoint]:
    """BFS the OPC UA address space and return readable numeric variables."""
    from asyncua import ua

    max_points = _guard_max_points(max_points)
    spec = _validate_scan_target("opcua", url, params=params)
    timeout_s = _validate_timeout_s(timeout_s)
    del spec

    client = await connect_opcua_client(url, params, credentials, timeout_s)
    points: list[DiscoveredPoint] = []
    async with client:
        objects = client.nodes.objects
        queue: list[tuple[Any, str, int]] = [(objects, "Objects", 0)]
        seen_nodes: set[str] = set()
        while queue and len(points) < max_points:
            node, path, depth = queue.pop(0)
            node_id = node.nodeid.to_string()
            if node_id in seen_nodes:
                continue
            seen_nodes.add(node_id)
            if depth >= _OPCUA_BROWSE_DEPTH:
                continue
            try:
                children = await node.get_children()
            except Exception:
                continue
            for child in children:
                child_id = child.nodeid.to_string()
                # ns=0 is the OPC UA standard namespace (Server capabilities,
                # OperationLimits, diagnostics…). Variables there are server
                # internals written once at startup: their SourceTimestamp
                # never advances, so every sampled window misses them and the
                # connector test reports "no valid values". User data never
                # lives in ns=0 — skip the whole namespace at the browse gate.
                if child_id.startswith("i=") or child_id.startswith("ns=0;"):
                    continue
                if child_id in seen_nodes:
                    continue
                try:
                    node_class = await child.read_node_class()
                except Exception:
                    continue
                if node_class == ua.NodeClass.Variable:
                    value_type = None
                    try:
                        data_type_id = await child.read_data_type()
                        data_type_identifier = data_type_id.Identifier
                        value_type = _OPCUA_NUMERIC_TYPES.get(
                            data_type_identifier)
                    except Exception:
                        value_type = None
                    if value_type is None:
                        continue
                    try:
                        display_name = await child.read_display_name()
                        browse_name = await child.read_browse_name()
                    except Exception:
                        continue
                    try:
                        data_value = await child.read_data_value()
                    except Exception:
                        continue
                    if not data_value.StatusCode.is_good():
                        continue
                    raw_value = data_value.Value.Value
                    if isinstance(raw_value, bool) \
                            or not isinstance(raw_value, (int, float)) \
                            or not math.isfinite(raw_value):
                        continue
                    # AccessLevel bit 1 = current read allowed (bit 0 is
                    # history read); readable nodes only.
                    try:
                        access_level = await child.read_access_level()
                    except Exception:
                        access_level = None
                    readable = access_level is None or bool(
                        int(access_level) & 0x2)
                    if not readable:
                        continue
                    try:
                        writable = bool(
                            int(access_level) & 0x4) if access_level is not None else False
                    except (TypeError, ValueError):
                        writable = False
                    name = display_name.Text or browse_name.Name or child_id
                    engineering_unit = await _read_engineering_unit(child)
                    points.append(DiscoveredPoint(
                        ref=child_id,
                        path=f"{path}/{name}",
                        value_type=value_type,
                        current_value=raw_value,
                        writable_hint=writable,
                        evidence={
                            "display_name": str(name),
                            "browse_name": str(browse_name),
                            "data_type": value_type,
                            "status_code": str(data_value.StatusCode),
                            "engineering_unit": engineering_unit,
                        },
                    ))
                    if len(points) >= max_points:
                        break
                elif node_class == ua.NodeClass.Object:
                    # OPC UA "folders" are plain Objects in asyncua's NodeClass
                    # enum (no Folder member); both descend the same way.
                    try:
                        child_name = (await child.read_display_name()).Text
                    except Exception:
                        child_name = child.nodeid.to_string()
                    queue.append((child, f"{path}/{child_name}", depth + 1))
    return points


# --------------------------------------------------------------------------- #
# Modbus discovery
# --------------------------------------------------------------------------- #

_MODBUS_AREAS = {
    "holding_registers": "HR",
    "input_registers": "IR",
    "coils": "CO",
    "discrete_inputs": "DI",
}


async def scan_modbus(url: str, unit_id: int,
                      ranges: list[dict[str, Any]],
                      *, timeout_s: float = 10.0,
                      max_points: int = DEFAULT_MAX_POINTS) -> list[DiscoveredPoint]:
    """Bulk-read requested ranges; keep addresses that look live (heuristic).

    The addresses returned are *candidates*: a constant-zero or all-same range
    is filtered, but a silent device still yields constant values. The result
    is honestly flagged ``heuristic: true`` — the HMI shows a hint badge and
    the operator confirms mapping manually.
    """
    max_points = _guard_max_points(max_points)
    _validate_scan_target("modbus", url, params={"unit_id": unit_id})
    timeout_s = _validate_timeout_s(timeout_s)

    if not isinstance(ranges, list) or not ranges:
        raise OxError("disc_modbus_area_empty")
    normalized: list[tuple[str, int, int]] = []
    total_registers = 0
    total_coils = 0
    for raw in ranges:
        if not isinstance(raw, dict):
            raise OxError("disc_modbus_area_object")
        area = raw.get("area", "holding_registers")
        if area not in _MODBUS_AREAS:
            raise OxError("disc_modbus_area_function")
        start = raw.get("start", 0)
        count = raw.get("count", _MODBUS_PDU_REGISTERS)
        if isinstance(start, bool) or not isinstance(start, int) or not 0 <= start <= 65535:
            raise OxError("disc_modbus_area_start")
        if isinstance(count, bool) or not isinstance(count, int) or count < 1:
            raise OxError("disc_modbus_area_length")
        is_coil_area = area in ("coils", "discrete_inputs")
        cap = _MODBUS_PDU_COILS if is_coil_area else _MODBUS_PDU_REGISTERS
        if count > cap:
            raise OxError("disc_modbus_area_cap", cap=cap)
        if is_coil_area:
            total_coils += count
        else:
            total_registers += count
        if start + count - 1 > 65535:
            raise OxError("disc_modbus_area_span")
        normalized.append((area, start, count))
    if total_registers > _MODBUS_MAX_TOTAL_REGISTERS:
        raise OxError("disc_modbus_register_total")

    parsed = urlparse(url)
    host = parsed.hostname
    port = parsed.port or 502
    points: list[DiscoveredPoint] = []
    client = AsyncModbusTcpClient(host, port=port, timeout=timeout_s)
    try:
        if not await client.connect():
            raise ConnectionError("Modbus TCP connection failed")
        for area, start, count in normalized:
            try:
                if area == "coils":
                    response = await client.read_coils(
                        start, count=count, device_id=unit_id)
                elif area == "discrete_inputs":
                    response = await client.read_discrete_inputs(
                        start, count=count, device_id=unit_id)
                elif area == "holding_registers":
                    response = await client.read_holding_registers(
                        start, count=count, device_id=unit_id)
                else:
                    response = await client.read_input_registers(
                        start, count=count, device_id=unit_id)
            except Exception as exc:
                raise OxError(
                    "disc_modbus_area_read", area=area, start=start,
                    exc_type=type(exc).__name__) from exc
            if response.isError():
                raise OxError("disc_modbus_area_error", area=area, start=start)
            values: list[int] | None = None
            bits: list[bool] | None = None
            if area in ("coils", "discrete_inputs"):
                bits = getattr(response, "bits", None)
                if not isinstance(bits, list) or len(bits) < count:
                    raise OxError("disc_modbus_area_incomplete", area=area, start=start)
            else:
                values = getattr(response, "registers", None)
                if not isinstance(values, list) or len(values) < count:
                    raise OxError("disc_modbus_area_incomplete", area=area, start=start)
            is_coil_area = area in ("coils", "discrete_inputs")
            if is_coil_area:
                distinct = set(bool(b) for b in bits[:count])
            else:
                distinct = set(values[:count])  # type: ignore[arg-type]
            if len(distinct) <= 1:
                # constant range: dead band — no live signal evidence
                continue
            for offset in range(count):
                if len(points) >= max_points:
                    break
                if is_coil_area:
                    value: Any = 1.0 if bits[offset] else 0.0
                    value_type = "bool"
                else:
                    value = values[offset]
                    value_type = "uint"
                prefix = _MODBUS_AREAS[area]
                address = start + offset
                points.append(DiscoveredPoint(
                    ref=f"{area}:{address}",
                    path=f"{prefix}[{address}]",
                    value_type=value_type,
                    current_value=value,
                    evidence={
                        "heuristic": True,
                        "raw": value,
                    },
                ))
            if len(points) >= max_points:
                break
    finally:
        client.close()
    return points


# --------------------------------------------------------------------------- #
# MQTT discovery
# --------------------------------------------------------------------------- #

def _mqtt_payload_profile(payload: bytes) -> tuple[str, Any]:
    """Classify an observed payload; returns (value_type, preview_value)."""
    text = payload.decode("utf-8", errors="replace")
    preview = text[:_MQTT_PAYLOAD_PREVIEW]
    stripped = text.strip()
    if stripped and stripped[0] in "{[":
        try:
            parsed = json.loads(stripped)
        except ValueError:
            return "text", preview
        if isinstance(parsed, dict):
            fields = sorted(parsed.keys())
            scalar_shape = {
                key: type(value).__name__
                for key, value in parsed.items()
                if isinstance(value, (int, float, str, bool)) and not isinstance(value, dict)
            }
            return "json", {
                "fields": fields,
                "shape": scalar_shape,
            }
        if isinstance(parsed, list):
            return "json", {"fields": [type(item).__name__ for item in parsed[:8]]}
        return "json", preview
    for numeric in (int, float):
        try:
            parsed_number = numeric(stripped)
        except ValueError:
            continue
        if isinstance(parsed_number, bool) or not math.isfinite(
                parsed_number if isinstance(parsed_number, float) else 0.0):
            continue
        return "float" if numeric is float else "int", parsed_number
    if stripped in ("true", "false"):
        return "bool", stripped == "true"
    return "text", preview


async def scan_mqtt(url: str, topic_prefix: str, observe_s: float,
                    credentials: dict[str, str],
                    *, timeout_s: float = 10.0,
                    max_points: int = DEFAULT_MAX_POINTS) -> list[DiscoveredPoint]:
    """Subscribe to a wildcard and observe topics for a short window."""
    max_points = _guard_max_points(max_points)
    _validate_scan_target("mqtt", url, topic=_topic_prefix_to_filter(topic_prefix),
                          params={"timeout_s": timeout_s}, credentials=credentials)
    if not isinstance(observe_s, (int, float)) or isinstance(observe_s, bool) \
            or not math.isfinite(observe_s):
        raise OxError("disc_mqtt_observe_finite")
    observe_s = float(observe_s)
    if observe_s < _MQTT_MIN_OBSERVE_S or observe_s > _MQTT_MAX_OBSERVE_S:
        raise OxError(
        "disc_mqtt_observe_range", lo=_MQTT_MIN_OBSERVE_S, hi=_MQTT_MAX_OBSERVE_S)

    import aiomqtt

    parsed = urlparse(url)
    host = parsed.hostname
    port = parsed.port or (8883 if parsed.scheme == "mqtts" else 1883)
    tls_context = _ssl.create_default_context() if parsed.scheme == "mqtts" else None
    username = credentials.get("username")
    password = credentials.get("password")
    topic_filter = _topic_prefix_to_filter(topic_prefix)
    topics: dict[str, dict[str, Any]] = {}

    def _on_message(message) -> None:
        topic = str(message.topic)
        payload = bytes(message.payload or b"")
        if len(payload) > 1_048_576:
            return
        entry = topics.get(topic)
        if entry is None:
            if len(topics) >= max_points:
                return
            value_type, preview = _mqtt_payload_profile(payload)
            topics[topic] = {
                "msg_count": 1,
                "value_type": value_type,
                "value": preview,
                "last_ts": datetime.now(UTC).isoformat(),
            }
        else:
            entry["msg_count"] += 1
            value_type, preview = _mqtt_payload_profile(payload)
            entry["value"] = preview
            entry["value_type"] = value_type
            entry["last_ts"] = datetime.now(UTC).isoformat()

    try:
        async with aiomqtt.Client(
            hostname=host, port=port, username=username, password=password,
            timeout=max(timeout_s, _MQTT_CONNECT_TIMEOUT_S),
            tls_context=tls_context,
        ) as client:
            await client.subscribe(topic_filter)
            async for _ in _mqtt_observe(client, _on_message, observe_s):
                pass
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        raise OxError("disc_mqtt_connect", exc_type=type(exc).__name__) from exc

    points = [
        DiscoveredPoint(
            ref=topic,
            path=topic,
            value_type=info["value_type"],
            current_value=info["value"],
            evidence={
                "msg_count": info["msg_count"],
                "last_seen": info["last_ts"],
            },
        )
        for topic, info in sorted(topics.items())
    ]
    return points


async def _mqtt_observe(client: Any, on_message: Any, observe_s: float):
    """Yield messages until the observe window expires (bounded)."""
    import time as _time
    deadline = _time.monotonic() + observe_s
    while _time.monotonic() < deadline:
        timeout = deadline - _time.monotonic()
        if timeout <= 0:
            break
        try:
            message = await asyncio.wait_for(client.messages.__anext__(), timeout=timeout)
        except TimeoutError:
            break
        except StopAsyncIteration:
            break
        on_message(message)
        yield message

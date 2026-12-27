"""Modbus TCP client for polling configured device registers.

P3: ModbusSource now derives from PollingSource — one background poll loop
per source instance (long-lived connection, deadline-anchored cadence,
bounded buffer, pull drains the window). Before this, every pull opened a
FRESH TCP client, read the mapped registers once, and returned a single
sample: with a 60 s window and sample_freq 1 Hz, coverage measured 1/60 →
INSUFFICIENT → the read/learn gates rejected the asset (parameter-semantics
collapse — poll_interval_s was a dead parameter and monitor_interval_s was
the de-facto acquisition rate).

Timestamps are wall-clock (read-completion time): Modbus is a bus protocol
with no device clock in the response, so samples are stamped when the read
completes. Side benefit vs OPC UA's device-clock SourceTimestamp: the sample
clock shares the window's clock domain, so coverage straddling loss is
smaller.
"""

from __future__ import annotations

import asyncio
import ipaddress
import math
import struct
from dataclasses import dataclass
from datetime import datetime, UTC
from typing import Any
from urllib.parse import urlparse

from pymodbus.client import AsyncModbusTcpClient

from ..config.model import SourceKind, SourceSpec
from .base import PollingSource, Sample
from ..errors import OxError

_READ_AREAS = {"coils", "discrete_inputs", "holding_registers", "input_registers"}
_REGISTER_TYPES = {"uint16", "int16", "uint32", "int32", "float32"}
_METADATA_HOSTS = {"metadata.google.internal"}


@dataclass(frozen=True)
class _Register:
    area: str
    address: int
    data_type: str
    scale: float
    offset: float
    word_order: str

    @property
    def count(self) -> int:
        return 2 if self.data_type in {"uint32", "int32", "float32"} else 1


def _finite_number(value: object, name: str, default: float) -> float:
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise OxError("modbus_number_finite", name=name)
    try:
        number = float(value)
    except OverflowError as exc:
        raise OxError("modbus_number_finite", name=name) from exc
    if not math.isfinite(number):
        raise OxError("modbus_number_finite", name=name)
    return number


def _register(metric: str, raw: object) -> _Register:
    if not isinstance(raw, dict):
        raise OxError("modbus_register_config", metric=metric)
    if set(raw) - {"area", "address", "type", "scale", "offset", "word_order"}:
        raise OxError("modbus_register_param", metric=metric)

    area = raw.get("area")
    address = raw.get("address")
    data_type = raw.get("type")
    if not isinstance(area, str) or area not in _READ_AREAS:
        raise OxError("modbus_function_area", metric=metric)
    if isinstance(address, bool) or not isinstance(address, int) or not 0 <= address <= 65535:
        raise OxError("modbus_address_range", metric=metric)
    if not isinstance(data_type, str):
        raise OxError("modbus_datatype", metric=metric)
    if area in {"coils", "discrete_inputs"}:
        if data_type != "bool":
            raise OxError("modbus_coil_bool", metric=metric)
    elif data_type not in _REGISTER_TYPES:
        raise OxError("modbus_register_datatype", metric=metric)

    scale = _finite_number(raw.get("scale"), "scale", 1.0)
    offset = _finite_number(raw.get("offset"), "offset", 0.0)
    word_order = raw.get("word_order", "big")
    if not isinstance(word_order, str) or word_order not in {"big", "little"}:
        raise OxError("modbus_word_order", metric=metric)
    count = 2 if data_type in {"uint32", "int32", "float32"} else 1
    if address + count - 1 > 65535:
        raise OxError("modbus_span", metric=metric)
    if count == 1 and word_order != "big":
        raise OxError("modbus_single_reg_word_order", metric=metric)
    return _Register(area, address, data_type, scale, offset, word_order)


class ModbusSource(PollingSource):
    """Read one mapped Modbus TCP sample per poll-loop iteration."""

    kind = SourceKind.MODBUS.value

    def __init__(self, spec: SourceSpec):
        super().__init__(spec)
        parsed = urlparse(spec.url)
        if len(spec.url) > 2048 or parsed.scheme != "modbus" or not parsed.hostname:
            raise OxError("ingest_modbus_url_invalid")
        try:
            port = parsed.port
        except ValueError as exc:
            raise OxError("ingest_modbus_url_port") from exc
        if port is not None and not 1 <= port <= 65535:
            raise OxError("ingest_modbus_url_port")
        if parsed.username or parsed.password or parsed.path not in {"", "/"} \
                or parsed.query or parsed.fragment:
            raise OxError("ingest_modbus_url_parts")
        hostname = parsed.hostname.lower()
        if hostname in _METADATA_HOSTS:
            raise OxError("ingest_modbus_metadata")
        try:
            address = ipaddress.ip_address(parsed.hostname)
        except ValueError:
            address = None
        if address and (
            address.is_link_local or address.is_unspecified or address.is_multicast
        ):
            raise OxError("ingest_modbus_link_local")
        if spec.credentials or spec.credential_id:
            raise OxError("ingest_modbus_no_creds")

        params = spec.params
        if set(params) - {"timeout_s", "unit_id", "register_map", "frozen_after_s"}:
            raise OxError("ingest_modbus_unsupported_params")
        timeout_s = _finite_number(params.get("timeout_s"), "timeout", 10)
        if not 1 <= timeout_s <= 30:
            raise OxError("modbus_timeout_range")
        # opt-in value-change watchdog: Modbus responses carry no device
        # clock, so a PLC that stops updating while the server keeps answering
        # reads as healthy forever (acceptance observation #6). When EVERY
        # mapped value stays identical for longer than frozen_after_s, the
        # sample is annotated "frozen_s" for the analytics layer. Default 0
        # keeps legacy behavior byte-for-byte; set >= 2x poll interval to
        # avoid flagging naturally steady signals.
        frozen_after_s = _finite_number(
            params.get("frozen_after_s"), "frozen_after_s", 0.0)
        if frozen_after_s != 0 and not 1 <= frozen_after_s <= 3600:
            raise OxError("modbus_frozen_after_range")
        self._frozen_after_s = frozen_after_s
        self._last_values: dict[str, float] | None = None
        self._unchanged_since: float | None = None
        unit_id = params.get("unit_id", 1)
        if isinstance(unit_id, bool) or not isinstance(unit_id, int) or not 0 <= unit_id <= 255:
            raise OxError("ingest_modbus_unit_id")

        raw_map = params.get("register_map")
        if not isinstance(raw_map, dict) or not raw_map:
            raise OxError("ingest_modbus_register_map_empty")
        if any(not isinstance(metric, str) or not metric.strip() for metric in raw_map):
            raise OxError("register_map_key_invalid")
        self._registers = {
            metric: _register(metric, raw)
            for metric, raw in raw_map.items()
        }
        self._host = parsed.hostname
        self._port = port or 502
        self._timeout_s = timeout_s
        self._unit_id = unit_id
        # Last classified connect failure — pull's first-connect wait surfaces
        # this stable code (same vocabulary as the discovery scan).
        self._last_connect_error: OxError | None = None

    async def _read_value(
        self, client: AsyncModbusTcpClient, metric: str, register: _Register,
    ) -> float:
        if register.area == "coils":
            response = await client.read_coils(
                register.address, count=1, device_id=self._unit_id,
            )
        elif register.area == "discrete_inputs":
            response = await client.read_discrete_inputs(
                register.address, count=1, device_id=self._unit_id,
            )
        elif register.area == "holding_registers":
            response = await client.read_holding_registers(
                register.address, count=register.count, device_id=self._unit_id,
            )
        else:
            response = await client.read_input_registers(
                register.address, count=register.count, device_id=self._unit_id,
            )

        if response.isError():
            raise RuntimeError(f"Modbus read failed for metric: {metric}")
        if register.data_type == "bool":
            bits = getattr(response, "bits", None)
            if not isinstance(bits, list) or not bits:
                raise RuntimeError(f"Modbus response is incomplete for metric: {metric}")
            value = 1.0 if bits[0] else 0.0
        else:
            words = getattr(response, "registers", None)
            if not isinstance(words, list) or len(words) != register.count:
                raise RuntimeError(f"Modbus response is incomplete for metric: {metric}")
            if register.word_order == "little":
                words = list(reversed(words))
            raw_value = 0
            for word in words:
                if isinstance(word, bool) or not isinstance(word, int) or not 0 <= word <= 65535:
                    raise RuntimeError(f"Modbus response contains an invalid register: {metric}")
                raw_value = (raw_value << 16) | word
            if register.data_type == "uint16" or register.data_type == "uint32":
                value = float(raw_value)
            elif register.data_type == "int16":
                value = float(raw_value - 65536 if raw_value & 0x8000 else raw_value)
            elif register.data_type == "int32":
                value = float(raw_value - (1 << 32) if raw_value & 0x80000000 else raw_value)
            else:
                value = struct.unpack(">f", raw_value.to_bytes(4, "big"))[0]
        scaled = value * register.scale + register.offset
        if not math.isfinite(scaled):
            raise ValueError(f"Modbus value is not finite for metric: {metric}")
        return scaled

    async def _open_session(self) -> AsyncModbusTcpClient:
        """Open ONE long-lived client; the poll loop reuses it until it dies."""
        client = AsyncModbusTcpClient(
            self._host, port=self._port, timeout=self._timeout_s,
        )
        try:
            connected = await client.connect()
        except asyncio.CancelledError:
            client.close()
            raise
        except TimeoutError as exc:
            client.close()
            self._last_connect_error = OxError("disc_modbus_timeout")
            raise self._last_connect_error from exc
        except Exception as exc:
            client.close()
            self._last_connect_error = OxError("disc_modbus_connect")
            raise self._last_connect_error from exc
        if not connected:
            client.close()
            self._last_connect_error = OxError("disc_modbus_connect")
            raise self._last_connect_error
        self._last_connect_error = None
        return client

    def _connect_timeout_error(self) -> Exception:
        return self._last_connect_error or OxError("disc_modbus_timeout")

    async def _close_session(self, session: AsyncModbusTcpClient) -> None:
        try:
            session.close()
        except Exception:  # noqa: BLE001 — close is best-effort
            pass

    async def _read_one_sample(self, session: AsyncModbusTcpClient) -> Sample:
        # P1 (v0.8.7) single-register fault isolation: one failed register used
        # to raise out of the whole sample (the poll loop then tears the
        # session down and the window went empty even though the other
        # registers answered). A failing register is now skipped and recorded
        # in "metric_errors"; only a total failure (no register usable) still
        # raises so reconnect machinery sees a real outage.
        values: dict[str, Any] = {}
        errors: list[str] = []
        for metric, register in self._registers.items():
            try:
                values[metric] = await self._read_value(session, metric, register)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 — isolate per-register faults
                errors.append(f"{metric}: {type(exc).__name__}")
        if not values:
            raise RuntimeError(
                f"Modbus read failed for all mapped registers: {', '.join(errors)}")
        # Modbus responses carry no device clock: stamp the sample at
        # read-completion time (wall clock, same domain as the analysis
        # window cut → smaller coverage straddling loss than a device clock)
        timestamp = datetime.now(UTC)
        sample: Sample = {"ts": timestamp.isoformat(), **values}
        if errors:
            sample["metric_errors"] = errors
        self._annotate_frozen(sample, values)
        return sample

    def _annotate_frozen(self, sample: Sample, values: dict[str, Any]) -> None:
        """Value-change watchdog (opt-in via params.frozen_after_s).

        Compares the decoded values of consecutive reads; a run of identical
        reads longer than the threshold annotates the sample with "frozen_s"
        (seconds since the last observed change). Any value change resets the
        clock. Only complete reads participate — a partially failing sample
        neither extends nor breaks a frozen run (metric_errors already tells
        that story).
        """
        if self._frozen_after_s <= 0:
            return
        if "metric_errors" in sample:
            return
        now = asyncio.get_running_loop().time()
        if self._last_values is not None and values == self._last_values:
            if self._unchanged_since is None:
                self._unchanged_since = now
            frozen_s = now - self._unchanged_since
            if frozen_s >= self._frozen_after_s:
                sample["frozen_s"] = round(frozen_s, 3)
        else:
            self._unchanged_since = None
        self._last_values = dict(values)

"""Modbus register layout for the press-line simulator — single source of truth.

The Modbus TCP interface (modbus_server.py), the integration tests and the
mixed-protocol demo config all derive their register maps from THIS module,
so the wire encoding can never drift from the documented addresses.

Layout (holding registers, one Modbus unit per device, unit_id 1..8 in
DEVICES order)::

    base = device_index * 100          # destacker=0, press_op20=100, ...
    +0..n-1   one register per metric, in DeviceDef.metrics order
    +n        mode        (int16, SICAR-style operating-mode word)
    +n+1      fault_code  (int16, station fault code)

Quantization: metrics default to int16 with a decimal scale (0.01 for
vibration/cycle/belt values, 0.1 for temperatures/currents/pressures/vacuum).
This is lossy by design — exactly what a real 16-bit PLC register does; the
equivalence tests assert within ±scale. Exception: press_op20 motor_current_a
uses a big-endian float32 register PAIR (peak 320 A + crash offset exceeds
the int16 x 0.1 range), exercising the connector's float32/word-order path.

Coils: one running-status coil per device at address = device_index
(True while mode == MODE_AUTO).

``register_map_params(asset_id)`` emits the exact ``register_map`` JSON the
Oxpecker Modbus connector expects (area/address/type/scale), so the demo
config is generated, never hand-copied.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass

from .model import DEVICES, DEVICE_BY_ID

UNIT_IDS: dict[str, int] = {
    dev.asset_id: index + 1 for index, dev in enumerate(DEVICES)
}
_BASES: dict[str, int] = {
    dev.asset_id: index * 100 for index, dev in enumerate(DEVICES)
}
STATUS_COILS: dict[str, int] = {
    dev.asset_id: index for index, dev in enumerate(DEVICES)
}

# metrics whose physical resolution warrants 0.01 (everything else 0.1)
_FINE_METRICS = {
    "slide_vibration", "pump_vibration", "vibration",
    "cycle_time_s", "belt_speed_mps",
}
# (asset_id, metric) pairs carried as big-endian float32 register pairs
_FLOAT32_METRICS = {("press_op20", "motor_current_a")}

_INT16_MIN, _INT16_MAX = -32768, 32767


@dataclass(frozen=True)
class RegSpec:
    address: int               # holding-register address (protocol domain)
    data_type: str             # int16 | float32 (connector vocabulary)
    scale: float               # engineering value = raw * scale (+ offset)

    @property
    def count(self) -> int:
        return 2 if self.data_type == "float32" else 1


def _build_map() -> dict[str, dict[str, RegSpec]]:
    layout: dict[str, dict[str, RegSpec]] = {}
    for dev in DEVICES:
        base = _BASES[dev.asset_id]
        regs: dict[str, RegSpec] = {}
        offset = 0
        for m in dev.metrics:
            if (dev.asset_id, m.key) in _FLOAT32_METRICS:
                regs[m.key] = RegSpec(base + offset, "float32", 1.0)
                offset += 2
            else:
                scale = 0.01 if m.key in _FINE_METRICS else 0.1
                regs[m.key] = RegSpec(base + offset, "int16", scale)
                offset += 1
        regs["mode"] = RegSpec(base + offset, "int16", 1.0)
        regs["fault_code"] = RegSpec(base + offset + 1, "int16", 1.0)
        layout[dev.asset_id] = regs
    return layout


REGISTER_MAP: dict[str, dict[str, RegSpec]] = _build_map()


def encode_int16(value: float, scale: float) -> int:
    """Deterministic quantize + clamp into the signed 16-bit wire domain."""
    raw = round(value / scale)
    raw = max(_INT16_MIN, min(_INT16_MAX, raw))
    return raw & 0xFFFF


def encode_float32(value: float) -> list[int]:
    """Big-endian float32 as two 16-bit words (high word first)."""
    return list(struct.unpack(">HH", struct.pack(">f", value)))


def encode_values(asset_id: str, values: dict[str, float],
                  mode: int, fault_code: int) -> dict[int, list[int]]:
    """One device tick → {holding-register address: words} write batches.

    Returned batches are contiguous per register (1 word int16, 2 words
    float32) so the server can apply them with one setValues call each.
    """
    batches: dict[int, list[int]] = {}
    for key, spec in REGISTER_MAP[asset_id].items():
        if key == "mode":
            raw = encode_int16(float(mode), 1.0)
            batches[spec.address] = [raw]
        elif key == "fault_code":
            raw = encode_int16(float(fault_code), 1.0)
            batches[spec.address] = [raw]
        elif spec.data_type == "float32":
            batches[spec.address] = encode_float32(values[key])
        else:
            batches[spec.address] = [encode_int16(values[key], spec.scale)]
    return batches


def decode_words(spec: RegSpec, words: list[int]) -> float:
    """Inverse of the encoding — used by tests to verify the wire contract."""
    if spec.data_type == "float32":
        return struct.unpack(">f", struct.pack(">HH", *words))[0]
    raw = words[0]
    signed = raw - 65536 if raw & 0x8000 else raw
    return signed * spec.scale


def _reg_entry(spec: RegSpec) -> dict:
    entry: dict = {
        "area": "holding_registers",
        "address": spec.address,
        "type": spec.data_type,
    }
    if spec.data_type == "int16" and spec.scale != 1.0:
        entry["scale"] = spec.scale
    return entry


def register_map_params(asset_id: str) -> dict[str, dict]:
    """The Oxpecker Modbus connector ``register_map`` for one device's METRICS.

    Only the asset's configured metrics — the connector validates the map
    against the asset's metric keys, so status words must not leak in here.
    Ready to paste (or generate) into a source's params.
    """
    if asset_id not in DEVICE_BY_ID:
        raise KeyError(f"unknown press-line asset: {asset_id}")
    return {
        m.key: _reg_entry(REGISTER_MAP[asset_id][m.key])
        for m in DEVICE_BY_ID[asset_id].metrics
    }


def status_register_params(asset_id: str) -> dict[str, dict]:
    """Mode/fault-code words + running coil — browsable extras, not metrics."""
    regs = REGISTER_MAP[asset_id]
    return {
        "mode": _reg_entry(regs["mode"]),
        "fault_code": _reg_entry(regs["fault_code"]),
        "running": {
            "area": "coils", "address": STATUS_COILS[asset_id], "type": "bool",
        },
    }
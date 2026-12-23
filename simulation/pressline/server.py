"""asyncua server exposing the press-line model as a SICAR-style address space.

Object tree (namespace ``urn:oxpecker:sim:pressline``)::

    Objects
      PressLine                     (line object)
        OP10_Destacker              (station objects, one per asset)
          CycleTime / Vacuum / ...  (Double variables + EngineeringUnits)
          Mode / FaultCode          (Int32 status words, SICAR-style)
        ...
        LineControl
          InjectFault               (writable Int32 — write a fault code)
          InjectAsset               (writable String — target asset_id)
          ClearFaults               (writable Int32 — write 1 to reset)

Node ids are S7-1500-style quoted strings, e.g.
``ns=2;s="PressLine"."OP20_DrawPress"."SlideVibration"`` — exactly what an
OPC UA client browsing a SIMATIC server interface would copy into its map.

Each station re-stamps ALL its variables every device tick with a fresh
SourceTimestamp; a station injected with the ``network`` fault stops
stamping (connected-but-silent), and the slow-tick OP50 PLC naturally
produces sub-unity sampling coverage.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, UTC
from typing import Any

from asyncua import Server, ua

from .model import (
    DEVICES,
    FAULT_DIE_CRASH,
    FAULT_ESTOP,
    FAULT_OVERHEAT,
    FAULT_VACUUM_LEAK,
    FAULT_WEAR,
    PressLineModel,
)

NAMESPACE_URI = "urn:oxpecker:sim:pressline"

# writable InjectFault code → model fault kind
_INJECT_KINDS = {
    FAULT_WEAR: "wear",
    FAULT_DIE_CRASH: "crash",
    FAULT_OVERHEAT: "overheat",
    FAULT_VACUUM_LEAK: "leak",
    FAULT_ESTOP: "estop",
    501: "network",
    502: "diechange",
}


def node_id_for(station: str, browse_name: str, idx: int = 2) -> str:
    """Canonical string NodeId a client should put into its node_map."""
    return f'ns={idx};s="PressLine"."{station}"."{browse_name}"'


def control_node_id(name: str, idx: int = 2) -> str:
    """NodeId of a writable LineControl node (InjectFault/InjectAsset/ClearFaults)."""
    return node_id_for("LineControl", name, idx)


@dataclass
class PressLineServer:
    """Owns the asyncua server, the model clock and the per-station tick loops."""

    model: PressLineModel
    bind: str = "127.0.0.1"
    port: int = 4840
    # optional Basic256Sha256 SignAndEncrypt endpoint: PEM private key + DER
    # certificate files. Default (empty) keeps the plaintext anonymous server
    # byte-for-byte identical — the secure mode is opt-in for drills/tests.
    certificate: str = ""
    private_key: str = ""
    _srv: Server | None = None
    _tasks: list[asyncio.Task] = field(default_factory=list)
    _loop: asyncio.AbstractEventLoop | None = None
    _t0: float = 0.0
    _control: dict[str, Any] = field(default_factory=dict)

    @property
    def endpoint(self) -> str:
        return f"opc.tcp://{self.bind}:{self.port}"

    def _now(self) -> float:
        assert self._loop is not None, "server not started"
        return self._loop.time() - self._t0

    async def start(self) -> None:
        if bool(self.certificate) != bool(self.private_key):
            raise ValueError("certificate and private_key must be set together")
        srv = Server()
        srv.set_endpoint(self.endpoint)
        srv.set_server_name("oxpecker-sim-pressline")
        if self.certificate and self.private_key:
            await srv.load_certificate(self.certificate)
            await srv.load_private_key(self.private_key)
            srv.set_security_policy([
                ua.SecurityPolicyType.Basic256Sha256_SignAndEncrypt])
        else:
            srv.set_security_IDs(["Anonymous"])
        await srv.init()
        idx = await srv.register_namespace(NAMESPACE_URI)
        self._srv = srv
        self._loop = asyncio.get_running_loop()
        self._t0 = self._loop.time()

        line = await srv.nodes.objects.add_object(
            ua.NodeId('"PressLine"', idx), "PressLine")

        for dev in DEVICES:
            obj = await line.add_object(
                ua.NodeId(f'"PressLine"."{dev.station}"', idx), dev.station)
            nodes: dict[str, Any] = {}
            for m in dev.metrics:
                nid = ua.NodeId(f'"PressLine"."{dev.station}"."{m.browse_name}"', idx)
                var = await obj.add_variable(nid, m.browse_name, 0.0,
                                             varianttype=ua.VariantType.Double)
                await var.set_writable()
                # standard-ish EngineeringUnits property: discovery.py reads
                # the property named "EngineeringUnit" (string form is what
                # many real gateways expose)
                await var.add_property(
                    ua.NodeId(f'"PressLine"."{dev.station}"."{m.browse_name}".EngineeringUnit', idx),
                    "EngineeringUnit", m.unit)
                nodes[m.key] = var
            mode = await obj.add_variable(
                ua.NodeId(f'"PressLine"."{dev.station}"."Mode"', idx),
                "Mode", 1, varianttype=ua.VariantType.Int32)
            fault = await obj.add_variable(
                ua.NodeId(f'"PressLine"."{dev.station}"."FaultCode"', idx),
                "FaultCode", 0, varianttype=ua.VariantType.Int32)
            self._tasks.append(asyncio.create_task(
                self._tick_station(dev.asset_id, nodes, mode, fault, dev.tick_s)))

        # writable control object for runtime fault injection
        ctrl = await line.add_object(
            ua.NodeId('"PressLine"."LineControl"', idx), "LineControl")
        for name, init, vt in (
            ("InjectFault", 0, ua.VariantType.Int32),
            ("InjectAsset", "press_op20", ua.VariantType.String),
            ("ClearFaults", 0, ua.VariantType.Int32),
        ):
            var = await ctrl.add_variable(
                ua.NodeId(f'"PressLine"."LineControl"."{name}"', idx),
                name, init, varianttype=vt)
            await var.set_writable()
            self._control[name] = var
        self._tasks.append(asyncio.create_task(self._watch_control()))

        await srv.start()

    async def stop(self) -> None:
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks = []
        if self._srv is not None:
            await self._srv.stop()
            self._srv = None

    # ------------------------------------------------------------------ #

    async def _tick_station(self, asset: str, nodes: dict[str, Any],
                            mode: Any, fault: Any, tick_s: float) -> None:
        dev = next(d for d in DEVICES if d.asset_id == asset)
        while True:
            t = self._now()
            if not self.model.silent(asset):
                values = self.model.values(asset, t)
                for m in dev.metrics:
                    await nodes[m.key].write_value(
                        ua.DataValue(
                            ua.Variant(values[m.key], ua.VariantType.Double),
                            SourceTimestamp=datetime.now(UTC),
                        ))
                await mode.write_value(ua.DataValue(
                    ua.Variant(self.model.mode(asset, t), ua.VariantType.Int32),
                    SourceTimestamp=datetime.now(UTC)))
                await fault.write_value(ua.DataValue(
                    ua.Variant(self.model.fault_code(asset, t), ua.VariantType.Int32),
                    SourceTimestamp=datetime.now(UTC)))
            await asyncio.sleep(tick_s)

    async def _watch_control(self) -> None:
        """Poll the writable injection nodes; a non-zero InjectFault applies
        the mapped fault to InjectAsset then auto-resets to 0."""
        while True:
            code = int(await self._control["InjectFault"].read_value())
            if code:
                asset = str(await self._control["InjectAsset"].read_value())
                kind = _INJECT_KINDS.get(code)
                if kind == "estop":
                    self.model.inject("estop", at_s=self._now(), duration_s=120.0)
                elif kind:
                    self.model.inject(kind, asset, at_s=self._now(),
                                      duration_s=360.0 if kind == "diechange" else 0.0)
                # explicit Int32: bare Python ints go on the wire as Int64
                await self._control["InjectFault"].write_value(ua.DataValue(
                    ua.Variant(0, ua.VariantType.Int32)))
            if int(await self._control["ClearFaults"].read_value()):
                for dev in DEVICES:
                    self.model.inject("clear", dev.asset_id, at_s=self._now())
                self.model.clear_estop()
                await self._control["ClearFaults"].write_value(ua.DataValue(
                    ua.Variant(0, ua.VariantType.Int32)))
            await asyncio.sleep(0.5)
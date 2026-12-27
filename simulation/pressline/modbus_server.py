"""Modbus TCP interface for the press-line simulator.

Exposes the SAME PressLineModel physics as the OPC UA server through a
pymodbus async TCP server: one Modbus unit per device (unit_id 1..8), the
register layout owned by registers.py. Each device re-writes its registers
on its own tick; a device injected with the ``network`` fault stops writing
(connected-but-silent — registers freeze, mirroring the OPC UA semantics).

Uses the pymodbus >= 3.13 SimDevice/SimData API (the legacy datastore
classes are deprecated and scheduled for removal in v4).
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field

from pymodbus.server import ModbusTcpServer
from pymodbus.simulator.simdata import DataType, SimData
from pymodbus.simulator.simdevice import SimDevice

from .model import DEVICES, MODE_AUTO, PressLineModel
from . import registers


def _sim_device(asset_id: str) -> SimDevice:
    """One unit: holding-register blocks per RegSpec + the running coil."""
    regs = registers.REGISTER_MAP[asset_id]
    hr = [
        SimData(
            address=spec.address,
            count=1,
            values=0.0 if spec.data_type == "float32" else 0,
            datatype=(DataType.FLOAT32 if spec.data_type == "float32"
                      else DataType.INT16),
        )
        for spec in regs.values()
    ]
    coil = SimData(address=registers.STATUS_COILS[asset_id],
                   values=False, datatype=DataType.BITS)
    # unused areas still need one entry (pymodbus rejects empty blocks)
    filler_bit = SimData(address=0, values=False, datatype=DataType.BITS)
    filler_reg = SimData(address=0, values=0, datatype=DataType.INT16)
    return SimDevice(
        id=registers.UNIT_IDS[asset_id],
        simdata=([coil], [filler_bit], hr, [filler_reg]),
    )


@dataclass
class PressLineModbusServer:
    """Owns the pymodbus TCP server and the per-device register tick loops."""

    model: PressLineModel
    bind: str = "127.0.0.1"
    port: int = 5020
    _srv: ModbusTcpServer | None = None
    _tasks: list[asyncio.Task] = field(default_factory=list)
    _loop: asyncio.AbstractEventLoop | None = None
    _t0: float = 0.0

    @property
    def url(self) -> str:
        return f"modbus://{self.bind}:{self.port}"

    def _now(self) -> float:
        assert self._loop is not None, "server not started"
        return self._loop.time() - self._t0

    async def start(self) -> None:
        devices = [_sim_device(dev.asset_id) for dev in DEVICES]
        self._srv = ModbusTcpServer(devices, address=(self.bind, self.port))
        await self._srv.serve_forever(background=True)
        self._loop = asyncio.get_running_loop()
        self._t0 = self._loop.time()
        # Seed every device's registers BEFORE the tick loops start: under
        # full-suite load the first tick can be starved long enough for a
        # client to read SimData zeros — which then "change" on the delayed
        # first write. A silent device still gets its ONE seeded image (it
        # never writes again), so its registers freeze deterministically.
        for dev in DEVICES:
            await self._write_device(dev, self._now())
        for dev in DEVICES:
            self._tasks.append(asyncio.create_task(self._tick_device(dev)))

    async def stop(self) -> None:
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks = []
        if self._srv is not None:
            await self._srv.shutdown()
            self._srv = None

    async def _write_device(self, dev, t: float) -> None:
        assert self._srv is not None
        values = self.model.values(dev.asset_id, t)
        mode = self.model.mode(dev.asset_id, t)
        fault = self.model.fault_code(dev.asset_id, t)
        for address, words in registers.encode_values(
                dev.asset_id, values, mode, fault).items():
            await self._srv.context.async_setValues(
                registers.UNIT_IDS[dev.asset_id], 3, address, words)
        await self._srv.context.async_setValues(
            registers.UNIT_IDS[dev.asset_id], 1,
            registers.STATUS_COILS[dev.asset_id], [mode == MODE_AUTO])

    async def _tick_device(self, dev) -> None:
        while True:
            if not self.model.silent(dev.asset_id):
                await self._write_device(dev, self._now())
            await asyncio.sleep(dev.tick_s)
"""Test-path bootstrap + the shared real-OPC-UA press-line fixture.

`oxpecker/tests/` sits inside the oxpecker *subproject* directory whose
own package is `oxpecker/oxpecker/`. pytest's rootdir insertion does not
cover it (the repo root is the nanobot package), so every test module previously
bootstrapped `sys.path` by hand — and only when it remembered. One conftest,
one rule: PYTHONPATH includes the subproject root before any module imports.

Since 0.10.0 the in-memory simulator source is gone: tests that need live
data pull from the REAL press-line OPC UA simulator (simulation/pressline),
started once per session on a background-thread event loop — exactly the
device side a deployed agent connects to.
"""
from __future__ import annotations

import asyncio
import socket
import sys
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

_SUBPROJECT = Path(__file__).resolve().parent.parent   # oxpecker/
if str(_SUBPROJECT) not in sys.path:
    sys.path.insert(0, str(_SUBPROJECT))

# Mirror oxpecker.cli's win32 policy: asyncua/pymodbus drive sockets via
# loop.add_reader/add_writer, which the Windows Proactor loop lacks. Tests
# that spin up in-process OPC UA / Modbus servers hang without this.
if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

import pytest  # noqa: E402

from simulation.pressline.model import DEVICE_BY_ID, PressLineModel  # noqa: E402
from simulation.pressline.server import (  # noqa: E402
    PressLineServer,
    node_id_for,
)


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def pump1_node_map() -> dict[str, str]:
    """OP20 draw-press nodes under the legacy temp/vibration/rpm metric keys.

    Many pre-0.10 tests assert on a `pump1` asset with those three keys; the
    mapping keeps their analytics semantics while every sample now travels
    the real OPC UA path. oil_temp≈48 stays under temp warn=68 and healthy
    slide_vibration≈2.4 under vibration warn=3.0; motor_current (≈100–320 A)
    does NOT fit legacy rpm bands — tests using rpm must widen the band or
    map a different node.
    """
    return {
        "temp": node_id_for("OP20_DrawPress", "OilTemp"),
        "vibration": node_id_for("OP20_DrawPress", "SlideVibration"),
        "rpm": node_id_for("OP20_DrawPress", "MotorCurrent"),
    }


def pump1_source_dict(url: str) -> dict[str, Any]:
    """Config-dict source entry for the pump1 alias mapping above."""
    return {"kind": "opcua", "asset_id": "pump1", "url": url,
            "poll_interval_s": 0.2, "params": {"node_map": pump1_node_map()}}


def device_node_map(asset_id: str) -> dict[str, str]:
    """Full metric→NodeId map of a simulator device, as an HMI would save it."""
    dev = DEVICE_BY_ID[asset_id]
    return {m.key: node_id_for(dev.station, m.browse_name) for m in dev.metrics}


@dataclass
class PressLineFixture:
    """Handle on the session simulator: endpoint + node directory + controls."""

    endpoint: str
    model: PressLineModel
    loop: asyncio.AbstractEventLoop
    node_map: Callable[[str], dict[str, str]]
    inject: Callable[..., None]          # model-level, immediate
    ua_write: Callable[[str, Any], None]  # client write through the real server


@pytest.fixture(scope="session")
def pressline_server():
    """One REAL asyncua press-line server per test session (healthy scenario).

    Runs on a dedicated thread's event loop so tests are free to use
    asyncio.run() / TestClient portals on the main thread. Faults are
    injected per test via the model handle or the writable LineControl
    nodes; tests that mutate device state MUST clear it afterwards
    (`inject("clear", asset)` / ClearFaults=1).
    """
    from asyncua import Client

    port = _free_port()
    model = PressLineModel(scenario="healthy", seed=42)
    srv = PressLineServer(model=model, bind="127.0.0.1", port=port)
    ready = threading.Event()
    errors: list[BaseException] = []

    def _thread_main() -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(srv.start())
        except BaseException as exc:  # noqa: BLE001 — surfaced on the main thread
            errors.append(exc)
            ready.set()
            return
        fixture.loop = loop
        ready.set()
        try:
            loop.run_forever()
        finally:
            loop.run_until_complete(srv.stop())
            loop.close()

    def _inject(kind: str, asset: str = "", duration_s: float = 0.0) -> None:
        t = srv._now()
        model.inject(kind, asset, at_s=t, duration_s=duration_s)

    def _ua_write(node_id: str, value: Any) -> None:
        async def _w() -> None:
            from asyncua import ua
            async with Client(url=fixture.endpoint) as client:
                node = client.get_node(node_id)
                # Python ints default to Int64 on the wire; control nodes
                # are Int32 — coerce to the node's own variant type.
                vt = await node.read_data_type_as_variant_type()
                await node.write_value(ua.DataValue(ua.Variant(value, vt)))
        asyncio.run(_w())

    fixture = PressLineFixture(
        endpoint=srv.endpoint, model=model, loop=None,  # type: ignore[arg-type]
        node_map=device_node_map, inject=_inject, ua_write=_ua_write)
    thread = threading.Thread(target=_thread_main, name="pressline-sim",
                              daemon=True)
    thread.start()
    if not ready.wait(timeout=30):
        raise RuntimeError("press-line simulator did not start within 30 s")
    if errors:
        raise errors[0]
    yield fixture
    fixture.loop.call_soon_threadsafe(fixture.loop.stop)
    thread.join(timeout=15)


@pytest.fixture
def dead_opcua_url() -> str:
    """A REAL connection-failure endpoint: loopback port nobody listens on."""
    return f"opc.tcp://127.0.0.1:{_free_port()}"


@pytest.fixture
def opcua_source_spec(pressline_server):
    """Factory: real SourceSpec(kind=OPCUA) for any simulator device.

    Usage: `spec = opcua_source_spec("press_op20", asset_id="pump1",
    node_map={...})` — defaults to the device's own metric keys.
    """
    from oxpecker.config.model import SourceKind, SourceSpec

    def _make(device_asset: str, *, asset_id: str | None = None,
              node_map: dict[str, str] | None = None,
              poll_interval_s: float = 0.2, url: str | None = None,
              params: dict[str, Any] | None = None) -> SourceSpec:
        p = {"node_map": node_map or device_node_map(device_asset)}
        if params:
            p.update(params)
        return SourceSpec(kind=SourceKind.OPCUA,
                          asset_id=asset_id or device_asset,
                          url=url or pressline_server.endpoint,
                          poll_interval_s=poll_interval_s, params=p)

    return _make


async def collect_window(src, seconds: float = 3.0) -> list[dict[str, Any]]:
    """Warm the poll loop, accumulate `seconds` of live samples, drain them.

    The pull window intentionally overshoots into the near future so the
    straddling sample at the wall-clock cut is not lost (device-clock domain).
    """
    from datetime import datetime, timedelta, UTC
    now = datetime.now(UTC)
    await src.pull(now - timedelta(seconds=1), now + timedelta(seconds=1))
    await asyncio.sleep(seconds)
    end = datetime.now(UTC) + timedelta(seconds=1)
    return await src.pull(end - timedelta(seconds=seconds + 5), end)
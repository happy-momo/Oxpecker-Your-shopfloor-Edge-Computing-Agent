"""Press-line simulator: pure-model unit tests + real-server integration.

The model tests are deterministic pure functions (milliseconds). The server
tests drive the session's REAL asyncua server through a real OPC UA client
and the production OpcUaSource — the same path a deployed agent uses.
"""

from __future__ import annotations

import asyncio
import sys
from datetime import datetime, timedelta, UTC
from pathlib import Path

_HERE = Path(__file__).resolve().parent.parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

from simulation.pressline.model import (  # noqa: E402
    DEVICES,
    FAULT_DIE_CRASH,
    FAULT_ESTOP,
    FAULT_NONE,
    FAULT_OVERHEAT,
    FAULT_WEAR,
    MODE_AUTO,
    MODE_DIE_CHANGE,
    MODE_ESTOP,
    MODE_FAULT,
    MODE_PAUSE,
    STROKE_PERIOD_S,
    PressLineModel,
    story_timeline,
)
from simulation.pressline.server import control_node_id, node_id_for  # noqa: E402

from conftest import collect_window  # noqa: E402


# --------------------------------------------------------------------------- #
# model: stroke waveform, line state machine, fault scenarios
# --------------------------------------------------------------------------- #
def test_stroke_cycle_waveform() -> None:
    m = PressLineModel(scenario="healthy", seed=1)
    # stamping instant (phase 0.55) draws peak current; mid-return is idle-low
    peak = m.values("press_op20", 0.55 * STROKE_PERIOD_S)["motor_current_a"]
    idle = m.values("press_op20", 0.15 * STROKE_PERIOD_S)["motor_current_a"]
    assert peak > 280.0
    assert idle < 150.0
    # the stroke clock repeats line-wide with the 6 s takt
    v1 = m.values("press_op20", 12.0 + 0.55 * STROKE_PERIOD_S)
    v2 = m.values("press_op20", 60.0 + 0.55 * STROKE_PERIOD_S)
    assert abs(v1["motor_current_a"] - v2["motor_current_a"]) < 20.0
    # vibration RMS is stroke-modulated too
    assert (m.values("press_op20", 0.55 * STROKE_PERIOD_S)["slide_vibration"]
            > m.values("press_op20", 0.15 * STROKE_PERIOD_S)["slide_vibration"])


def test_line_state_machine_die_change_and_starvation() -> None:
    m = PressLineModel(scenario="healthy", seed=1)
    m.inject("diechange", "press_op20", at_s=0.0, duration_s=60.0)
    assert m.mode("press_op20", 10.0) == MODE_DIE_CHANGE
    assert m.values("press_op20", 10.0)["cycle_time_s"] == 0.0
    # downstream stations starve while the lead press is down
    assert m.upstream_blocked("press_op30", 10.0)
    assert m.mode("robot_out", 10.0) == MODE_PAUSE
    # upstream (destacker) keeps its own cycle
    assert not m.upstream_blocked("destacker", 10.0)
    # after the window the line returns to Auto
    assert m.mode("press_op20", 61.0) == MODE_AUTO
    assert m.values("press_op20", 61.0)["cycle_time_s"] > 0.0


def test_estop_stops_the_whole_line() -> None:
    m = PressLineModel(scenario="healthy", seed=1)
    m.inject("estop", at_s=0.0, duration_s=30.0)
    assert m.estopped(10.0)
    for dev in DEVICES:
        assert m.mode(dev.asset_id, 10.0) == MODE_ESTOP
        assert m.fault_code(dev.asset_id, 10.0) == FAULT_ESTOP
    assert m.values("press_op20", 10.0)["cycle_time_s"] == 0.0
    assert m.values("press_op20", 10.0)["oil_pressure_bar"] < 5.0
    m.clear_estop()
    assert not m.estopped(10.0)


def test_wear_ramp_and_crash_and_overheat() -> None:
    m = PressLineModel(scenario="healthy", seed=1)
    base_vib = m.values("press_op20", 0.1)["slide_vibration"]
    m.inject("wear", "press_op20", at_s=0.0)
    # ramp: +2.6 mm/s at full wear (240 s), keeps creeping afterwards
    late = m.values("press_op20", 300.1)["slide_vibration"]
    assert late > base_vib + 2.0
    assert m.fault_code("press_op20", 300.0) == FAULT_WEAR

    m.inject("crash", "press_op30", at_s=0.0)
    peak = m.values("press_op30", 0.55 * STROKE_PERIOD_S)["motor_current_a"]
    healthy_peak = PressLineModel(scenario="healthy", seed=1).values(
        "press_op30", 0.55 * STROKE_PERIOD_S)["motor_current_a"]
    assert peak > healthy_peak + 40.0  # per-stroke impact spike
    assert m.mode("press_op30", 1.0) == MODE_FAULT
    assert m.fault_code("press_op30", 1.0) == FAULT_DIE_CRASH

    m.inject("overheat", "robot_out", at_s=0.0)
    assert m.values("robot_out", 5.0)["temp"] > 90.0
    assert m.fault_code("robot_out", 5.0) == FAULT_OVERHEAT

    m.inject("clear", "press_op20", at_s=400.0)
    assert m.fault_code("press_op20", 401.0) == FAULT_NONE


def test_network_fault_silences_device() -> None:
    m = PressLineModel(scenario="healthy", seed=1)
    assert not m.silent("press_op50")
    m.inject("network", "press_op50", at_s=0.0)
    assert m.silent("press_op50")
    m.inject("clear", "press_op50", at_s=1.0)
    assert not m.silent("press_op50")


def test_story_timeline_advances() -> None:
    events = story_timeline()
    assert events[0].kind == "diechange" and events[0].asset == "press_op40"
    assert events[0].at_s == 0.0 and events[0].duration_s == 600.0
    m = PressLineModel(scenario="story", seed=42)
    # t+0: OP40 in planned die change, everything else Auto
    assert m.die_changing("press_op40", 5.0)
    assert m.mode("press_op20", 5.0) == MODE_AUTO
    # t+150: OP30 chipping started, OP20 wear ramping
    assert m.fault_code("press_op30", 160.0) == FAULT_DIE_CRASH
    assert m.fault_code("press_op20", 160.0) == FAULT_WEAR
    # t+240: robot servo overheat
    assert m.fault_code("robot_out", 250.0) == FAULT_OVERHEAT


def test_seed_reproducible_and_varies() -> None:
    a = PressLineModel(scenario="healthy", seed=11)
    b = PressLineModel(scenario="healthy", seed=11)
    c = PressLineModel(scenario="healthy", seed=99)
    ts = [i * 0.7 for i in range(20)]
    va = [a.values("press_op20", t)["oil_temp"] for t in ts]
    vb = [b.values("press_op20", t)["oil_temp"] for t in ts]
    vc = [c.values("press_op20", t)["oil_temp"] for t in ts]
    assert va == vb
    assert va != vc


# --------------------------------------------------------------------------- #
# server: real address space, SourceTimestamp semantics, injection nodes
# --------------------------------------------------------------------------- #
def test_server_nodes_readable_with_units(pressline_server) -> None:
    from asyncua import Client

    async def run():
        async with Client(url=pressline_server.endpoint) as client:
            node = client.get_node(node_id_for("OP20_DrawPress", "SlideVibration"))
            dv = await node.read_data_value()
            assert isinstance(dv.Value.Value, float)
            assert dv.SourceTimestamp is not None
            age = (datetime.now(UTC) - dv.SourceTimestamp).total_seconds()
            assert age < 5.0, "1 s-tick device must carry a fresh SourceTimestamp"
            # EngineeringUnit property is what discovery.py reads back
            props = await node.get_properties()
            units = {await p.read_browse_name(): await p.read_value() for p in props}
            names = {n.Name for n in units}
            assert "EngineeringUnit" in names
            unit_val = next(v for k, v in units.items() if k.Name == "EngineeringUnit")
            assert unit_val == "mm/s"
            # SICAR-style status words exist per station
            mode = await client.get_node(
                node_id_for("OP20_DrawPress", "Mode")).read_value()
            assert mode == MODE_AUTO
    asyncio.run(run())


def test_slow_tick_device_coverage_gap(opcua_source_spec) -> None:
    """OP50's 1.5 s PLC tick vs 1 Hz expectation → sub-unity unique coverage."""
    from oxpecker.analytics import analyze
    from oxpecker.config.model import AssetSpec, MetricSpec
    from oxpecker.ingest import create_source

    asset = AssetSpec(asset_id="press_op50", name="OP50", window_s=60,
                      sample_freq_s=1.0,
                      metrics=[MetricSpec(key="slide_vibration", unit="mm/s",
                                          warn_max=4.0, crit_max=6.0)])
    spec = opcua_source_spec("press_op50", poll_interval_s=0.5,
                             node_map={"slide_vibration": node_id_for(
                                 "OP50_RestrikePress", "SlideVibration")})
    src = create_source(spec)

    async def run():
        try:
            return await collect_window(src, seconds=6.0)
        finally:
            await src.aclose()
    samples = asyncio.run(run())
    assert samples
    snap = analyze(asset, samples, source="opcua")
    # device re-stamps every 1.5 s → unique-timestamp coverage ≈ 2/3, never 1.0
    assert snap.coverage < 0.9


def test_control_nodes_inject_and_clear(pressline_server) -> None:
    """Write InjectFault through a real client; the device goes critical,
    ClearFaults restores it — the runtime fault path the HMI demo uses."""
    from asyncua import Client, ua

    async def _write(node, value):
        # Int32 control nodes reject the default Int64 wire type of Python ints
        vt = await node.read_data_type_as_variant_type()
        await node.write_value(ua.DataValue(ua.Variant(value, vt)))

    async def _read_until(node, ok, timeout_s=15.0):
        # The control poll (0.5 s) and the station tick (1.0 s) are
        # independent loops — a fixed sleep races them on slow CI runners.
        deadline = asyncio.get_running_loop().time() + timeout_s
        while True:
            value = await node.read_value()
            if ok(value) or asyncio.get_running_loop().time() >= deadline:
                return value
            await asyncio.sleep(0.25)

    async def run():
        async with Client(url=pressline_server.endpoint) as client:
            await _write(client.get_node(control_node_id("InjectAsset")), "robot_out")
            await _write(client.get_node(control_node_id("InjectFault")), 301)
            temp = await _read_until(client.get_node(
                node_id_for("OP60_UnloadRobot", "ServoTemp")), lambda v: v > 90.0)
            assert temp > 90.0
            fault = await client.get_node(
                node_id_for("OP60_UnloadRobot", "FaultCode")).read_value()
            assert fault == FAULT_OVERHEAT
            # the injection node auto-resets after applying
            assert await client.get_node(control_node_id("InjectFault")).read_value() == 0
            await _write(client.get_node(control_node_id("ClearFaults")), 1)
            temp2 = await _read_until(client.get_node(
                node_id_for("OP60_UnloadRobot", "ServoTemp")), lambda v: v < 70.0)
            assert temp2 < 70.0
    try:
        asyncio.run(run())
    finally:
        pressline_server.inject("clear", "robot_out")


def test_network_injection_stalls_source_timestamp(pressline_server) -> None:
    from asyncua import Client

    async def run():
        async with Client(url=pressline_server.endpoint) as client:
            node = client.get_node(node_id_for("OP50_RestrikePress", "SlideVibration"))
            ts1 = (await node.read_data_value()).SourceTimestamp
            pressline_server.inject("network", "press_op50")
            await asyncio.sleep(2.5)
            ts2 = (await node.read_data_value()).SourceTimestamp
            # connected-but-silent: value stays, timestamp stops advancing
            assert ts2 == ts1
    try:
        asyncio.run(run())
    finally:
        pressline_server.inject("clear", "press_op50")


def test_opcua_source_pulls_real_window(opcua_source_spec) -> None:
    """The production connector against the simulator: samples, metrics, ts."""
    from oxpecker.ingest import create_source

    src = create_source(opcua_source_spec("press_op20"))

    async def run():
        try:
            return await collect_window(src, seconds=2.0)
        finally:
            await src.aclose()
    samples = asyncio.run(run())
    assert len(samples) >= 5
    keys = {"slide_vibration", "oil_temp", "motor_current_a", "cycle_time_s",
            "oil_pressure_bar"}
    for s in samples:
        assert keys <= set(s)
        assert datetime.fromisoformat(s["ts"]).tzinfo is not None
    newest = max(datetime.fromisoformat(s["ts"]) for s in samples)
    assert (datetime.now(UTC) - newest) < timedelta(seconds=5)


def test_discovery_scans_simulator_units(pressline_server) -> None:
    """discovery.py browses the address space and reads back EngineeringUnit."""
    from oxpecker.ingest.discovery import scan_opcua

    async def run():
        return await scan_opcua(pressline_server.endpoint, {}, {}, timeout_s=10.0)
    points = asyncio.run(run())
    by_ref = {p.ref: p for p in points}
    vib = by_ref[node_id_for("OP20_DrawPress", "SlideVibration")]
    assert vib.evidence["engineering_unit"] == "mm/s"
    assert vib.value_type == "float"  # OPC UA Double maps to "float" in discovery
    assert "OP20" in vib.path
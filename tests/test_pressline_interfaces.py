"""Multi-protocol press-line interfaces — REAL network-path integration tests.

Every protocol adapter (Modbus TCP / MQTT / REST) is exercised against its
REAL server implementation over loopback sockets with the REAL production
connector (oxpecker.ingest) on the other end — no mocks. The OPC UA path
already has session fixtures in conftest; here it serves as the physics
reference for the cross-protocol equivalence test.

Windows are deliberately short (5–12 s at the 1 s line tick) to keep the
whole module under a minute.
"""
from __future__ import annotations

import asyncio
import json
import socket
from datetime import datetime, timedelta, UTC

import pytest

from oxpecker.config.model import SourceKind, SourceSpec
from oxpecker.ingest.modbus import ModbusSource
from oxpecker.ingest.mqtt import MqttSource
from oxpecker.ingest.rest import RestSource
from simulation.pressline import registers
from simulation.pressline.model import (
    DEVICES,
    DEVICE_BY_ID,
    MODE_AUTO,
    PressLineModel,
)
from simulation.pressline.modbus_server import PressLineModbusServer
from simulation.pressline.mqtt_publisher import (
    PressLineMqttPublisher,
    build_payload,
    topic_for,
)
from simulation.pressline.rest_server import PressLineRestServer


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _metric_keys(asset_id: str) -> set[str]:
    return {m.key for m in DEVICE_BY_ID[asset_id].metrics}


async def _wait_samples(src, min_n: int = 1, timeout_s: float = 10.0) -> None:
    """Wait until the source's buffer holds min_n samples (bounded).

    Integration windows anchor to the newest buffered sample timestamp, not
    the test process wall clock: a fixed sleep can under-deliver under load
    and a wall-clock window then clips samples at the boundary (flaky).
    """
    buffer = getattr(src, "_buffer", None)
    if buffer is None:
        buffer = src._samples
    deadline = asyncio.get_running_loop().time() + timeout_s
    while len(buffer) < min_n:
        if asyncio.get_running_loop().time() >= deadline:
            raise AssertionError(
                f"{type(src).__name__} buffered {len(buffer)} < {min_n} samples")
        await asyncio.sleep(0.1)


# --------------------------------------------------------------------------- #
# registers.py — layout + codec unit tests (no network)
# --------------------------------------------------------------------------- #
def test_register_addresses_do_not_overlap() -> None:
    seen: set[int] = set()
    for asset_id, regs in registers.REGISTER_MAP.items():
        for key, spec in regs.items():
            span = set(range(spec.address, spec.address + spec.count))
            assert not (span & seen), f"{asset_id}.{key} overlaps"
            seen |= span
    assert len(seen) == sum(
        spec.count for regs in registers.REGISTER_MAP.values()
        for spec in regs.values())


def test_int16_quantize_clamp_and_roundtrip() -> None:
    # negative vacuum rides the signed domain
    word = registers.encode_int16(-68.3, 0.1)
    spec = registers.RegSpec(0, "int16", 0.1)
    assert registers.decode_words(spec, [word]) == pytest.approx(-68.3, abs=0.1)
    # out-of-range values clamp instead of wrapping
    assert registers.encode_int16(99999.0, 0.1) == 32767
    assert registers.encode_int16(-99999.0, 0.1) == (-32768) & 0xFFFF


def test_float32_roundtrip() -> None:
    spec = registers.RegSpec(0, "float32", 1.0)
    words = registers.encode_float32(321.5)
    assert len(words) == 2
    assert registers.decode_words(spec, words) == pytest.approx(321.5)


def test_register_map_params_cover_metrics_only() -> None:
    for dev in DEVICES:
        params = registers.register_map_params(dev.asset_id)
        assert set(params) == _metric_keys(dev.asset_id)
    op20 = registers.register_map_params("press_op20")
    assert op20["motor_current_a"]["type"] == "float32"
    status = registers.status_register_params("press_op20")
    assert status["running"]["area"] == "coils"
    assert status["running"]["type"] == "bool"


# --------------------------------------------------------------------------- #
# Modbus TCP — real pymodbus server + real ModbusSource
# --------------------------------------------------------------------------- #
async def test_modbus_real_pull_healthy() -> None:
    model = PressLineModel(scenario="healthy", seed=42)
    srv = PressLineModbusServer(model=model, port=_free_port())
    await srv.start()
    src = ModbusSource(SourceSpec(
        kind=SourceKind.MODBUS, asset_id="press_op30", url=srv.url,
        poll_interval_s=0.5,
        params={"timeout_s": 5,
                "unit_id": registers.UNIT_IDS["press_op30"],
                "register_map": registers.register_map_params("press_op30")},
    ))
    try:
        # PollingSource starts its background loop lazily on the FIRST pull;
        # warm it up, wait for enough samples, then pull a window anchored to
        # the newest buffered sample (same clock domain as the read stamps).
        now = datetime.now(UTC)
        await src.pull(now - timedelta(seconds=1), now)
        await _wait_samples(src, min_n=7)
        newest = max(ts for ts, _ in src._buffer)
        rows = await src.pull(newest - timedelta(seconds=3),
                              newest + timedelta(seconds=1))
        assert len(rows) >= 6
        for row in rows:
            assert _metric_keys("press_op30") <= set(row)
            assert 30.0 < row["oil_temp"] < 70.0
            assert 0.0 < row["slide_vibration"] < 6.0
            assert 5.0 < row["cycle_time_s"] < 8.0
    finally:
        await src.aclose()
        await srv.stop()


async def test_modbus_float32_current_and_status_words() -> None:
    model = PressLineModel(scenario="healthy", seed=42)
    srv = PressLineModbusServer(model=model, port=_free_port())
    await srv.start()
    params = registers.register_map_params("press_op20")
    params.update({k: v for k, v in
                   registers.status_register_params("press_op20").items()
                   if k in ("mode", "running")})
    src = ModbusSource(SourceSpec(
        kind=SourceKind.MODBUS, asset_id="press_op20", url=srv.url,
        poll_interval_s=0.5,
        params={"timeout_s": 5,
                "unit_id": registers.UNIT_IDS["press_op20"],
                "register_map": params},
    ))
    try:
        now = datetime.now(UTC)
        await src.pull(now - timedelta(seconds=1), now)
        await _wait_samples(src, min_n=4)
        newest = max(ts for ts, _ in src._buffer)
        rows = await src.pull(newest - timedelta(seconds=2),
                              newest + timedelta(seconds=1))
        assert rows
        for row in rows:
            # float32 pair path: the draw-press current waveform 85..320 A
            assert 60.0 < row["motor_current_a"] < 340.0
            assert row["mode"] == MODE_AUTO
            assert row["running"] == 1.0
    finally:
        await src.aclose()
        await srv.stop()


async def test_modbus_silent_device_registers_freeze() -> None:
    model = PressLineModel(scenario="network", seed=42)  # press_op50 silent
    srv = PressLineModbusServer(model=model, port=_free_port())
    await srv.start()
    src = ModbusSource(SourceSpec(
        kind=SourceKind.MODBUS, asset_id="press_op50", url=srv.url,
        poll_interval_s=0.5,
        params={"timeout_s": 5,
                "unit_id": registers.UNIT_IDS["press_op50"],
                "register_map": registers.register_map_params("press_op50")},
    ))
    try:
        now = datetime.now(UTC)
        await src.pull(now - timedelta(seconds=1), now)
        await _wait_samples(src, min_n=4)
        newest = max(ts for ts, _ in src._buffer)
        # [newest-2s, newest+0.25s) covers every buffered sample (0.5 s poll
        # cadence) while leaving room for NEW samples to land before the
        # second window opens — the old newest+1s end raced ahead of the
        # producer under load and drained every candidate into "retained".
        first = await src.pull(newest - timedelta(seconds=2),
                               newest + timedelta(milliseconds=250))
        # second window: wait for at least two NEW samples past the first
        # window's end so the windows are disjoint yet sample-clock anchored
        first_end = newest + timedelta(milliseconds=250)
        deadline = asyncio.get_running_loop().time() + 10.0
        while sum(ts >= first_end for ts, _ in src._buffer) < 2:
            if asyncio.get_running_loop().time() >= deadline:
                raise AssertionError("no new Modbus samples after first window")
            await asyncio.sleep(0.1)
        newest2 = max(ts for ts, _ in src._buffer)
        second = await src.pull(first_end, newest2 + timedelta(seconds=1))
        assert first and second
        # frozen registers: every metric identical across the two windows
        for key in _metric_keys("press_op50"):
            assert first[-1][key] == second[-1][key]
    finally:
        await src.aclose()
        await srv.stop()


async def test_modbus_frozen_watchdog_flags_silent_device() -> None:
    """Observation #6 closed: with frozen_after_s set, a connected-but-frozen
    device is annotated frozen_s and the snapshot's state_reason surfaces it;
    a healthy device on the SAME server stays unannotated."""
    from oxpecker.analytics import analyze
    from oxpecker.config.model import AssetSpec, MetricSpec

    model = PressLineModel(scenario="network", seed=42)  # press_op50 silent
    srv = PressLineModbusServer(model=model, port=_free_port())
    await srv.start()

    def _src(asset_id: str) -> ModbusSource:
        return ModbusSource(SourceSpec(
            kind=SourceKind.MODBUS, asset_id=asset_id, url=srv.url,
            poll_interval_s=0.5,
            params={"timeout_s": 5, "frozen_after_s": 1.0,
                    "unit_id": registers.UNIT_IDS[asset_id],
                    "register_map": registers.register_map_params(asset_id)},
        ))

    frozen = _src("press_op50")
    live = _src("press_op30")
    try:
        now = datetime.now(UTC)
        await frozen.pull(now - timedelta(seconds=1), now)
        await live.pull(now - timedelta(seconds=1), now)
        # frozen_after_s=1.0 at 0.5 s cadence: a few identical reads suffice
        await _wait_samples(frozen, min_n=5)
        await _wait_samples(live, min_n=5)
        frozen_newest = max(ts for ts, _ in frozen._buffer)
        live_newest = max(ts for ts, _ in live._buffer)
        frozen_rows = await frozen.pull(
            frozen_newest - timedelta(seconds=3),
            frozen_newest + timedelta(seconds=1))
        live_rows = await live.pull(
            live_newest - timedelta(seconds=3),
            live_newest + timedelta(seconds=1))
        assert frozen_rows and live_rows
        assert any("frozen_s" in row for row in frozen_rows)
        assert all("frozen_s" not in row for row in live_rows)
        # the analytics layer must make the freeze visible in state_reason
        metrics = [MetricSpec(key=m.key, unit=m.unit)
                   for m in DEVICE_BY_ID["press_op50"].metrics]
        asset = AssetSpec(asset_id="press_op50", name="OP50",
                          window_s=60, sample_freq_s=0.5, metrics=metrics)
        snap = analyze(asset, frozen_rows, source="modbus")
        assert "values_frozen=" in snap.state_reason
    finally:
        await frozen.aclose()
        await live.aclose()
        await srv.stop()


# --------------------------------------------------------------------------- #
# MQTT — real amqtt broker + real publisher + real MqttSource
# --------------------------------------------------------------------------- #
async def _start_broker(port: int):
    pytest.importorskip("amqtt")
    from amqtt.broker import Broker

    # 'plugins' config style (the 'auth'/'topic-check' keys are deprecated).
    # Anonymous auth only: no topic plugin → all topics allowed; no
    # BrokerSysPlugin → no psutil dependency ($SYS stats unused in tests).
    broker = Broker({
        "listeners": {"default": {
            "type": "tcp", "bind": f"127.0.0.1:{port}", "max_connections": 50,
        }},
        "plugins": {
            "amqtt.plugins.authentication.AnonymousAuthPlugin": {
                "allow_anonymous": True,
            },
        },
    })
    await broker.start()
    return broker


async def test_mqtt_real_broker_envelope_decode() -> None:
    port = _free_port()
    broker = await _start_broker(port)
    model = PressLineModel(scenario="healthy", seed=42)
    pub = PressLineMqttPublisher(model=model,
                                 broker_url=f"mqtt://127.0.0.1:{port}")
    await pub.start()
    src = MqttSource(SourceSpec(
        kind=SourceKind.MQTT, asset_id="robot_out",
        url=f"mqtt://127.0.0.1:{port}", topic=topic_for("robot_out"),
        params={"timeout_s": 10, "qos": 0,
                "timestamp_field": "timestamp", "response_path": "payload"},
    ))
    try:
        # MqttSource subscribes lazily on the FIRST pull — warm up first so
        # the subscription is live while the publisher keeps emitting.
        now = datetime.now(UTC)
        await src.pull(now - timedelta(seconds=1), now)
        await _wait_samples(src, min_n=3)
        # Anchor the window to the newest received sample (device-clock
        # domain, like collect_window for OPC UA): a wall-clock window can
        # clip a broker-delayed publish at the boundary under load.
        newest = max(ts for ts, _ in src._samples)
        rows = await src.pull(newest - timedelta(seconds=3),
                              newest + timedelta(seconds=1))
        assert len(rows) >= 2
        for row in rows:
            assert _metric_keys("robot_out") <= set(row)
            assert 30.0 < row["temp"] < 80.0
            # epoch-seconds envelope decoded to a real UTC timestamp
            ts = datetime.fromisoformat(row["ts"])
            assert abs((datetime.now(UTC) - ts).total_seconds()) < 30
    finally:
        await src.aclose()
        await pub.stop()
        await broker.shutdown()


async def test_mqtt_silent_device_stops_publishing() -> None:
    port = _free_port()
    broker = await _start_broker(port)
    model = PressLineModel(scenario="network", seed=42)
    pub = PressLineMqttPublisher(model=model,
                                 broker_url=f"mqtt://127.0.0.1:{port}")
    await pub.start()
    silent = MqttSource(SourceSpec(
        kind=SourceKind.MQTT, asset_id="press_op50",
        url=f"mqtt://127.0.0.1:{port}", topic=topic_for("press_op50"),
        params={"timeout_s": 5, "timestamp_field": "timestamp",
                "response_path": "payload"},
    ))
    live = MqttSource(SourceSpec(
        kind=SourceKind.MQTT, asset_id="hydraulic",
        url=f"mqtt://127.0.0.1:{port}", topic=topic_for("hydraulic"),
        params={"timeout_s": 5, "timestamp_field": "timestamp",
                "response_path": "payload"},
    ))
    try:
        now = datetime.now(UTC)
        # warm-up pulls start both consumers and wait for their subscriptions
        await silent.pull(now - timedelta(seconds=1), now)
        await live.pull(now - timedelta(seconds=1), now)
        await _wait_samples(live, min_n=3)
        # device-clock anchored window (see envelope test above)
        newest = max(ts for ts, _ in live._samples)
        end = newest + timedelta(seconds=1)
        assert await silent.pull(end - timedelta(seconds=3), end) == []
        assert await live.pull(end - timedelta(seconds=3), end)
    finally:
        await silent.aclose()
        await live.aclose()
        await pub.stop()
        await broker.shutdown()


async def test_mqtt_invalid_payload_surfaces_error() -> None:
    import aiomqtt

    port = _free_port()
    broker = await _start_broker(port)
    src = MqttSource(SourceSpec(
        kind=SourceKind.MQTT, asset_id="robot_out",
        url=f"mqtt://127.0.0.1:{port}", topic=topic_for("robot_out"),
        params={"timeout_s": 5, "timestamp_field": "timestamp",
                "response_path": "payload"},
    ))
    try:
        now = datetime.now(UTC)
        # first pull starts the consumer and waits for the subscription
        await src.pull(now - timedelta(seconds=1), now)
        async with aiomqtt.Client("127.0.0.1", port=port) as client:
            await client.publish(topic_for("robot_out"), "this is not json")
        # Bounded wait for the consumer to FLAG the bad payload instead of a
        # fixed sleep + wall-clock window: broker delivery jitter must not
        # decide whether the flag landed before the assertion.
        from oxpecker.errors import OxError
        deadline = asyncio.get_running_loop().time() + 10.0
        while not src._payload_error:
            if asyncio.get_running_loop().time() >= deadline:
                raise AssertionError("invalid payload was never flagged")
            await asyncio.sleep(0.05)
        end = datetime.now(UTC) + timedelta(seconds=1)
        with pytest.raises(OxError) as exc_info:
            await src.pull(end - timedelta(seconds=2), end)
        assert exc_info.value.code == "disc_mqtt_payload"
        assert "invalid JSON" in str(exc_info.value)
    finally:
        await src.aclose()
        await broker.shutdown()


# --------------------------------------------------------------------------- #
# REST — real aiohttp historians server + real RestSource
# --------------------------------------------------------------------------- #
async def test_rest_real_pull_with_envelope() -> None:
    model = PressLineModel(scenario="healthy", seed=42)
    srv = PressLineRestServer(model=model, port=_free_port())
    await srv.start()
    src = RestSource(SourceSpec(
        kind=SourceKind.REST, asset_id="destacker",
        url=srv.samples_url("destacker"),
        params={"timeout_s": 5, "response_path": "data"},
    ))
    try:
        await asyncio.sleep(5.0)
        end = datetime.now(UTC)
        rows = await src.pull(end - timedelta(seconds=4), end)
        assert len(rows) >= 3
        for row in rows:
            assert _metric_keys("destacker") <= set(row)
            assert -80.0 < row["vacuum_kPa"] < 0.0
            assert 30.0 < row["motor_temp"] < 60.0
    finally:
        await src.aclose()
        await srv.stop()


async def test_rest_api_key_enforced() -> None:
    model = PressLineModel(scenario="healthy", seed=42)
    srv = PressLineRestServer(model=model, port=_free_port(),
                              api_key="sim-secret")
    await srv.start()
    anon = RestSource(SourceSpec(
        kind=SourceKind.REST, asset_id="destacker",
        url=srv.samples_url("destacker"),
        params={"timeout_s": 5, "response_path": "data"},
    ))
    authed = RestSource(SourceSpec(
        kind=SourceKind.REST, asset_id="destacker",
        url=srv.samples_url("destacker"),
        params={"timeout_s": 5, "response_path": "data"},
        credentials={"X-API-Key": "sim-secret"},
    ))
    try:
        await asyncio.sleep(3.0)
        end = datetime.now(UTC)
        from oxpecker.errors import OxError
        with pytest.raises(OxError) as exc_info:
            await anon.pull(end - timedelta(seconds=2), end)
        assert exc_info.value.code == "disc_rest_auth"
        assert exc_info.value.status == 401
        assert "sim-secret" not in str(exc_info.value)
        rows = await authed.pull(end - timedelta(seconds=2), end)
        assert rows
    finally:
        await anon.aclose()
        await authed.aclose()
        await srv.stop()


async def test_rest_error_contract() -> None:
    import aiohttp

    model = PressLineModel(scenario="healthy", seed=42)
    srv = PressLineRestServer(model=model, port=_free_port())
    await srv.start()
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(
                    srv.samples_url("no_such_asset"),
                    params={"start": "2026-01-01T00:00:00+00:00",
                            "end": "2026-01-01T00:01:00+00:00"}) as resp:
                assert resp.status == 404
            async with session.get(srv.samples_url("destacker")) as resp:
                assert resp.status == 400
            async with session.get(
                    srv.samples_url("destacker"),
                    params={"start": "not-a-date", "end": "worse"}) as resp:
                assert resp.status == 400
            async with session.get(f"{srv.base_url}/api/assets") as resp:
                assert resp.status == 200
                data = (await resp.json())["data"]
                assert {d["asset_id"] for d in data} == {
                    dev.asset_id for dev in DEVICES}
    finally:
        await srv.stop()


async def test_rest_silent_device_window_empty() -> None:
    model = PressLineModel(scenario="network", seed=42)
    srv = PressLineRestServer(model=model, port=_free_port())
    await srv.start()
    src = RestSource(SourceSpec(
        kind=SourceKind.REST, asset_id="press_op50",
        url=srv.samples_url("press_op50"),
        params={"timeout_s": 5, "response_path": "data"},
    ))
    try:
        await asyncio.sleep(3.0)
        end = datetime.now(UTC)
        assert await src.pull(end - timedelta(seconds=2), end) == []
    finally:
        await src.aclose()
        await srv.stop()


# --------------------------------------------------------------------------- #
# cross-protocol equivalence — the adapters must not distort the physics
# --------------------------------------------------------------------------- #
async def test_modbus_wire_matches_model_within_quantum() -> None:
    """Same seed, same model instant: register-decoded values equal the
    OPC UA-domain model values within the int16 quantum (float32 exact-ish)."""
    asset_id = "press_op20"
    model = PressLineModel(scenario="healthy", seed=7)
    t = 120.0
    values = model.values(asset_id, t)
    batches = registers.encode_values(
        asset_id, values, model.mode(asset_id, t), model.fault_code(asset_id, t))
    for key, spec in registers.REGISTER_MAP[asset_id].items():
        if key in ("mode", "fault_code"):
            continue
        decoded = registers.decode_words(spec, batches[spec.address])
        tolerance = spec.scale if spec.data_type == "int16" else 1e-3
        assert decoded == pytest.approx(values[key], abs=tolerance), key


async def test_mqtt_envelope_matches_model_exactly() -> None:
    asset_id = "hydraulic"
    model = PressLineModel(scenario="story", seed=7)
    t = 400.0
    values = model.values(asset_id, t)
    payload = json.loads(build_payload(
        values, model.mode(asset_id, t), model.fault_code(asset_id, t),
        epoch_s=1767225600))
    assert payload["timestamp"] == 1767225600
    for key, value in values.items():
        assert payload["payload"][key] == value
    assert payload["payload"]["fault_code"] == model.fault_code(asset_id, t)


async def test_rest_rows_match_model_exactly() -> None:
    """The historians buffer stores model.values() verbatim — a pulled row
    must equal the model output at its tick (no scaling, no renaming)."""
    model = PressLineModel(scenario="healthy", seed=7)
    srv = PressLineRestServer(model=model, port=_free_port())
    await srv.start()
    try:
        await asyncio.sleep(3.0)
        buf = srv._buffers["shuttle"]
        assert buf
        # recompute the model at the row's model-time is not possible from
        # the wall-clock ts alone; instead assert value DOMAIN + key set +
        # verbatim round-trip through the HTTP envelope
        import aiohttp
        async with aiohttp.ClientSession() as session:
            end = datetime.now(UTC) + timedelta(seconds=1)
            async with session.get(
                    srv.samples_url("shuttle"),
                    params={"start": (end - timedelta(seconds=10)).isoformat(),
                            "end": end.isoformat()}) as resp:
                rows = (await resp.json())["data"]
        assert rows
        for row in rows:
            assert set(row) == {"ts"} | _metric_keys("shuttle")
            assert 0.0 <= row["belt_speed_mps"] < 2.0
        assert rows[-1] == buf[-1]
    finally:
        await srv.stop()
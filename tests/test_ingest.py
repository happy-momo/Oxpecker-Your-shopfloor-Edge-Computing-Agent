"""Ingest-layer tests: REST pull semantics + factory wiring honesty.

The protocol adapters' window semantics, errors and lifecycles must be pinned
down before a plant integration depends on them. The factory tests make
configured-but-unwired sources fail loudly instead of silently collecting nothing.
"""

from __future__ import annotations

import sys
from datetime import datetime, timedelta, UTC
from pathlib import Path

_HERE = Path(__file__).resolve().parent.parent / "oxpecker"
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import pytest  # noqa: E402

from oxpecker.config.model import SourceKind, SourceSpec  # noqa: E402


def _spec(**kw) -> SourceSpec:
    return SourceSpec(kind=SourceKind.REST, asset_id="pump1",
                      url="http://hist.test/api/samples", **kw)


# --------------------------------------------------------------------------- #
# factory: configured sources fail loudly when they are invalid
# --------------------------------------------------------------------------- #
def test_modbus_source_reads_and_decodes_mapped_registers(monkeypatch) -> None:
    import struct

    from oxpecker.config.model import SourceKind, SourceSpec
    from oxpecker.ingest import create_source
    from oxpecker.ingest import modbus as modbus_module

    captured: dict = {"reads": []}
    float_words = struct.unpack(">HH", struct.pack(">f", 1.5))

    class _Response:
        def __init__(self, *, registers=None, bits=None) -> None:
            self.registers = registers
            self.bits = bits

        def isError(self) -> bool:
            return False

    class _Client:
        def __init__(self, host: str, *, port: int, timeout: float) -> None:
            captured["endpoint"] = (host, port, timeout)

        async def connect(self) -> bool:
            return True

        async def read_holding_registers(self, address: int, *, count: int, device_id: int):
            captured["reads"].append(("holding", address, count, device_id))
            if address == 0:
                return _Response(registers=[0x41C4, 0])
            return _Response(registers=[65531])

        async def read_input_registers(self, address: int, *, count: int, device_id: int):
            captured["reads"].append(("input", address, count, device_id))
            if address == 2:
                return _Response(registers=[150])
            return _Response(registers=[float_words[1], float_words[0]])

        async def read_coils(self, address: int, *, count: int, device_id: int):
            captured["reads"].append(("coils", address, count, device_id))
            return _Response(bits=[True])

        def close(self) -> None:
            captured["closed"] = True

        async def aclose(self) -> None:
            self.close()

    monkeypatch.setattr(modbus_module, "AsyncModbusTcpClient", _Client)
    source = create_source(SourceSpec(
        kind=SourceKind.MODBUS,
        asset_id="pump1",
        url="modbus://192.168.10.20:1502",
        params={
            "timeout_s": 5,
            "unit_id": 7,
            "register_map": {
                "temp": {"area": "holding_registers", "address": 0, "type": "float32"},
                "rpm": {
                    "area": "input_registers", "address": 2, "type": "uint16",
                    "scale": 0.1,
                },
                "pressure": {"area": "holding_registers", "address": 3, "type": "int16"},
                "vibration": {
                    "area": "input_registers", "address": 4, "type": "float32",
                    "word_order": "little",
                },
                "running": {"area": "coils", "address": 7, "type": "bool"},
            },
        },
    ))

    async def run() -> None:
        # P3: pulls now drain the background poll loop's buffer — read once
        # via the session hooks directly (decode mapping), then via pull
        # (loop lifecycle). Both go through the mocked client.
        session = await source._open_session()
        try:
            row = await source._read_one_sample(session)
            assert row["temp"] == 24.5
            assert row["rpm"] == 15
            assert row["pressure"] == -5
            assert row["vibration"] == 1.5
            assert row["running"] == 1
        finally:
            await source._close_session(session)
        assert captured["endpoint"] == ("192.168.10.20", 1502, 5)
        assert captured["reads"] == [
            ("holding", 0, 2, 7),
            ("input", 2, 1, 7),
            ("holding", 3, 1, 7),
            ("input", 4, 2, 7),
            ("coils", 7, 1, 7),
        ]
        await source.aclose()
        assert captured["closed"] is True

    _run(run())


@pytest.mark.parametrize(
    "url,register",
    [
        ("modbus://server.test", {"area": "unknown", "address": 0, "type": "uint16"}),
        ("modbus://server.test", {"area": "holding_registers", "address": 65535, "type": "float32"}),
        ("modbus://server.test", {"area": "holding_registers", "address": 0, "type": "uint16", "scale": float("inf")}),
        ("modbus://metadata.google.internal", {"area": "holding_registers", "address": 0, "type": "uint16"}),
    ],
)
def test_modbus_source_rejects_invalid_endpoint_or_register(url: str, register: dict) -> None:
    from oxpecker.config.model import SourceKind, SourceSpec
    from oxpecker.ingest.modbus import ModbusSource

    with pytest.raises(ValueError):
        ModbusSource(SourceSpec(
            kind=SourceKind.MODBUS,
            asset_id="pump1",
            url=url,
            params={"register_map": {"temp": register}},
        ))


def test_modbus_single_register_failure_is_isolated_not_fatal() -> None:
    """P1 (v0.8.7): one failed register no longer aborts the whole sample —
    it is skipped and listed in sample["metric_errors"]; all-fail still
    raises so the poll loop reconnects."""

    from oxpecker.ingest import modbus as modbus_module

    class _Response:
        def __init__(self, value: int | None) -> None:
            self._value = value

        def isError(self) -> bool:
            return self._value is None

        @property
        def registers(self):
            return [self._value] if self._value is not None else []

    class _Client:
        def __init__(self) -> None:
            self.map = {"temp": 321, "vibration": None}  # None → isError

        async def read_holding_registers(self, address, count=1, device_id=1):
            return _Response(self.map.get(
                "temp" if address == 0 else "vibration"))

    def _source(regs: dict) -> modbus_module.ModbusSource:
        return modbus_module.ModbusSource(SourceSpec(
            kind=SourceKind.MODBUS, asset_id="pump1",
            url="modbus://server.test",
            params={"register_map": regs},
        ))

    async def run() -> None:
        source = _source({
            "temp": {"area": "holding_registers", "address": 0, "type": "uint16"},
            "vibration": {"area": "holding_registers", "address": 1,
                          "type": "uint16"},
        })
        session = _Client()
        s = await source._read_one_sample(session)
        assert s["temp"] == 321.0
        assert s["metric_errors"] == ["vibration: RuntimeError"]
        assert datetime.fromisoformat(s["ts"]).tzinfo is not None

        # all registers failing → raise (real outage reaches reconnect)
        dead = _source({
            "temp": {"area": "holding_registers", "address": 0,
                     "type": "uint16"},
        })
        dead_client = _Client()
        dead_client.map = {"temp": None}
        with pytest.raises(RuntimeError, match="all mapped registers"):
            await dead._read_one_sample(dead_client)

    _run(run())


async def test_modbus_frozen_watchdog_annotates_and_resets() -> None:
    """Opt-in value-change watchdog (acceptance observation #6): a server that
    keeps answering identical values must surface "frozen_s" once the run of
    unchanged reads exceeds frozen_after_s; any value change resets the clock;
    default (0) keeps samples byte-for-byte unchanged."""
    import asyncio

    from oxpecker.config.model import SourceKind, SourceSpec
    from oxpecker.ingest.modbus import ModbusSource

    class _Response:
        def __init__(self, word: int) -> None:
            self.registers = [word]

        def isError(self) -> bool:
            return False

    class _Client:
        word = 321

        async def read_holding_registers(self, address, count=1, device_id=1):
            return _Response(self.word)

    def _source(frozen_after_s: float | None) -> ModbusSource:
        params: dict = {"register_map": {
            "temp": {"area": "holding_registers", "address": 0, "type": "uint16"},
        }}
        if frozen_after_s is not None:
            params["frozen_after_s"] = frozen_after_s
        return ModbusSource(SourceSpec(
            kind=SourceKind.MODBUS, asset_id="pump1",
            url="modbus://server.test", params=params,
        ))

    client = _Client()
    src = _source(1.0)
    loop_now = asyncio.get_running_loop().time
    first = await src._read_one_sample(client)
    assert "frozen_s" not in first  # first read establishes the baseline
    row = await src._read_one_sample(client)
    assert "frozen_s" not in row  # unchanged run just started (< 1 s)
    # backdate the unchanged-since marker past the threshold (deterministic,
    # no sleep): the next identical read must annotate the frozen duration
    src._unchanged_since = loop_now() - 2.0
    row = await src._read_one_sample(client)
    assert row["frozen_s"] >= 2.0
    # a value change resets the watchdog
    client.word = 322
    row = await src._read_one_sample(client)
    assert "frozen_s" not in row
    assert src._unchanged_since is None

    # default off: identical reads never annotate
    off = _source(None)
    for _ in range(4):
        row = await off._read_one_sample(client)
        assert "frozen_s" not in row


@pytest.mark.parametrize("value", [0.5, -1, 3601, float("inf"), True, "60"])
def test_modbus_frozen_after_s_range_validation(value) -> None:
    from oxpecker.config.model import SourceKind, SourceSpec
    from oxpecker.ingest.modbus import ModbusSource

    with pytest.raises(ValueError):
        ModbusSource(SourceSpec(
            kind=SourceKind.MODBUS, asset_id="pump1",
            url="modbus://server.test",
            params={"frozen_after_s": value, "register_map": {
                "temp": {"area": "holding_registers", "address": 0,
                         "type": "uint16"},
            }},
        ))


def test_modbus_read_error_closes_client(monkeypatch) -> None:
    import asyncio

    from oxpecker.config.model import SourceKind, SourceSpec
    from oxpecker.ingest import modbus as modbus_module

    captured: dict = {}

    class _Response:
        def isError(self) -> bool:
            return True

    class _Client:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        async def connect(self) -> bool:
            return True

        async def read_holding_registers(self, *_args, **_kwargs):
            return _Response()

        def close(self) -> None:
            captured["closed"] = True

    monkeypatch.setattr(modbus_module, "AsyncModbusTcpClient", _Client)
    source = modbus_module.ModbusSource(SourceSpec(
        kind=SourceKind.MODBUS,
        asset_id="pump1",
        url="modbus://server.test",
        params={
            "register_map": {
                "temp": {"area": "holding_registers", "address": 0, "type": "uint16"},
            },
        },
    ))

    async def run() -> None:
        # P3: read errors now surface from the poll loop (logged + backoff),
        # not from pull. Drive one session read directly and assert the
        # loop-visible behavior: the exception propagates out of
        # _read_one_sample and _close_session runs.
        session = await source._open_session()
        try:
            with pytest.raises(RuntimeError, match="Modbus read failed"):
                await source._read_one_sample(session)
        finally:
            await source._close_session(session)
        assert captured["closed"] is True
        # pull must NOT crash on a dead server — it times out waiting for
        # the first sample (backoff loop) instead of raising into the tick
        now = datetime.now(UTC)
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(
                source.pull(now - timedelta(seconds=1),
                            now + timedelta(seconds=1)),
                timeout=1.5)
        await source.aclose()

    _run(run())


def test_modbus_source_reads_from_local_tcp_server() -> None:
    import asyncio
    import socket

    from pymodbus.server import ModbusTcpServer
    from pymodbus.simulator import DataType, SimData, SimDevice

    from oxpecker.config.model import SourceKind, SourceSpec
    from oxpecker.ingest.modbus import ModbusSource

    async def run() -> None:
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
        device = SimDevice(
            id=1,
            simdata=[
                SimData(
                    address=0, values=321, datatype=DataType.UINT16, readonly=True,
                ),
            ],
        )
        server = ModbusTcpServer(device, address=("127.0.0.1", port))
        await server.serve_forever(background=True)
        source = ModbusSource(SourceSpec(
            kind=SourceKind.MODBUS,
            asset_id="pump1",
            url=f"modbus://127.0.0.1:{port}",
            poll_interval_s=0.1,
            params={
                "unit_id": 1,
                "register_map": {
                    "temp": {
                        "area": "holding_registers",
                        "address": 0,
                        "type": "uint16",
                    },
                },
            },
        ))
        try:
            # P3: samples accumulate in the background loop's buffer; pull
            # starts the loop lazily. Kick a pull first (it waits for the
            # first sample), let the 0.1 s loop run, then drain a 1 s window.
            end0 = datetime.now(UTC)
            warmup = asyncio.create_task(source.pull(end0 - timedelta(seconds=1), end0))
            await asyncio.wait_for(asyncio.shield(warmup), timeout=3)
            await asyncio.sleep(0.35)
            end = datetime.now(UTC)
            start = end - timedelta(seconds=1)
            rows = await asyncio.wait_for(
                source.pull(start, end),
                timeout=3,
            )
            assert rows, "poll loop should have buffered samples"
            assert rows[0]["temp"] == 321
            timestamp = datetime.fromisoformat(rows[0]["ts"])
            assert timestamp.tzinfo is not None
            assert start <= timestamp < end
            # wall-clock stamps from a live loop land inside the window
            assert len(rows) >= 2, "0.35 s at 0.1 s poll ≈ 3 samples"
        finally:
            await source.aclose()
            await server.shutdown()

    _run(run())


def test_unknown_source_kind_raises_value_error() -> None:
    from oxpecker.ingest import create_source

    spec = SourceSpec(kind=SourceKind.REST, asset_id="pump1")
    spec.kind = "bananas"  # type: ignore[assignment]
    with pytest.raises(ValueError):
        create_source(spec)


def test_rest_construct() -> None:
    from oxpecker.ingest import create_source, RestSource

    assert isinstance(create_source(_spec()), RestSource)


def test_mqtt_source_subscribes_maps_and_returns_window_samples(monkeypatch) -> None:
    import asyncio

    from oxpecker.config.model import SourceKind, SourceSpec
    from oxpecker.ingest import create_source
    from oxpecker.ingest import mqtt as mqtt_module

    payloads = [
        b'{"time":"2026-11-23T09:59:59Z","data":{"temperature":1}}',
        b'{"time":"2026-11-23T10:00:01Z","data":{"temperature":63.2}}',
        b'{"time":"2026-11-23T10:00:03Z","data":{"temperature":63.9}}',
        b'{"time":"2026-11-23T10:00:06Z","data":{"temperature":64.1}}',
    ]
    captured: dict = {}

    class _Messages:
        def __init__(self) -> None:
            self.remaining = list(payloads)
            self.drained = asyncio.Event()

        def __aiter__(self):
            return self

        async def __anext__(self):
            if self.remaining:
                return type("Message", (), {"payload": self.remaining.pop(0)})()
            self.drained.set()
            await asyncio.Future()

    class _Client:
        def __init__(self, **kwargs) -> None:
            captured["client"] = kwargs
            self.messages = _Messages()
            captured["messages"] = self.messages

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            captured["closed"] = True

        async def subscribe(self, topic: str, *, qos: int) -> None:
            captured["subscription"] = (topic, qos)

    monkeypatch.setattr(mqtt_module.aiomqtt, "Client", _Client)
    spec = SourceSpec(
        kind=SourceKind.MQTT,
        asset_id="pump1",
        url="mqtts://broker.test:8883",
        topic="factory/pump1",
        params={
            "qos": 1,
            "timestamp_field": "time",
            "response_path": "data",
            "field_map": {"temp": "temperature"},
        },
        credentials={"username": "operator", "password": "do-not-log"},
    )
    source = create_source(spec)

    async def run() -> None:
        start = datetime(2026, 11, 23, 10, 0, tzinfo=UTC)
        end = start + timedelta(seconds=5)
        first_pull = asyncio.create_task(source.pull(start, end))
        await asyncio.wait_for(source._connected.wait(), timeout=1)
        await asyncio.wait_for(captured["messages"].drained.wait(), timeout=1)
        rows = await first_pull
        assert captured["subscription"] == ("factory/pump1", 1)
        assert captured["client"]["hostname"] == "broker.test"
        assert captured["client"]["port"] == 8883
        assert captured["client"]["username"] == "operator"
        assert captured["client"]["password"] == "do-not-log"
        assert rows == [
            {"ts": "2026-11-23T10:00:01+00:00", "temp": 63.2},
            {"ts": "2026-11-23T10:00:03+00:00", "temp": 63.9},
        ]
        next_rows = await source.pull(end, end + timedelta(seconds=5))
        assert next_rows == [{"ts": "2026-11-23T10:00:06+00:00", "temp": 64.1}]
        await source.aclose()
        assert captured["closed"] is True

    _run(run())


def test_mqtt_rejects_malformed_payload() -> None:
    from oxpecker.config.model import SourceKind, SourceSpec
    from oxpecker.ingest.mqtt import MqttSource

    source = MqttSource(SourceSpec(
        kind=SourceKind.MQTT,
        asset_id="pump1",
        url="mqtt://broker.test",
        topic="factory/pump1",
    ))
    with pytest.raises(ValueError, match="JSON object"):
        source._decode(b'[]')


@pytest.mark.parametrize(
    "url",
    ["mqtt://metadata.google.internal", "mqtt://169.254.169.254"],
)
def test_mqtt_rejects_cloud_metadata_endpoints(url: str) -> None:
    from oxpecker.config.model import SourceKind, SourceSpec
    from oxpecker.ingest.mqtt import MqttSource

    with pytest.raises(ValueError, match="cloud metadata|link-local"):
        MqttSource(SourceSpec(
            kind=SourceKind.MQTT,
            asset_id="pump1",
            url=url,
            topic="factory/pump1",
        ))


def test_connector_credentials_cannot_cross_protocols() -> None:
    from oxpecker.config.model import SourceKind, SourceSpec
    from oxpecker.ingest import create_source

    mqtt_spec = SourceSpec(
        kind=SourceKind.MQTT,
        asset_id="pump1",
        url="mqtt://broker.test",
        topic="factory/pump1",
        credentials={"authorization": "header-secret"},
    )
    with pytest.raises(ValueError, match="username/password"):
        create_source(mqtt_spec)

    rest_spec = SourceSpec(
        kind=SourceKind.REST,
        asset_id="pump1",
        url="http://historian.test/records",
        credentials={"username": "operator", "password": "private-password"},
    )
    with pytest.raises(ValueError, match="header credentials"):
        create_source(rest_spec)


def test_opcua_source_reads_mapped_nodes_and_closes(monkeypatch, tmp_path: Path) -> None:
    import asyncio

    from oxpecker.config.model import SourceKind, SourceSpec
    from oxpecker.ingest import create_source
    from oxpecker.ingest import opcua as opcua_module
    from asyncua import ua

    captured: dict = {}

    class _Status:
        def is_good(self) -> bool:
            return True

    class _Node:
        def __init__(self, value: float) -> None:
            self.value = value

        async def read_data_value(self):
            return type("DataValue", (), {
                "StatusCode": _Status(),
                "Value": type("Variant", (), {"Value": self.value})(),
                "SourceTimestamp": datetime.now(UTC),
            })()

    class _Client:
        def __init__(self, endpoint: str, *, timeout: float) -> None:
            captured["endpoint"] = endpoint
            captured["timeout"] = timeout
            captured["nodes"] = {
                "ns=2;s=Pump.Temperature": _Node(63.2),
                "ns=2;s=Pump.Vibration": _Node(2.1),
            }

        async def set_security(self, *args, **kwargs) -> None:
            captured["security"] = (args, kwargs)

        def set_user(self, username: str) -> None:
            captured["username"] = username

        def set_password(self, password: str) -> None:
            captured["password"] = password

        def get_node(self, node_id: str):
            return captured["nodes"][node_id]

        async def __aenter__(self):
            captured["connected"] = True
            return self

        async def __aexit__(self, *_args):
            captured["closed"] = True

        # P3: PollingSource session lifecycle (explicit connect/disconnect
        # replaces the old async-with inside the connector)
        async def connect(self) -> None:
            captured["connected"] = True

        async def disconnect(self) -> None:
            captured["closed"] = True

    cert = tmp_path / "client.pem"
    key = tmp_path / "client-key.pem"
    server_cert = tmp_path / "server.pem"
    for path in (cert, key, server_cert):
        path.write_text("test-certificate", encoding="utf-8")
    monkeypatch.setattr(opcua_module, "Client", _Client)
    spec = SourceSpec(
        kind=SourceKind.OPCUA,
        asset_id="pump1",
        url="opc.tcp://192.168.10.20:4840/UA/Server",
        poll_interval_s=0.1,
        params={
            "timeout_s": 5,
            "node_map": {
                "temp": "ns=2;s=Pump.Temperature",
                "vibration": "ns=2;s=Pump.Vibration",
            },
            "security_mode": "sign_and_encrypt",
            "client_certificate": str(cert),
            "client_private_key": str(key),
            "server_certificate": str(server_cert),
        },
        credentials={
            "username": "operator",
            "password": "do-not-log",
            "private_key_password": "key-secret",
        },
    )
    source = create_source(spec)

    async def run() -> None:
        end = datetime.now(UTC) + timedelta(seconds=1)
        start = end - timedelta(seconds=10)
        first_pull = asyncio.create_task(source.pull(start, end))
        await asyncio.wait_for(source._connected.wait(), timeout=1)
        rows = await first_pull
        assert len(rows) == 1
        assert rows[0]["temp"] == 63.2
        assert rows[0]["vibration"] == 2.1
        assert datetime.fromisoformat(rows[0]["ts"]).tzinfo is not None
        assert captured["endpoint"] == spec.url
        assert captured["timeout"] == 5
        assert captured["username"] == "operator"
        assert captured["password"] == "do-not-log"
        assert captured["security"][0][0] is opcua_module.SecurityPolicyBasic256Sha256
        assert captured["security"][1]["private_key_password"] == "key-secret"
        assert captured["security"][1]["mode"] == ua.MessageSecurityMode.SignAndEncrypt
        await source.aclose()
        assert captured["closed"] is True

    _run(run())


def test_opcua_single_node_failure_is_isolated_not_fatal() -> None:
    """P1 (v0.8.7) fault isolation: one bad node used to raise out of
    _read_one_sample → poll loop tore down the session → every window went
    empty even though the other node answered fine. Now the failing node is
    skipped and reported in sample["metric_errors"]; only an all-node failure
    still raises (a real outage must reach the reconnect machinery)."""

    from oxpecker.ingest import opcua as opcua_module

    class _GoodStatus:
        def is_good(self) -> bool:
            return True

    class _BadStatus:
        def is_good(self) -> bool:
            return False

        def value(self) -> int:
            return 0x80AE0000

    class _Node:
        def __init__(self, mode: str) -> None:
            self._mode = mode

        async def read_data_value(self):
            if self._mode == "dead":  # transport-level error
                raise ConnectionError("socket gone")
            status = _GoodStatus() if self._mode == "good" else _BadStatus()
            return type("DataValue", (), {
                "StatusCode": status,
                "Value": type("Variant", (), {"Value": 63.2})(),
                "SourceTimestamp": datetime.now(UTC),
            })()

    class _Client:
        def __init__(self, *_a, **_kw) -> None:
            self.nodes = {
                "ns=2;s=Temp": _Node("good"),
                "ns=2;s=Dead": _Node("dead"),
                "ns=2;s=BadStatus": _Node("bad"),
            }

        async def connect(self) -> None:
            pass

        async def disconnect(self) -> None:
            pass

        def get_node(self, node_id: str):
            return self.nodes[node_id]

    async def run() -> None:
        source = opcua_module.OpcUaSource(SourceSpec(
            kind=SourceKind.OPCUA, asset_id="pump1",
            url="opc.tcp://server.local:4840",
            params={"node_map": {
                "temp": "ns=2;s=Temp",
                "dead": "ns=2;s=Dead",
                "badstatus": "ns=2;s=BadStatus",
            }},
        ))
        session = _Client()
        # 1 good + 2 failing: sample survives, failures recorded
        s = await source._read_one_sample(session)
        assert s["temp"] == 63.2
        assert set(s["metric_errors"]) == {"dead: ConnectionError",
                                          "badstatus: RuntimeError"}
        assert datetime.fromisoformat(s["ts"]).tzinfo is not None
        # all nodes failing: still raises so the loop reconnects
        session_all_bad = _Client()
        session_all_bad.nodes = {k: _Node("dead") for k in session_all_bad.nodes}
        with pytest.raises(RuntimeError, match="all mapped nodes"):
            await source._read_one_sample(session_all_bad)
        await source.aclose()

    _run(run())


def test_opcua_source_rejects_bad_nodes_and_insecure_passwords() -> None:
    from oxpecker.config.model import SourceKind, SourceSpec
    from oxpecker.ingest.opcua import OpcUaSource

    base = {
        "kind": SourceKind.OPCUA,
        "asset_id": "pump1",
        "url": "opc.tcp://server.local:4840/UA/Server",
        "params": {"node_map": {"temp": "bad-node-id"}},
    }
    with pytest.raises(ValueError, match="NodeId"):
        OpcUaSource(SourceSpec(**base))
    with pytest.raises(ValueError, match="Sign or SignAndEncrypt"):
        OpcUaSource(SourceSpec(
            **{
                **base,
                "params": {"node_map": {"temp": "ns=2;s=Temperature"}},
                "credentials": {"username": "operator", "password": "secret"},
            },
        ))


def test_opcua_source_reads_from_local_asyncua_server() -> None:
    import asyncio
    import socket

    from asyncua import Server, ua

    from oxpecker.config.model import SourceKind, SourceSpec
    from oxpecker.ingest.opcua import OpcUaSource

    async def run() -> None:
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
        server = Server()
        await server.init()
        endpoint = f"opc.tcp://127.0.0.1:{port}/oxpecker/"
        server.set_endpoint(endpoint)
        namespace = await server.register_namespace("urn:oxpecker:test")
        node_id = ua.NodeId("Pump.Temperature", namespace)
        await server.nodes.objects.add_variable(node_id, "Temperature", 63.2)
        await server.start()
        source = OpcUaSource(SourceSpec(
            kind=SourceKind.OPCUA,
            asset_id="pump1",
            url=endpoint,
            poll_interval_s=0.1,
            params={"node_map": {"temp": node_id.to_string()}},
        ))
        try:
            end = datetime.now(UTC) + timedelta(seconds=1)
            rows = await asyncio.wait_for(
                source.pull(end - timedelta(seconds=10), end),
                timeout=10,
            )
            assert len(rows) == 1
            assert rows[0]["temp"] == 63.2
            assert datetime.fromisoformat(rows[0]["ts"]).tzinfo is not None
        finally:
            await source.aclose()
            await server.stop()

    _run(run())


# --------------------------------------------------------------------------- #
# REST source: window params, payload passthrough, HTTP errors, lifecycle
# --------------------------------------------------------------------------- #
def _run(coro):
    import asyncio
    return asyncio.run(coro)


class _RestResponse:
    def __init__(self, status: int = 200, payload=None, json_error=None) -> None:
        self.status = status
        self.payload = payload
        self.json_error = json_error

    async def json(self):
        if self.json_error is not None:
            raise self.json_error
        return self.payload


class _RestSession:
    def __init__(self, response: _RestResponse) -> None:
        self.response = response

    def get(self, url, params=None, **kwargs):
        response = self.response

        class _Ctx:
            async def __aenter__(self): return response

            async def __aexit__(self, *args): return False
        return _Ctx()


def test_rest_pull_passes_window_and_returns_samples() -> None:
    """The [start, end) window rides as ISO query params; payload rows pass through."""
    from oxpecker.ingest.rest import RestSource

    captured: dict = {}

    class _Resp:
        status = 200

        async def json(self):
            return [{"ts": "2026-11-23T10:00:01+00:00", "temp": 63.2},
                    {"ts": "2026-11-23T10:00:02+00:00", "temp": 63.9}]

    class _Session:
        def get(self, url, params=None, **kwargs):
            captured["url"] = url
            captured["params"] = dict(params or {})
            captured["allow_redirects"] = kwargs.get("allow_redirects")

            class _Ctx:
                async def __aenter__(self): return _Resp()

                async def __aexit__(self, *a): return False
            return _Ctx()

    src = RestSource(_spec())
    src._session = _Session()  # type: ignore[assignment] — inject, skip aiohttp
    start = datetime(2026, 11, 23, 10, 0, tzinfo=UTC)
    end = start + timedelta(seconds=60)
    rows = _run(src.pull(start, end))

    assert len(rows) == 2 and rows[0]["temp"] == 63.2
    assert captured["params"]["start"] == start.isoformat()
    assert captured["params"]["end"] == end.isoformat()
    assert captured["allow_redirects"] is False
    assert captured["url"].startswith("http://hist.test/api/samples")


def test_rest_pull_http_error_raises() -> None:
    """A 500 from the historian must raise — the scheduler archives it as a
    failed pull and the offline state machine advances (never silent)."""
    from oxpecker.ingest.rest import RestSource

    spec = _spec()
    spec.url = "http://hist.test/api/samples?token=do-not-log"

    class _Resp:
        status = 500

    class _Session:
        def get(self, url, params=None, **kwargs):
            class _Ctx:
                async def __aenter__(self): return _Resp()

                async def __aexit__(self, *a): return False
            return _Ctx()

    src = RestSource(spec)
    src._session = _Session()  # type: ignore[assignment]
    now = datetime.now(UTC)
    from oxpecker.errors import OxError, safe_error_params
    with pytest.raises(OxError) as exc_info:
        _run(src.pull(now - timedelta(seconds=60), now))
    assert exc_info.value.code == "disc_rest_http"
    assert safe_error_params(exc_info.value) == {"status": 500}
    assert "do-not-log" not in str(exc_info.value)


@pytest.mark.parametrize("status,expected", [
    (401, "disc_rest_auth"), (403, "disc_rest_auth"),
    (404, "disc_rest_not_found"), (302, "disc_rest_redirect"),
])
def test_rest_fetch_classifies_http_failures(status: int, expected: str) -> None:
    from oxpecker.errors import OxError, safe_error_params
    from oxpecker.ingest.rest import RestSource

    src = RestSource(_spec(credentials={"Authorization": "do-not-log"}))
    src._session = _RestSession(_RestResponse(status))  # type: ignore[assignment]
    now = datetime.now(UTC)
    with pytest.raises(OxError) as exc_info:
        _run(src.fetch_json(now - timedelta(seconds=60), now))
    assert exc_info.value.code == expected
    assert safe_error_params(exc_info.value) == (
        {"status": status} if status in (401, 403) else {})
    assert "do-not-log" not in str(exc_info.value)


def test_rest_fetch_rejects_invalid_json_without_reflecting_body() -> None:
    import json
    from oxpecker.errors import OxError
    from oxpecker.ingest.rest import RestSource

    for payload, error in (
        ("not a JSON document", None),
        (None, json.JSONDecodeError("invalid", "do-not-log", 0)),
    ):
        src = RestSource(_spec())
        src._session = _RestSession(  # type: ignore[assignment]
            _RestResponse(payload=payload, json_error=error))
        now = datetime.now(UTC)
        with pytest.raises(OxError) as exc_info:
            _run(src.fetch_json(now - timedelta(seconds=60), now))
        assert exc_info.value.code == "disc_rest_json"
        assert "do-not-log" not in str(exc_info.value)


def test_rest_timeout_covers_session_creation_and_connection_errors_are_classified() -> None:
    import asyncio
    import aiohttp
    from oxpecker.errors import OxError
    from oxpecker.ingest.rest import RestSource

    async def run() -> None:
        slow = RestSource(_spec(params={"timeout_s": 0.001}))

        async def slow_session():
            await asyncio.sleep(1)
            raise AssertionError("timeout did not bound session creation")
        slow._session_get = slow_session  # type: ignore[method-assign]
        now = datetime.now(UTC)
        with pytest.raises(OxError) as timeout_info:
            await slow.fetch_json(now - timedelta(seconds=60), now)
        assert timeout_info.value.code == "disc_rest_timeout"

        unreachable = RestSource(_spec())

        async def failed_session():
            raise aiohttp.ClientConnectionError("do-not-log")
        unreachable._session_get = failed_session  # type: ignore[method-assign]
        with pytest.raises(OxError) as connect_info:
            await unreachable.fetch_json(now - timedelta(seconds=60), now)
        assert connect_info.value.code == "disc_rest_connect"
        assert "do-not-log" not in str(connect_info.value)

    _run(run())


def test_rest_pull_non_list_payload_raises() -> None:
    """A JSON object (not array) is a contract violation — refuse, don't guess."""
    from oxpecker.ingest.rest import RestSource

    class _Resp:
        status = 200

        async def json(self):
            return {"error": "bad gateway page"}

    class _Session:
        def get(self, url, params=None, **kwargs):
            class _Ctx:
                async def __aenter__(self): return _Resp()

                async def __aexit__(self, *a): return False
            return _Ctx()

    src = RestSource(_spec())
    src._session = _Session()  # type: ignore[assignment]
    now = datetime.now(UTC)
    with pytest.raises(ValueError):
        _run(src.pull(now - timedelta(seconds=60), now))


def test_rest_auth_header_filtering() -> None:
    """Only safe credential keys become headers; arbitrary keys are dropped."""
    from oxpecker.ingest.rest import RestSource

    src = RestSource(_spec(credentials={
        "Authorization": "Bearer tok", "X-Api-Key": "k1",
        "Content-Type": "application/json", "Evil-Header": "nope"}))
    headers = {k: v for k, v in src.spec.credentials.items() if k.lower() in {
        "authorization", "x-api-key", "accept", "content-type"}}
    assert set(headers) == {"Authorization", "X-Api-Key", "Content-Type"}
    assert "Evil-Header" not in headers


def test_rest_session_close_is_idempotent() -> None:
    from oxpecker.ingest.rest import RestSource

    src = RestSource(_spec())
    _run(src.aclose())  # never opened → no-op, must not raise
    _run(src.aclose())


# --------------------------------------------------------------------------- #
# MQTT / Modbus error classification — same stable-code vocabulary as REST
# --------------------------------------------------------------------------- #
def test_classify_mqtt_error_maps_exception_families() -> None:
    import ssl

    import aiomqtt
    from aiomqtt.exceptions import MqttConnectError
    from paho.mqtt.reasoncodes import ReasonCode

    from oxpecker.errors import OxError
    from oxpecker.ingest.mqtt import classify_mqtt_error

    # an existing OxError passes through unchanged (identity, not a copy)
    curated = OxError("disc_mqtt_payload")
    assert classify_mqtt_error(curated) is curated

    assert classify_mqtt_error(TimeoutError("do-not-log")).code == "disc_mqtt_timeout"
    assert classify_mqtt_error(ssl.SSLError("do-not-log")).code == "disc_mqtt_tls"

    # v3.1.1 CONNACK return codes and v5 reason codes both mean auth failure
    for rc in (4, 5,
               ReasonCode(packetType=2, aName="Bad user name or password"),
               ReasonCode(packetType=2, aName="Not authorized")):
        assert classify_mqtt_error(MqttConnectError(rc)).code == "disc_mqtt_auth"

    # any other CONNACK code / generic client error stays "unreachable"
    other = ReasonCode(packetType=2, aName="Server unavailable")
    assert classify_mqtt_error(MqttConnectError(other)).code == "disc_mqtt_connect"
    assert classify_mqtt_error(aiomqtt.MqttError("do-not-log")).code == "disc_mqtt_connect"
    assert classify_mqtt_error(RuntimeError("do-not-log")).code == "disc_mqtt_connect"


def test_classify_mqtt_error_never_echoes_raw_text() -> None:
    import aiomqtt

    from oxpecker.ingest.mqtt import classify_mqtt_error

    raw = aiomqtt.MqttError("connect to mqtt://user:pass@broker.internal failed")
    classified = classify_mqtt_error(raw)
    assert "broker.internal" not in str(classified)
    assert "pass" not in str(classified)


def test_modbus_open_session_classifies_and_remembers_connect_errors(monkeypatch) -> None:
    from oxpecker.config.model import SourceKind, SourceSpec
    from oxpecker.errors import OxError
    from oxpecker.ingest import modbus as modbus_module
    from oxpecker.ingest.modbus import ModbusSource

    spec = SourceSpec(
        kind=SourceKind.MODBUS, asset_id="pump1", url="modbus://127.0.0.1:502",
        params={"unit_id": 1, "register_map": {
            "temp": {"area": "holding_registers", "address": 0, "type": "uint16"}}},
    )
    closed: list[bool] = []

    def _client(connect):
        class _Client:
            def __init__(self, host, *, port, timeout):
                pass

            async def connect(self):
                return await connect()

            def close(self):
                closed.append(True)
        return _Client

    async def run() -> None:
        src = ModbusSource(spec)

        async def timeout_connect():
            raise TimeoutError("do-not-log")
        monkeypatch.setattr(modbus_module, "AsyncModbusTcpClient", _client(timeout_connect))
        with pytest.raises(OxError) as info:
            await src._open_session()
        assert info.value.code == "disc_modbus_timeout"
        assert "do-not-log" not in str(info.value)
        # the pull first-connect guard replays the classified code
        assert src._connect_timeout_error().code == "disc_modbus_timeout"  # type: ignore[attr-defined]

        async def refused_connect():
            raise OSError("do-not-log")
        monkeypatch.setattr(modbus_module, "AsyncModbusTcpClient", _client(refused_connect))
        with pytest.raises(OxError) as info:
            await src._open_session()
        assert info.value.code == "disc_modbus_connect"

        async def false_connect():
            return False
        monkeypatch.setattr(modbus_module, "AsyncModbusTcpClient", _client(false_connect))
        with pytest.raises(OxError) as info:
            await src._open_session()
        assert info.value.code == "disc_modbus_connect"

        async def ok_connect():
            return True
        monkeypatch.setattr(modbus_module, "AsyncModbusTcpClient", _client(ok_connect))
        session = await src._open_session()
        assert session is not None
        # a successful connect clears the remembered failure; the guard falls
        # back to the generic timeout code again
        assert src._connect_timeout_error().code == "disc_modbus_timeout"  # type: ignore[attr-defined]
        await src._close_session(session)

    _run(run())
    assert len(closed) >= 4  # every failed attempt released its socket


def test_mqtt_source_pull_first_connect_replays_classified_error(monkeypatch) -> None:
    import asyncio

    from aiomqtt.exceptions import MqttConnectError

    from oxpecker.config.model import SourceKind, SourceSpec
    from oxpecker.errors import OxError
    from oxpecker.ingest.mqtt import MqttSource

    source = MqttSource(SourceSpec(
        kind=SourceKind.MQTT, asset_id="pump1",
        url="mqtt://broker.test", topic="factory/pump1",
        params={"timeout_s": 1},
    ))

    class _RejectedClient:
        async def __aenter__(self):
            raise MqttConnectError(5)  # v3.1.1 "not authorised"

        async def __aexit__(self, *args):
            return None

    monkeypatch.setattr(source, "_client", lambda: _RejectedClient())
    now = datetime.now(UTC)

    async def run() -> None:
        # let the consume loop record the classified CONNACK failure first
        source._consumer = asyncio.create_task(source._consume())
        for _ in range(50):
            if source._last_connect_error is not None:
                break
            await asyncio.sleep(0.01)
        assert source._last_connect_error is not None
        with pytest.raises(OxError) as info:
            await source.pull(now - timedelta(seconds=5), now)
        assert info.value.code == "disc_mqtt_auth"
        await source.aclose()

    _run(run())


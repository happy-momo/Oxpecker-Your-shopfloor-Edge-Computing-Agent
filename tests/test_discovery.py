"""Discovery + suggestion + API tests (point auto-scan)."""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, UTC
from typing import Any

import pytest

from oxpecker.ingest.discovery import (
    DiscoveredPoint,
    _guard_max_points,
    _mqtt_payload_profile,
    _topic_prefix_to_filter,
    _validate_timeout_s,
    profile_rest_document,
    scan_modbus,
    scan_mqtt,
    scan_opcua,
    scan_rest,
)
from oxpecker.llm.discovery_suggest import (
    score_point,
    select_candidates,
    suggest_metric_mappings,
    validate_suggestion,
)


# --------------------------------------------------------------------------- #
# pure helpers
# --------------------------------------------------------------------------- #

def test_guard_max_points_clamps_and_rejects() -> None:
    assert _guard_max_points(500) == 500
    assert _guard_max_points(999_999) == 5000
    with pytest.raises(ValueError):
        _guard_max_points(0)
    with pytest.raises(ValueError):
        _guard_max_points(True)


def test_validate_timeout_s_bounds() -> None:
    assert _validate_timeout_s(5) == 5.0
    with pytest.raises(ValueError):
        _validate_timeout_s(0.5)
    with pytest.raises(ValueError):
        _validate_timeout_s(31)


def test_topic_prefix_to_filter() -> None:
    assert _topic_prefix_to_filter("") == "#"
    assert _topic_prefix_to_filter("plant") == "plant/#"
    assert _topic_prefix_to_filter(" plant/line1/ ") == "plant/line1/#"


def test_mqtt_payload_profile_types() -> None:
    assert _mqtt_payload_profile(b'{"temp": 21.5, "ts": 1}') == (
        "json", {"fields": ["temp", "ts"], "shape": {"temp": "float", "ts": "int"}})
    assert _mqtt_payload_profile(b"21.5")[0] == "float"
    assert _mqtt_payload_profile(b"42")[0] == "int"
    assert _mqtt_payload_profile(b"true") == ("bool", True)
    assert _mqtt_payload_profile(b"hello")[0] == "text"


# --------------------------------------------------------------------------- #
# REST sample profiling and production-source decoding
# --------------------------------------------------------------------------- #

def test_profile_rest_nested_records_and_timestamp_paths() -> None:
    points, paths = profile_rest_document({"result": {"samples": [{
        "meta": {"ts": "2026-12-19T02:01:00Z"},
        "payload": {"temp": 2.546, "enabled": True},
        "ignored": [1, 2],
    }]}})
    assert paths == ["result.samples"]
    assert [point.evidence["field_path"] for point in points] == ["payload.temp"]
    assert points[0].ref == "rest:result.samples:payload.temp"
    assert points[0].evidence["timestamp_fields"] == ["meta.ts"]
    assert points[0].evidence["mappable"] is True


def test_profile_rest_multiple_paths_requires_choice() -> None:
    points, paths = profile_rest_document({
        "first": [{"ts": "2026-12-19T02:01:00Z", "value": 1}],
        "second": [{"ts": "2026-12-19T02:01:00Z", "value": 2}],
    })
    assert paths == ["first", "second"]
    assert {point.evidence["response_path"] for point in points} == {"first", "second"}


def test_profile_rest_empty_non_numeric_and_no_timestamp_fail_honestly() -> None:
    from oxpecker.errors import OxError
    for document, code in (
        ({"records": []}, "disc_rest_no_records"),
        ({"records": [{"ts": "not-a-time", "text": "stopped"}]}, "disc_rest_no_numeric"),
    ):
        with pytest.raises(OxError) as exc:
            profile_rest_document(document)
        assert exc.value.code == code
    points, _ = profile_rest_document({"records": [{"temp": 2.546}]})
    assert points[0].evidence["mappable"] is False
    # A sensor value must not become an apparent 1970 timestamp candidate.
    assert points[0].evidence["timestamp_fields"] == []


@pytest.mark.asyncio
async def test_rest_scan_uses_production_fetch_and_nested_pull(monkeypatch) -> None:
    from oxpecker.config.model import SourceKind, SourceSpec
    from oxpecker.ingest.rest import RestSource
    spec = SourceSpec(kind=SourceKind.REST, asset_id="pump", url="http://127.0.0.1:8080/data")
    source = RestSource(spec)
    calls = []

    async def fetch(start: datetime, end: datetime):
        calls.append((start, end))
        return {"records": [{"meta": {"ts": "2026-12-19T02:01:00Z"},
                             "payload": {"temp": 2.546}}]}

    source.fetch_json = fetch  # type: ignore[method-assign]
    monkeypatch.setattr("oxpecker.ingest.rest.RestSource", lambda _: source)
    points = await scan_rest(spec, now=datetime(2026, 12, 19, 2, 1, tzinfo=UTC))
    assert calls[0][1] - calls[0][0] == timedelta(seconds=60)
    assert points[0].evidence["response_path"] == "records"
    spec.params.update({"response_path": "records", "timestamp_field": "meta.ts",
                        "field_map": {"temp": "payload.temp"}})
    samples = await source.pull(calls[0][0], calls[0][1])
    assert samples == [{"ts": "2026-12-19T02:01:00Z", "temp": 2.546}]


@pytest.mark.asyncio
async def test_rest_scan_preserves_specific_connector_error(monkeypatch) -> None:
    from oxpecker.config.model import SourceKind, SourceSpec
    from oxpecker.errors import OxError
    from oxpecker.ingest.rest import RestSource
    source = RestSource(SourceSpec(
        kind=SourceKind.REST, asset_id="pump", url="http://127.0.0.1/data"))

    async def fail(start: datetime, end: datetime):
        raise OxError("disc_rest_auth", status=401)
    source.fetch_json = fail  # type: ignore[method-assign]
    monkeypatch.setattr("oxpecker.ingest.rest.RestSource", lambda _: source)
    with pytest.raises(OxError) as exc_info:
        await scan_rest(source.spec)
    assert exc_info.value.code == "disc_rest_auth"
    assert exc_info.value.status == 401


# --------------------------------------------------------------------------- #
# suggestion layer (mock gateway)
# --------------------------------------------------------------------------- #

class _FakeGateway:
    def __init__(self, payload: Any = None, error: str | None = None,
                 raise_exc: Exception | None = None):
        self.payload = payload
        self.error = error
        self.raise_exc = raise_exc
        self.calls: list[str] = []

    async def run(self, prompt: str, **kwargs: Any):
        self.calls.append(prompt)
        if self.raise_exc:
            raise self.raise_exc
        result = type("R", (), {})()
        result.error = self.error
        result.parsed_json = self.payload
        return result


def _point(ref: str, path: str, value: Any = 20.0) -> DiscoveredPoint:
    return DiscoveredPoint(ref=ref, path=path, value_type="float",
                           current_value=value)


def test_score_point_keyword_and_intent() -> None:
    hot = _point("ns=2;i=1", "Devices/MotorA/Temperature")
    cold = _point("ns=2;i=2", "Devices/MotorA/Counter")
    assert score_point(hot, "电机温度") > score_point(cold, "电机温度")
    assert score_point(hot, "motor") > score_point(cold, "")


def test_select_candidates_limits_and_orders() -> None:
    points = [_point(f"ns=2;i={i}", f"Dev{i}/Unrelated{i}") for i in range(200)]
    points.append(_point("ns=2;i=999", "Dev/Temperature"))
    selected = select_candidates(points, intent="", limit=150)
    assert len(selected) == 150
    assert selected[0].ref == "ns=2;i=999"


def test_validate_suggestion_accepts_and_rejects() -> None:
    known = {"ns=2;i=94"}
    good = {"ref": "ns=2;i=94", "metric_key": "temp", "unit": "degC",
            "description": "温度", "confidence": 0.9, "reason": "名称匹配"}
    assert validate_suggestion(good, known) is not None
    assert validate_suggestion({**good, "ref": "ns=9;i=1"}, known) is None
    assert validate_suggestion({**good, "metric_key": "9temp"}, known) is None
    assert validate_suggestion({**good, "metric_key": ""}, known) is None
    assert validate_suggestion("not-a-dict", known) is None
    cleaned = validate_suggestion({**good, "confidence": 7}, known)
    assert cleaned is not None and cleaned["confidence"] == 0.0


@pytest.mark.asyncio
async def test_suggest_happy_path_filters_hallucinations() -> None:
    points = [_point("ns=2;i=94", "Motor/Temperature"),
              _point("ns=2;i=95", "Motor/Vibration")]
    payload = {"suggestions": [
        {"ref": "ns=2;i=94", "metric_key": "temp", "unit": "degC",
         "description": "电机绕组温度", "confidence": 0.9, "reason": "路径含 Temperature"},
        {"ref": "ns=2;i=999", "metric_key": "ghost", "unit": "",
         "description": "幻觉", "confidence": 0.5, "reason": "无中生有"},
        {"ref": "ns=2;i=95", "metric_key": "9bad", "unit": "",
         "description": "坏键", "confidence": 0.5, "reason": "键不合法"},
    ]}
    gateway = _FakeGateway(payload=payload)
    result = await suggest_metric_mappings("opcua", points, "主电机", gateway)
    assert result["error"] is None
    assert result["dropped"] == 2
    assert len(result["suggestions"]) == 1
    assert result["suggestions"][0]["metric_key"] == "temp"


@pytest.mark.asyncio
async def test_suggest_provider_unavailable_degrades() -> None:
    gateway = _FakeGateway(error="ProviderUnavailable")
    result = await suggest_metric_mappings(
        "opcua", [_point("ns=2;i=1", "a")], "意图", gateway)
    assert result["suggestions"] == []
    assert result["code"] == "disc_llm_unavailable"
    assert "Model unavailable" in result["error"]


@pytest.mark.asyncio
async def test_suggest_exception_degrades_honestly() -> None:
    gateway = _FakeGateway(raise_exc=RuntimeError("boom"))
    result = await suggest_metric_mappings(
        "opcua", [_point("ns=2;i=1", "a")], "意图", gateway)
    assert result["suggestions"] == []
    assert result["code"] == "disc_llm_provider_failed"
    assert "Provider call failed" in result["error"]


@pytest.mark.asyncio
async def test_suggest_unparseable_json_reported() -> None:
    gateway = _FakeGateway(payload="not-a-dict")
    result = await suggest_metric_mappings(
        "opcua", [_point("ns=2;i=1", "a")], "意图", gateway)
    assert result["code"] == "disc_llm_unparseable"
    assert "parseable" in result["error"]


@pytest.mark.asyncio
async def test_suggest_empty_points_short_circuits() -> None:
    gateway = _FakeGateway()
    result = await suggest_metric_mappings("opcua", [], "意图", gateway)
    assert result == {"suggestions": [], "dropped": 0, "error": None}
    assert gateway.calls == []


@pytest.mark.asyncio
async def test_suggest_dedupes_metric_keys_by_confidence() -> None:
    points = [_point("ns=2;i=94", "Motor/Temperature"),
              _point("ns=2;i=95", "Stator/Temperature")]
    payload = {"suggestions": [
        {"ref": "ns=2;i=94", "metric_key": "temp", "confidence": 0.7,
         "unit": "", "description": "", "reason": ""},
        {"ref": "ns=2;i=95", "metric_key": "temp", "confidence": 0.9,
         "unit": "", "description": "", "reason": ""},
    ]}
    result = await suggest_metric_mappings(
        "opcua", points, "电机", _FakeGateway(payload=payload))
    assert len(result["suggestions"]) == 1
    assert result["suggestions"][0]["ref"] == "ns=2;i=95"


@pytest.mark.asyncio
async def test_suggest_resolves_index_ids_and_drops_unknown() -> None:
    """The numbered-candidate contract: the model answers with [#N] indices;
    ids resolve to scanned refs, out-of-range/bool ids are dropped."""
    points = [_point("ns=2;i=94", "Motor/Temperature"),
              _point("ns=2;i=95", "Motor/Vibration")]
    payload = {"suggestions": [
        {"id": 1, "metric_key": "temp", "unit": "degC",
         "description": "温度", "confidence": 0.9, "reason": "路径匹配"},
        {"id": 99, "metric_key": "ghost", "confidence": 0.5},   # out of range
        {"id": True, "metric_key": "bool_id", "confidence": 0.5},  # bool ≠ int
        {"id": "2", "metric_key": "str_id", "confidence": 0.5},   # str ≠ int
    ]}
    gateway = _FakeGateway(payload=payload)
    result = await suggest_metric_mappings("opcua", points, "电机", gateway)
    assert result["dropped"] == 3
    assert len(result["suggestions"]) == 1
    assert result["suggestions"][0]["ref"] == "ns=2;i=94"
    # the prompt itself must carry the numbered list
    assert "[#1] ref=ns=2;i=94" in gateway.calls[0]
    assert "[#2] ref=ns=2;i=95" in gateway.calls[0]


@pytest.mark.asyncio
async def test_suggest_prompt_includes_engineering_unit() -> None:
    point = _point("ns=2;i=94", "Motor/Temperature")
    point.evidence["engineering_unit"] = "degC"
    plain = _point("ns=2;i=95", "Motor/Counter")
    gateway = _FakeGateway(payload={"suggestions": []})
    await suggest_metric_mappings("opcua", [point, plain], "", gateway)
    assert "unit=degC" in gateway.calls[0]
    # a point without a unit must not grow a bogus unit= field
    line2 = [l for l in gateway.calls[0].splitlines() if "[#2]" in l][0]
    assert "unit=" not in line2


def test_validate_suggestion_id_resolution_fail_closed() -> None:
    known = {"ns=2;i=94"}
    by_id = {1: "ns=2;i=94"}
    good = {"id": 1, "metric_key": "temp", "confidence": 0.9}
    assert validate_suggestion(good, known, by_id)["ref"] == "ns=2;i=94"
    assert validate_suggestion({**good, "id": 2}, known, by_id) is None
    # unknown id must NOT fall back to a hallucinated ref
    assert validate_suggestion({**good, "id": 2, "ref": "ns=9;i=1"},
                               known, by_id) is None
    # legacy literal-ref replies still work without an id map
    assert validate_suggestion({"ref": "ns=2;i=94", "metric_key": "temp"},
                               known) is not None


def test_validate_suggestion_recovers_echoed_line_only_when_exact() -> None:
    """Observed 4b failure: the model echoes the WHOLE input line as ref.
    Normalization may recover it only when the embedded ref was scanned;
    an echoed line carrying an invented NodeId stays dropped."""
    known = {"ns=2;i=94"}
    echoed = ("ref=ns=2;i=94 | path=Motor/Temperature | type=float | "
              "value=21.5")
    ok = validate_suggestion({"ref": echoed, "metric_key": "temp"}, known)
    assert ok is not None and ok["ref"] == "ns=2;i=94"
    ghost = echoed.replace("i=94", "i=999")
    assert validate_suggestion({"ref": ghost, "metric_key": "temp"}, known) is None
    # bare NodeId embedded in prose, scanned → recovered
    ok2 = validate_suggestion({"ref": "the point ns=2;i=94 seems right",
                               "metric_key": "temp"}, known)
    assert ok2 is not None and ok2["ref"] == "ns=2;i=94"


# --------------------------------------------------------------------------- #
# OPC UA scan against a real in-process asyncua server
# --------------------------------------------------------------------------- #

@pytest.fixture
async def opcua_server():
    from asyncua import Server, ua
    from conftest import _free_port
    server = Server()
    await server.init()
    # random free port: a hard-coded 4840 collides with a locally running
    # pressline simulator during live-deployment testing
    endpoint = f"opc.tcp://127.0.0.1:{_free_port()}/testdiscovery"
    server.set_endpoint(endpoint)
    idx = await server.register_namespace("http://test.local/oxpecker")
    objects = server.nodes.objects
    folder = await objects.add_folder(idx, "MotorA")
    temp = await folder.add_variable(idx, "Temperature", 21.5)
    # standard-style EngineeringUnit property (EUInformation), plus a plain
    # string variant as many simulators expose it
    await temp.add_property(
        idx, "EngineeringUnit",
        ua.EUInformation(DisplayName=ua.LocalizedText("degC")),
        varianttype=ua.VariantType.ExtensionObject)
    vib = await folder.add_variable(idx, "Vibration", 1.2)
    await vib.add_property(idx, "EngineeringUnit", "mm/s")
    await folder.add_variable(idx, "StatusText", "running")  # non-numeric
    await server.start()
    try:
        yield endpoint
    finally:
        await server.stop()


@pytest.mark.asyncio
async def test_scan_opcua_browses_numeric_variables(opcua_server) -> None:
    points = await scan_opcua(
        opcua_server, {"timeout_s": 5}, {}, max_points=100, timeout_s=5)
    paths = {p.path for p in points}
    assert any("Temperature" in path for path in paths)
    assert any("Vibration" in path for path in paths)
    assert all("StatusText" not in p.path for p in points)
    # ref must be the canonical NodeId form (node_map contract), not repr()
    assert all(re.match(r"^(ns=\d+;)?(i|s|g|b)=", p.ref) for p in points)
    for point in points:
        assert isinstance(point.current_value, (int, float))
        assert point.evidence["display_name"]


@pytest.mark.asyncio
async def test_scan_opcua_allows_empty_pre_mapping(opcua_server) -> None:
    """Browsing creates the first mapping; an empty editor draft is valid."""
    points = await scan_opcua(
        opcua_server, {"node_map": {}, "timeout_s": 5}, {},
        max_points=100, timeout_s=5)
    assert {point.evidence["display_name"] for point in points} >= {
        "Temperature", "Vibration"}


@pytest.mark.asyncio
async def test_scan_opcua_reads_engineering_unit(opcua_server) -> None:
    """Units attached as EngineeringUnit reach the scan evidence (both the
    EUInformation and plain-string shapes); a node without one stays ""."""
    points = await scan_opcua(
        opcua_server, {"timeout_s": 5}, {}, max_points=100, timeout_s=5)
    by_name = {p.evidence["display_name"]: p for p in points}
    assert by_name["Temperature"].evidence["engineering_unit"] == "degC"
    assert by_name["Vibration"].evidence["engineering_unit"] == "mm/s"
    # every scanned point carries the key (empty when the server has none)
    assert all("engineering_unit" in p.evidence for p in points)


@pytest.mark.asyncio
async def test_scan_opcua_respects_max_points(opcua_server) -> None:
    points = await scan_opcua(
        opcua_server, {"timeout_s": 5}, {}, max_points=1, timeout_s=5)
    assert len(points) == 1


@pytest.mark.asyncio
async def test_scan_opcua_rejects_bad_url() -> None:
    with pytest.raises(ValueError):
        await scan_opcua("http://not-opcua", {}, {}, timeout_s=5)


@pytest.mark.asyncio
async def test_scan_opcua_connection_failure_is_value_error() -> None:
    with pytest.raises((ValueError, OSError)):
        await scan_opcua("opc.tcp://127.0.0.1:1/test", {}, {}, timeout_s=2)


# --------------------------------------------------------------------------- #
# Modbus scan (fake client injected via monkeypatch)
# --------------------------------------------------------------------------- #

class _FakeResponse:
    def __init__(self, registers: list[int] | None = None,
                 bits: list[bool] | None = None):
        self.registers = registers
        self.bits = bits

    def isError(self) -> bool:
        return False


class _FakeModbusClient:
    def __init__(self, host: str, port: int = 502, timeout: float = 10,
                 registers: list[int] | None = None,
                 error_on: set[int] | None = None):
        self.registers = registers if registers is not None else [0] * 125
        self.error_on = error_on or set()
        self.connected = False
        self.reads: list[tuple[str, int, int]] = []

    async def connect(self) -> bool:
        self.connected = True
        return True

    def close(self) -> None:
        self.connected = False

    async def read_holding_registers(self, address: int, count: int = 1,
                                     device_id: int = 1):
        self.reads.append(("holding_registers", address, count))
        if address in self.error_on:
            return _FakeResponse(registers=None)
        return _FakeResponse(registers=self.registers[address:address + count])


def _fake_client_factory(registers: list[int]):
    def factory(host: str, port: int = 502, timeout: float = 10):
        return _FakeModbusClient(host, port=port, timeout=timeout,
                                 registers=registers)
    return factory


@pytest.mark.asyncio
async def test_scan_modbus_returns_raw_range_candidates(monkeypatch) -> None:
    registers = [0] * 125
    registers[10] = 42
    registers[11] = 43
    import oxpecker.ingest.discovery as discovery

    monkeypatch.setattr(discovery, "AsyncModbusTcpClient",
                        _fake_client_factory(registers), raising=True)
    points = await scan_modbus(
        "modbus://127.0.0.1", 1, [{"area": "holding_registers",
                                   "start": 0, "count": 125}],
        timeout_s=5)
    # non-constant range keeps every address (heuristic is range-level: a
    # live signal anywhere keeps the whole range; the operator prunes)
    assert len(points) == 125
    assert points[10].ref == "holding_registers:10"
    assert points[10].current_value == 42
    assert points[0].evidence["heuristic"] is True
    assert points[0].value_type == "uint16"
    assert points[0].evidence["decode_confirmed"] is False


@pytest.mark.asyncio
async def test_scan_modbus_constant_range_remains_candidate(monkeypatch) -> None:
    import oxpecker.ingest.discovery as discovery

    monkeypatch.setattr(discovery, "AsyncModbusTcpClient",
                        _fake_client_factory([0] * 125), raising=True)
    points = await scan_modbus(
        "modbus://127.0.0.1", 1,
        [{"area": "holding_registers", "start": 0, "count": 125}],
        timeout_s=5)
    assert len(points) == 125
    assert all(point.current_value == 0 and point.evidence["constant"] for point in points)
    assert all(point.evidence["mappable"] for point in points)


@pytest.mark.asyncio
async def test_scan_modbus_rejects_oversized_range() -> None:
    with pytest.raises(ValueError):
        await scan_modbus(
            "modbus://127.0.0.1", 1,
            [{"area": "holding_registers", "start": 0, "count": 126}],
            timeout_s=5)


@pytest.mark.asyncio
async def test_scan_modbus_rejects_bad_url() -> None:
    with pytest.raises(ValueError):
        await scan_modbus(
            "tcp://bad", 1,
            [{"area": "holding_registers", "start": 0, "count": 10}],
            timeout_s=5)


@pytest.mark.asyncio
async def test_scan_modbus_multiple_ranges_and_confirmed_decode(monkeypatch) -> None:
    from oxpecker.config.model import SourceKind, SourceSpec
    from oxpecker.ingest.modbus import ModbusSource, _Register
    client = _FakeModbusClient("127.0.0.1", registers=[0, 0x41C8, 0, 0, 0])
    import oxpecker.ingest.discovery as discovery
    monkeypatch.setattr(discovery, "AsyncModbusTcpClient", lambda *args, **kwargs: client)
    points = await scan_modbus("modbus://127.0.0.1", 1, [
        {"area": "holding_registers", "start": 1, "count": 2},
        {"area": "holding_registers", "start": 0, "count": 1},
    ], timeout_s=5)
    assert [point.ref for point in points] == [
        "holding_registers:1", "holding_registers:2", "holding_registers:0"]
    source = ModbusSource(SourceSpec(
        kind=SourceKind.MODBUS, asset_id="pump", url="modbus://127.0.0.1",
        params={"unit_id": 1, "register_map": {"temp": {
            "area": "holding_registers", "address": 1, "type": "float32",
            "scale": 1, "offset": 0, "word_order": "big",
        }}},
    ))
    value = await source._read_value(client, "temp", _Register(
        "holding_registers", 1, "float32", 1, 0, "big"))
    assert value == pytest.approx(25.0)


@pytest.mark.asyncio
async def test_scan_mqtt_nested_fields_and_observation_only(monkeypatch) -> None:
    from oxpecker.config.model import SourceKind, SourceSpec
    from oxpecker.ingest.mqtt import MqttSource

    class _Message:
        def __init__(self, topic: str, document: Any):
            self.topic = topic
            self.payload = (json.dumps(document).encode()
                            if not isinstance(document, str) else document.encode())

    class _Messages:
        def __init__(self):
            self.items = iter([
                _Message("line/a", {"meta": {"ts": "2026-12-19T02:01:00Z"},
                                    "payload": {"temp": 2.546}}),
                _Message("line/b", {"temp": 8}),
                _Message("line/text", "not-json"),
            ])

        async def __anext__(self):
            try:
                return next(self.items)
            except StopIteration as exc:
                raise StopAsyncIteration from exc

    class _Client:
        def __init__(self, **kwargs):
            self.messages = _Messages()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def subscribe(self, topic: str, qos: int = 0):
            assert (topic, qos) == ("line/#", 1)

    monkeypatch.setattr("aiomqtt.Client", _Client)
    points = await scan_mqtt("mqtt://127.0.0.1", "line", 3, {}, qos=1)
    assert any(point.evidence.get("mappable") for point in points), \
        json.dumps([point.to_dict() for point in points], ensure_ascii=False)
    mapped = next(point for point in points if point.evidence.get("mappable"))
    assert mapped.ref == "mqtt:line/a:payload.temp"
    assert mapped.evidence["timestamp_fields"] == ["meta.ts"]
    assert mapped.evidence["msg_count"] == 1
    assert {point.evidence["observation_reason"] for point in points
            if not point.evidence["mappable"]} == {"no_timestamp", "non_json_or_no_numeric"}
    source = MqttSource(SourceSpec(
        kind=SourceKind.MQTT, asset_id="pump", url="mqtt://127.0.0.1", topic="line/a",
        params={"timestamp_field": "meta.ts", "response_path": "",
                "field_map": {"temp": "payload.temp"}},
    ))
    assert source._decode(json.dumps({"meta": {"ts": "2026-12-19T02:01:00Z"},
                                     "payload": {"temp": 2.546}}).encode()) == {
        "ts": "2026-12-19T02:01:00+00:00", "temp": 2.546,
    }


def test_rest_scan_probe_ignores_old_mapping_but_preserves_connection_params() -> None:
    from oxpecker.server.router_discovery import ScanInput, _rest_scan_spec
    body = ScanInput(kind="rest", url="https://127.0.0.1/data", params={
        "timeout_s": 5, "start_param": "from", "end_param": "to",
        "field_map": {"obsolete": "missing..path"},
        "timestamp_field": "old..time", "response_path": "old.records",
    })
    spec = _rest_scan_spec(body, {"headers": {"Authorization": "secret"}})
    assert spec.params == {"timeout_s": 5, "start_param": "from", "end_param": "to",
                           "response_path": "", "timestamp_field": "ts",
                           "field_map": {"probe": "value"}}
    assert spec.credentials["headers"]["Authorization"] == "secret"


# --------------------------------------------------------------------------- #
# API layer
# --------------------------------------------------------------------------- #

class _BusStub:
    def __init__(self) -> None:
        self.events: list[tuple[str, str, dict[str, Any]]] = []

    async def publish(self, kind: str, asset_id: str, payload: Any = None) -> None:
        self.events.append((kind, asset_id, payload or {}))


class _VaultStub:
    def __init__(self) -> None:
        self._store: dict[str, dict[str, str]] = {}

    def get(self, credential_id: str) -> dict[str, str]:
        return self._store.get(credential_id, {})

    def put(self, credential_id: str, value: dict[str, str]) -> None:
        self._store[credential_id] = value


class _StoreStub:
    def __init__(self) -> None:
        self.runlog_rows: list[dict[str, Any]] = []

    def workspace(self) -> Any:
        return None


@pytest.fixture
async def api():
    from fastapi import FastAPI
    from oxpecker.server.router_discovery import router as discovery_router

    app = FastAPI()
    app.include_router(discovery_router)

    class _State:
        def __init__(self) -> None:
            self.bus = _BusStub()
            self.gateway = _FakeGateway()
            self.credential_vault = _VaultStub()
            self.store = _StoreStub()

    app.state.edge = _State()

    from httpx import ASGITransport, AsyncClient
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield app, client


@pytest.mark.asyncio
async def test_scan_failure_publishes_stable_code_and_only_safe_params(monkeypatch) -> None:
    from oxpecker.errors import OxError
    from oxpecker.server.router_discovery import ScanInput, _run_scan

    class _State:
        def __init__(self) -> None:
            self.bus = _BusStub()
            self.credential_vault = _VaultStub()
            self.store = _StoreStub()

    async def fail(*args, **kwargs):
        raise OxError("disc_rest_auth", status=403)
    monkeypatch.setattr("oxpecker.server.router_discovery._rest_scan_spec", lambda *args: object())
    monkeypatch.setattr("oxpecker.server.router_discovery.scan_rest", fail)
    state = _State()
    await _run_scan(state, "scan-token", ScanInput(kind="rest", url="http://127.0.0.1/data"))
    event = state.bus.events[-1][2]
    assert event["phase"] == "failed"
    assert event["code"] == "disc_rest_auth"
    assert event["error_params"] == {"status": 403}

    async def fail_unknown(*args, **kwargs):
        raise RuntimeError("unexpected internal detail")
    monkeypatch.setattr("oxpecker.server.router_discovery.scan_rest", fail_unknown)
    await _run_scan(state, "scan-token-2", ScanInput(kind="rest", url="http://127.0.0.1/data"))
    unknown = state.bus.events[-1][2]
    assert unknown["code"] == ""
    assert unknown["error_params"] == {}
    # the operator-facing event never echoes the raw provider message
    assert unknown["error"] == "Scan failed: Connector raised RuntimeError"
    assert "internal detail" not in unknown["error"]


@pytest.mark.asyncio
async def test_scan_failure_audit_keeps_code_or_type_name_only(monkeypatch) -> None:
    from oxpecker.errors import OxError
    from oxpecker.server.router_discovery import ScanInput, _run_scan

    class _State:
        def __init__(self) -> None:
            self.bus = _BusStub()
            self.credential_vault = _VaultStub()
            self.store = _StoreStub()

    recorded: list[dict[str, Any]] = []

    def _capture(store, section, action, outcome, **kwargs):
        recorded.append({"outcome": outcome, **kwargs})

    monkeypatch.setattr("oxpecker.server.router_discovery.log_run_event", _capture)
    monkeypatch.setattr("oxpecker.server.router_discovery._rest_scan_spec", lambda *args: object())
    state = _State()
    body = ScanInput(kind="rest", url="http://127.0.0.1/data")

    async def fail_auth(*args, **kwargs):
        raise OxError("disc_rest_auth", status=403)
    monkeypatch.setattr("oxpecker.server.router_discovery.scan_rest", fail_auth)
    await _run_scan(state, "audit-1", body)
    assert recorded[-1]["outcome"] == "failed"
    # stable code + validated safe params, never the exception text
    assert recorded[-1]["reason"] == "disc_rest_auth status=403"

    async def fail_unknown(*args, **kwargs):
        raise RuntimeError("connect to http://user:pass@secret.internal failed")
    monkeypatch.setattr("oxpecker.server.router_discovery.scan_rest", fail_unknown)
    await _run_scan(state, "audit-2", body)
    assert recorded[-1]["reason"] == "RuntimeError"
    assert "secret.internal" not in recorded[-1]["reason"]


@pytest.mark.asyncio
async def test_scan_modbus_connect_failures_get_stable_codes(monkeypatch) -> None:
    from oxpecker.errors import OxError
    import oxpecker.ingest.discovery as discovery

    def _client(connect):
        class _Client:
            def __init__(self, host, port=502, timeout=10):
                pass

            async def connect(self):
                return await connect()

            def close(self):
                pass
        return _Client

    ranges = [{"area": "holding_registers", "start": 0, "count": 4}]

    async def timeout_connect():
        raise TimeoutError("do-not-log")
    monkeypatch.setattr(discovery, "AsyncModbusTcpClient", _client(timeout_connect))
    with pytest.raises(OxError) as info:
        await scan_modbus("modbus://127.0.0.1", 1, ranges, timeout_s=5)
    assert info.value.code == "disc_modbus_timeout"
    assert "do-not-log" not in str(info.value)

    async def refused_connect():
        raise OSError("do-not-log")
    monkeypatch.setattr(discovery, "AsyncModbusTcpClient", _client(refused_connect))
    with pytest.raises(OxError) as info:
        await scan_modbus("modbus://127.0.0.1", 1, ranges, timeout_s=5)
    assert info.value.code == "disc_modbus_connect"
    assert "do-not-log" not in str(info.value)

    async def false_connect():
        return False
    monkeypatch.setattr(discovery, "AsyncModbusTcpClient", _client(false_connect))
    with pytest.raises(OxError) as info:
        await scan_modbus("modbus://127.0.0.1", 1, ranges, timeout_s=5)
    assert info.value.code == "disc_modbus_connect"


@pytest.mark.asyncio
async def test_scan_modbus_area_read_failure_keeps_only_coordinates(monkeypatch) -> None:
    from oxpecker.errors import OxError, safe_error_params
    import oxpecker.ingest.discovery as discovery

    class _Client(_FakeModbusClient):
        async def read_holding_registers(self, address, count=1, device_id=1):
            raise RuntimeError("pymodbus detail embeds do-not-log host")

    monkeypatch.setattr(discovery, "AsyncModbusTcpClient",
                        lambda *args, **kwargs: _Client("127.0.0.1"))
    with pytest.raises(OxError) as info:
        await scan_modbus("modbus://127.0.0.1", 1,
                          [{"area": "holding_registers", "start": 12, "count": 4}],
                          timeout_s=5)
    assert info.value.code == "disc_modbus_area_read"
    # the message carries operator-supplied coordinates, not provider text
    assert "holding_registers@12" in str(info.value)
    assert "do-not-log" not in str(info.value)
    assert safe_error_params(info.value) == {"area": "holding_registers", "start": 12}


@pytest.mark.asyncio
async def test_scan_mqtt_failure_uses_shared_classifier(monkeypatch) -> None:
    from aiomqtt.exceptions import MqttConnectError
    from oxpecker.errors import OxError

    class _RejectedClient:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            raise MqttConnectError(5)  # v3.1.1 "not authorised"

        async def __aexit__(self, *args):
            return None

    monkeypatch.setattr("aiomqtt.Client", _RejectedClient)
    with pytest.raises(OxError) as info:
        await scan_mqtt("mqtt://127.0.0.1", "line", 3, {})
    assert info.value.code == "disc_mqtt_auth"


@pytest.mark.asyncio
async def test_api_scan_rejects_unsupported_kind(api) -> None:
    _, client = api
    response = await client.post(
        "/api/connectors/scan", json={"kind": "ftp", "url": "http://x"})
    assert response.status_code == 400
    assert response.json()["ok"] is False


@pytest.mark.asyncio
async def test_api_scan_rejects_empty_url(api) -> None:
    _, client = api
    response = await client.post(
        "/api/connectors/scan", json={"kind": "opcua", "url": "  "})
    assert response.status_code == 400


@pytest.mark.asyncio
async def test_api_scan_rejects_bad_max_points(api) -> None:
    _, client = api
    response = await client.post(
        "/api/connectors/scan", json={"kind": "opcua",
                                      "url": "opc.tcp://127.0.0.1:4840",
                                      "max_points": 0})
    assert response.status_code == 400


@pytest.mark.asyncio
async def test_api_scan_unknown_token_404(api) -> None:
    _, client = api
    response = await client.get("/api/connectors/scan/nonexistent")
    assert response.status_code == 404


@pytest.mark.asyncio
async def test_api_suggest_requires_intent(api) -> None:
    _, client = api
    response = await client.post("/api/connectors/suggest",
                                 json={"token": "t", "intent": "  "})
    assert response.status_code == 400


@pytest.mark.asyncio
async def test_api_suggest_missing_token_and_points(api) -> None:
    _, client = api
    response = await client.post("/api/connectors/suggest",
                                 json={"intent": "电机"})
    assert response.status_code == 400

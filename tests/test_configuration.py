from __future__ import annotations

import json
import os
import stat
from datetime import datetime, timedelta, UTC
from pathlib import Path
from typing import Any

from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
import anyio
import pytest

from oxpecker.core.credential_vault import CredentialVault
from oxpecker.server.app import create_app


class StubGateway:
    async def astart(self) -> None:
        pass

    async def aclose(self) -> None:
        pass


def _client(tmp_path: Path, *, pin: str = "2468") -> tuple[TestClient, dict[str, str], Path]:
    config_path = tmp_path / "config.json"
    config_path.write_text(json.dumps({
        "workspace": str(tmp_path / "workspace"),
        "assets": [],
        "sources": [],
        "hmi_host": "127.0.0.1",
        "hmi_pin": pin,
        "data_freshness_s": 3600,
    }), encoding="utf-8")
    app = create_app(config_path, gateway=StubGateway())
    client = TestClient(app)
    if pin == "none":
        return client, {}, config_path
    response = client.post("/api/auth/pin", json={"pin": pin})
    assert response.status_code == 200
    token = response.json()["data"]["token"]
    return client, {"Authorization": f"Bearer {token}"}, config_path


def _rest_asset(*, name: str = "Pump", credential_id: str = "cred-1") -> dict[str, Any]:
    return {
        "asset_id": "pump-1",
        "name": name,
        "kind": "pump",
        "description": "test asset",
        "sample_freq_s": 1,
        "window_s": 10,
        "enabled": True,
        "metrics": [{"key": "temp", "unit": "C", "min_samples": 1}],
        "source": {
            "kind": "rest",
            "url": "http://127.0.0.1:8123/read",
            "poll_interval_s": 1,
            "credential_id": credential_id,
            "params": {
                "timeout_s": 2,
                "start_param": "from",
                "end_param": "to",
                "timestamp_field": "time",
                "response_path": "",
                "field_map": {"temp": "temperature"},
            },
        },
    }


def test_credential_vault_encrypts_and_restricts_file_permissions(tmp_path: Path) -> None:
    key = Fernet.generate_key().decode("ascii")
    path = tmp_path / ".connector_credentials.enc"
    vault = CredentialVault(path, key)
    vault.put("cred-1", {"authorization": "Bearer highly-secret"})

    assert b"highly-secret" not in path.read_bytes()
    if os.name == "posix":  # chmod is a no-op on Windows (mode stays 0o666)
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert CredentialVault(path, key).get("cred-1") == {
        "authorization": "Bearer highly-secret",
    }


def test_cli_source_resolves_backend_credentials(tmp_path: Path) -> None:
    from types import SimpleNamespace

    from oxpecker.cli import _make_source
    from oxpecker.config.model import SourceKind, SourceSpec

    vault = CredentialVault(
        tmp_path / ".connector_credentials.enc",
        Fernet.generate_key().decode("ascii"),
    )
    vault.put("cred-1", {"authorization": "Bearer cli-secret"})
    spec = SourceSpec(
        kind=SourceKind.REST,
        asset_id="pump-1",
        url="http://localhost:8123/read",
        credential_id="cred-1",
    )
    context = SimpleNamespace(
        config=SimpleNamespace(sources=[spec]),
        credential_vault=vault,
    )

    source = _make_source(context, "pump-1")
    assert source.spec.credentials["authorization"] == "Bearer cli-secret"


def test_configuration_crud_backup_revision_and_secret_redaction(
    tmp_path: Path, monkeypatch,
) -> None:
    key = Fernet.generate_key().decode("ascii")
    monkeypatch.setenv("OXPECKER_CREDENTIAL_KEY", key)
    client, headers, config_path = _client(tmp_path)
    credentials = {"headers": {"Authorization": "Bearer highly-secret"}}
    response = client.put(
        "/api/connector-credentials/cred-1", json=credentials, headers=headers,
    )
    assert response.status_code == 200

    response = client.post("/api/assets", json=_rest_asset(), headers=headers)
    assert response.status_code == 200, response.text
    assert response.json()["data"]["asset_id"] == "pump-1"
    assert client.put(
        "/api/connector-credentials/cred-1",
        json={"headers": {"Authorization": "Bearer changed"}},
        headers=headers,
    ).status_code == 409

    configuration = client.get("/api/configuration", headers=headers).json()["data"]
    serialized = json.dumps(configuration)
    assert "highly-secret" not in serialized
    assert configuration["assets"][0]["credential_configured"] is True

    backup_response = client.get("/api/assets/pump-1/backup.json", headers=headers)
    backup = backup_response.json()
    assert backup_response.status_code == 200
    assert backup["credentials_included"] is False
    assert "credential_id" not in backup["source"]
    assert "highly-secret" not in backup_response.text

    updated = _rest_asset(name="Updated Pump")
    response = client.put(
        "/api/assets/pump-1/configuration", json=updated, headers=headers,
    )
    assert response.status_code == 200, response.text
    profile = client.app.state.edge.store.asset_md("pump-1")
    assert "Updated Pump" in profile.read_text(encoding="utf-8")
    stale_delete = client.request(
        "DELETE", "/api/assets/pump-1/configuration",
        json={"expected_revision": backup["config_revision"]}, headers=headers,
    )
    assert stale_delete.status_code == 409

    app_state = client.app.state.edge
    snapshot = {
        "asset_id": "pump-1",
        "window_end": "2026-03-20T12:00:00+00:00",
    }
    saved_snapshot = app_state.store.save_snapshot("pump-1", snapshot)
    fresh_backup = client.get("/api/assets/pump-1/backup.json", headers=headers).json()
    deleted = client.request(
        "DELETE", "/api/assets/pump-1/configuration",
        json={"expected_revision": fresh_backup["config_revision"]}, headers=headers,
    )
    assert deleted.status_code == 200, deleted.text
    assert deleted.json()["data"]["history_preserved"] is True
    assert saved_snapshot.exists()
    with pytest.raises(KeyError):
        app_state.credential_vault.get("cred-1")
    disk_config = json.loads(config_path.read_text(encoding="utf-8"))
    assert disk_config["assets"] == []


def test_credential_rotation_keeps_old_secret_until_successful_save(
    tmp_path: Path, monkeypatch,
) -> None:
    monkeypatch.setenv("OXPECKER_CREDENTIAL_KEY", Fernet.generate_key().decode("ascii"))
    client, headers, _ = _client(tmp_path)
    assert client.put(
        "/api/connector-credentials/cred-old",
        json={"headers": {"Authorization": "Bearer old"}}, headers=headers,
    ).status_code == 200
    assert client.put(
        "/api/connector-credentials/cred-new",
        json={"headers": {"Authorization": "Bearer new"}}, headers=headers,
    ).status_code == 200
    state = client.app.state.edge
    assert client.post(
        "/api/assets", json=_rest_asset(credential_id="cred-old"), headers=headers,
    ).status_code == 200

    # Discovery/test may stage a replacement, but it must not retire a secret
    # still used by the saved source. The saved asset remains fully runnable.
    assert state.credential_vault.get("cred-old") == {"authorization": "Bearer old"}
    assert state.credential_vault.get("cred-new") == {"authorization": "Bearer new"}
    assert client.put(
        "/api/connector-credentials/cred-old",
        json={"headers": {"Authorization": "Bearer forbidden"}}, headers=headers,
    ).status_code == 409

    response = client.put(
        "/api/assets/pump-1/configuration",
        json=_rest_asset(credential_id="cred-new"), headers=headers,
    )
    assert response.status_code == 200, response.text
    assert state.credential_vault.get("cred-new") == {"authorization": "Bearer new"}
    with pytest.raises(KeyError):
        state.credential_vault.get("cred-old")


def test_profile_write_failure_rolls_back_config_and_live_asset(
        tmp_path: Path, monkeypatch,
) -> None:
    monkeypatch.setenv("OXPECKER_CREDENTIAL_KEY", Fernet.generate_key().decode("ascii"))
    client, headers, config_path = _client(tmp_path)
    assert client.put("/api/connector-credentials/cred-1",
                      json={"headers": {"Authorization": "Bearer test"}},
                      headers=headers).status_code == 200
    assert client.post("/api/assets", json=_rest_asset(), headers=headers).status_code == 200
    state = client.app.state.edge
    old_config = config_path.read_bytes()
    old_profile = state.store.asset_md("pump-1").read_bytes()

    def fail_profile(asset):
        raise RuntimeError("injected profile write failure")

    monkeypatch.setattr(state.store, "ensure_asset", fail_profile)
    response = client.put("/api/assets/pump-1/configuration",
                          json=_rest_asset(name="Must not commit"), headers=headers)
    assert response.json()["ok"] is False
    assert "injected profile write failure" in response.json()["error"]
    assert config_path.read_bytes() == old_config
    assert state.store.asset_md("pump-1").read_bytes() == old_profile
    assert state.config.asset("pump-1").name == "Pump"


def test_startup_migrates_stale_profile_from_current_config(tmp_path: Path) -> None:
    client, _, _ = _client(tmp_path, pin="none")
    # A direct disabled asset avoids the configuration CRUD PIN restriction;
    # startup still synchronizes its generated profile.
    config_path = tmp_path / "config.json"
    raw = json.loads(config_path.read_text(encoding="utf-8"))
    raw["assets"] = [{"asset_id": "pump1", "name": "Configured Pump",
                      "description": "current description", "enabled": False,
                      "metrics": [{"key": "temp", "norm_min": 0, "norm_max": 10}]}]
    config_path.write_text(json.dumps(raw), encoding="utf-8")
    from oxpecker.server.deps import build_state
    state = build_state(config_path, gateway=StubGateway())
    profile = state.store.asset_md("pump1")
    profile.write_text("# stale profile", encoding="utf-8")

    restarted = build_state(config_path, gateway=StubGateway())
    assert "current description" in restarted.store.asset_md("pump1").read_text(encoding="utf-8")
    assert list(profile.parent.glob("ASSET.md.bak-*"))


def test_configuration_endpoints_require_pin_when_hmi_is_open(tmp_path: Path) -> None:
    client, headers, _ = _client(tmp_path, pin="none")
    assert not headers
    assert client.get("/api/configuration").status_code == 403
    assert client.put(
        "/api/connector-credentials/cred-1",
        json={"headers": {"Authorization": "Bearer secret"}},
    ).status_code == 403


def test_remote_writes_require_pin_when_hmi_is_open(tmp_path: Path) -> None:
    """No-PIN HMIs stay read-only for remote callers (P0 safety inversion).

    Threshold PATCH (equipment behavior), fleet ack-all, feedback (feeds
    learning) and LLM-spend actions (report/learn/ask/run-now) are all
    refused with a remote client; loopback callers pass. Configuration CRUD
    stays 403 for everyone (see the test above).
    """
    client, headers, _ = _client(tmp_path, pin="none")
    # Force a remote client host: the TestClient always connects from
    # 'testclient' (treated as loopback), so drive the middleware directly
    # with a raw ASGI scope bearing a remote peer address.
    scope_base = {
        "type": "http", "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1", "method": "POST", "scheme": "http",
        "path": "/api/assets/pump-1/feedback", "raw_path": b"/api/assets/pump-1/feedback",
        "query_string": b"", "root_path": "", "server": ("10.9.9.9", 8000),
        "client": ("10.1.2.3", 54321),  # REMOTE peer
        "headers": [(b"host", b"testserver"), (b"content-type", b"application/json")],
    }

    async def _receive():
        return {"type": "http.request", "body": b'{"note": "x"}', "more_body": False}

    statuses: dict[str, int] = {}

    async def _send(message):
        if message["type"] == "http.response.start":
            statuses["start"] = message["status"]

    app = client.app
    async def run():
        await app(scope_base, _receive, _send)
    anyio.run(run)
    assert statuses.get("start") == 403, statuses

    # loopback same write passes the gate (may 404 on the asset — that's fine,
    # the gate did not block it)
    scope_loop = dict(scope_base, client=("127.0.0.1", 54321))
    statuses.clear()
    async def run2():
        await app(scope_loop, _receive, _send)
    anyio.run(run2)
    assert statuses.get("start") != 403, statuses


def test_source_queries_are_redacted_from_asset_configuration_and_backup(tmp_path: Path) -> None:
    client, headers, _ = _client(tmp_path)
    payload = _rest_asset(credential_id="")
    assert client.post("/api/assets", json=payload, headers=headers).status_code == 200
    state = client.app.state.edge
    state.config.sources[0].url = (
        "https://historian.example/read?token=private-value&site=west"
    )

    configuration = client.get("/api/configuration", headers=headers).json()["data"]
    asset = client.get("/api/assets/pump-1", headers=headers).json()["data"]
    backup = client.get("/api/assets/pump-1/backup.json", headers=headers).text
    assert "private-value" not in json.dumps(configuration)
    assert "private-value" not in json.dumps(asset)
    assert "private-value" not in backup
    assert "site=west" in configuration["assets"][0]["source"]["url"]


def test_connector_test_checks_samples_and_redacts_unmapped_fields(
    tmp_path: Path, monkeypatch,
) -> None:
    client, headers, _ = _client(tmp_path)
    from oxpecker.server import router_configuration

    class FakeSource:
        async def pull(self, start: datetime, end: datetime) -> list[dict[str, Any]]:
            return [{
                "ts": (start + timedelta(seconds=index + 1)).isoformat(),
                "temp": float(index),
                "private_payload": "must-not-be-previewed",
            } for index in range(4)]

        async def aclose(self) -> None:
            pass

    monkeypatch.setattr(router_configuration, "create_source", lambda *_args, **_kwargs: FakeSource())
    payload = _rest_asset(credential_id="")
    payload["window_s"] = 5
    payload["metrics"][0]["min_samples"] = 2
    response = client.post("/api/connectors/test", json=payload, headers=headers)
    assert response.status_code == 200, response.text
    result = response.json()["data"]
    assert result["ok"] is True
    assert result["total_samples"] == 12
    assert all(run["coverage"] == 0.8 for run in result["runs"])
    assert all(set(row) <= {"ts", "temp"} for row in result["sample_preview"])
    assert "private_payload" not in response.text

    class SparseSource(FakeSource):
        async def pull(self, start: datetime, end: datetime) -> list[dict[str, Any]]:
            return (await super().pull(start, end))[:2]

    monkeypatch.setattr(
        router_configuration, "create_source", lambda *_args, **_kwargs: SparseSource(),
    )
    sparse = client.post("/api/connectors/test", json=payload, headers=headers).json()["data"]
    assert sparse["ok"] is False
    assert any("coverage below threshold" in issue for issue in sparse["issues"])
    idx = next(i for i, issue in enumerate(sparse["issues"])
               if "coverage below threshold" in issue)
    assert sparse["issue_codes"][idx] in ("test_run_coverage", "test_metric_coverage")
    assert sparse["issue_params"][idx]["coverage"] == "40%"
    assert sparse["issue_params"][idx]["threshold"] == "80%"


def test_rest_connector_test_returns_specific_safe_error(
    tmp_path: Path, monkeypatch,
) -> None:
    client, headers, _ = _client(tmp_path)
    from oxpecker.errors import OxError
    from oxpecker.server import router_configuration

    class FailedSource:
        async def pull(self, start: datetime, end: datetime) -> list[dict[str, Any]]:
            raise OxError("disc_rest_auth", status=401)

        async def aclose(self) -> None:
            pass

    monkeypatch.setattr(
        router_configuration, "create_source", lambda *_args, **_kwargs: FailedSource(),
    )
    response = client.post(
        "/api/connectors/test", json=_rest_asset(credential_id=""), headers=headers)
    assert response.status_code == 200, response.text
    result = response.json()["data"]
    assert result["ok"] is False
    assert len(result["runs"]) == 3
    assert all(run["code"] == "disc_rest_auth" for run in result["runs"])
    assert all(run["error_params"] == {"status": 401} for run in result["runs"])
    assert result["issues"][0] == str(OxError("disc_rest_auth", status=401))
    assert result["issues"].count(result["issues"][0]) == 1
    assert result["issues"][1:] == ["Metric temp received no valid values"]


def test_rest_connector_test_lets_source_deadline_classify_first(
    tmp_path: Path, monkeypatch,
) -> None:
    client, headers, _ = _client(tmp_path)
    from oxpecker.errors import OxError
    from oxpecker.server import router_configuration

    class SlowSource:
        async def pull(self, start: datetime, end: datetime) -> list[dict[str, Any]]:
            raise OxError("disc_rest_timeout")

        async def aclose(self) -> None:
            pass

    timeouts: list[float] = []
    real_wait_for = router_configuration.asyncio.wait_for

    async def observe_timeout(awaitable, timeout):
        timeouts.append(timeout)
        return await real_wait_for(awaitable, timeout=timeout)

    monkeypatch.setattr(router_configuration, "create_source", lambda *_args, **_kwargs: SlowSource())
    monkeypatch.setattr(router_configuration.asyncio, "wait_for", observe_timeout)
    response = client.post(
        "/api/connectors/test", json=_rest_asset(credential_id=""), headers=headers)
    assert response.status_code == 200, response.text
    result = response.json()["data"]
    assert timeouts == [2.25, 2.25, 2.25]
    assert all(run["code"] == "disc_rest_timeout" for run in result["runs"])


def test_rest_connector_test_classifies_outer_timeout(
    tmp_path: Path, monkeypatch,
) -> None:
    client, headers, _ = _client(tmp_path)
    from oxpecker.errors import OxError
    from oxpecker.server import router_configuration

    real_wait_for = router_configuration.asyncio.wait_for

    async def outer_timeout(awaitable, timeout):
        return await real_wait_for(awaitable, timeout=0)

    monkeypatch.setattr(router_configuration.asyncio, "wait_for", outer_timeout)
    response = client.post(
        "/api/connectors/test", json=_rest_asset(credential_id=""), headers=headers)
    assert response.status_code == 200, response.text
    result = response.json()["data"]
    assert result["ok"] is False
    assert len(result["runs"]) == 3
    assert all(run["code"] == "disc_rest_timeout" for run in result["runs"])
    assert all(run["error"] == str(OxError("disc_rest_timeout")) for run in result["runs"])
    assert result["issues"] == [
        str(OxError("disc_rest_timeout")), "Metric temp received no valid values",
    ]


def test_mqtt_configuration_and_backend_credentials(
    tmp_path: Path, monkeypatch,
) -> None:
    monkeypatch.setenv("OXPECKER_CREDENTIAL_KEY", Fernet.generate_key().decode("ascii"))
    client, headers, config_path = _client(tmp_path)
    response = client.put(
        "/api/connector-credentials/mqtt-cred",
        json={"username": "operator", "password": "private-password"},
        headers=headers,
    )
    assert response.status_code == 200
    assert client.put(
        "/api/connector-credentials/incomplete-mqtt-cred",
        json={"username": "operator"},
        headers=headers,
    ).status_code == 400

    payload = _rest_asset(credential_id="mqtt-cred")
    payload["source"].update({
        "kind": "mqtt",
        "url": "mqtts://broker.example:8883",
        "topic": "plant/pump-1",
        "params": {
            "timeout_s": 5,
            "qos": 1,
            "timestamp_field": "time",
            "response_path": "data",
            "field_map": {"temp": "temperature"},
        },
    })
    created = client.post("/api/assets", json=payload, headers=headers)
    assert created.status_code == 200, created.text

    data = client.get("/api/configuration", headers=headers).json()["data"]
    assert data["protocols"]["mqtt"] == "ready"
    assert data["assets"][0]["credential_configured"] is True
    assert "private-password" not in json.dumps(data)
    assert client.app.state.edge.credential_vault.get("mqtt-cred") == {
        "username": "operator",
        "password": "private-password",
    }

    invalid = dict(payload)
    invalid["source"] = {**payload["source"], "params": {"qos": 3}}
    assert client.post("/api/assets", json=invalid, headers=headers).status_code == 400
    assert json.loads(config_path.read_text(encoding="utf-8"))["assets"]


def test_mqtt_connection_test_waits_for_a_live_sample(tmp_path: Path, monkeypatch) -> None:
    client, headers, _ = _client(tmp_path)
    from oxpecker.server import router_configuration

    calls: list[tuple[datetime, datetime]] = []

    class LiveSource:
        async def pull(self, start: datetime, end: datetime) -> list[dict[str, Any]]:
            calls.append((start, end))
            timestamp = datetime.now(UTC)
            return [{"ts": timestamp.isoformat(), "temp": 63.2}]

        async def aclose(self) -> None:
            pass

    monkeypatch.setattr(
        router_configuration, "create_source", lambda *_args, **_kwargs: LiveSource(),
    )
    payload = _rest_asset(credential_id="")
    payload["window_s"] = 5
    payload["source"].update({
        "kind": "mqtt",
        "url": "mqtt://broker.example:1883",
        "topic": "plant/pump-1",
        "params": {"timeout_s": 2, "qos": 0},
    })
    response = client.post("/api/connectors/test", json=payload, headers=headers)
    assert response.status_code == 200, response.text
    result = response.json()["data"]
    assert result["ok"] is True
    assert len(result["runs"]) == 1
    assert result["total_samples"] == 1
    assert len(calls) == 1
    start, end = calls[0]
    assert start < datetime.now(UTC) < end


def test_modbus_configuration_and_live_connection_test(
    tmp_path: Path, monkeypatch,
) -> None:
    client, headers, config_path = _client(tmp_path)
    payload = _rest_asset(credential_id="")
    payload["source"].update({
        "kind": "modbus",
        "url": "modbus://192.168.10.20:502",
        "params": {
            "timeout_s": 5,
            "unit_id": 1,
            "register_map": {
                "temp": {
                    "area": "holding_registers",
                    "address": 0,
                    "type": "uint16",
                },
            },
        },
    })
    created = client.post("/api/assets", json=payload, headers=headers)
    assert created.status_code == 200, created.text
    data = client.get("/api/configuration", headers=headers).json()["data"]
    assert data["protocols"]["modbus"] == "ready"

    calls: list[tuple[datetime, datetime]] = []

    class LiveSource:
        async def pull(self, start: datetime, end: datetime) -> list[dict[str, Any]]:
            calls.append((start, end))
            return [{
                "ts": datetime.now(UTC).isoformat(),
                "temp": 63.2,
            }]

        async def aclose(self) -> None:
            pass

    from oxpecker.server import router_configuration
    monkeypatch.setattr(
        router_configuration, "create_source", lambda *_args, **_kwargs: LiveSource(),
    )
    tested = client.post("/api/connectors/test", json=payload, headers=headers)
    assert tested.status_code == 200, tested.text
    result = tested.json()["data"]
    assert result["ok"] is True
    assert result["runs"][0]["ok"] is True
    assert result["total_samples"] == 1
    assert len(calls) == 1
    start, end = calls[0]
    assert start < datetime.now(UTC) < end

    invalid = {
        **payload,
        "asset_id": "pump2",
        "source": {
            **payload["source"],
            "params": {
                **payload["source"]["params"],
                "register_map": {
                    "temp": {
                        "area": "holding_registers",
                        "address": 65535,
                        "type": "float32",
                    },
                },
            },
        },
    }
    rejected = client.post("/api/assets", json=invalid, headers=headers)
    assert rejected.status_code == 400
    assert len(json.loads(config_path.read_text(encoding="utf-8"))["assets"]) == 1

    # frozen_after_s out of range must be rejected at SAVE time (mirrors
    # ModbusSource), not at the next scheduler tick
    bad_watchdog = {
        **payload,
        "asset_id": "pump3",
        "source": {
            **payload["source"],
            "params": {**payload["source"]["params"], "frozen_after_s": 0.5},
        },
    }
    rejected_watchdog = client.post("/api/assets", json=bad_watchdog, headers=headers)
    assert rejected_watchdog.status_code == 400
    assert rejected_watchdog.json()["code"] == "modbus_frozen_after_range"
    assert len(json.loads(config_path.read_text(encoding="utf-8"))["assets"]) == 1


def _mqtt_test_payload() -> dict[str, Any]:
    payload = _rest_asset(credential_id="")
    payload["window_s"] = 5
    payload["source"].update({
        "kind": "mqtt",
        "url": "mqtt://broker.example:1883",
        "topic": "plant/pump-1",
        "params": {"timeout_s": 2, "qos": 0},
    })
    return payload


def _modbus_test_payload() -> dict[str, Any]:
    payload = _rest_asset(credential_id="")
    payload["source"].update({
        "kind": "modbus",
        "url": "modbus://192.168.10.20:502",
        "params": {
            "timeout_s": 2,
            "unit_id": 1,
            "register_map": {
                "temp": {"area": "holding_registers", "address": 0, "type": "uint16"},
            },
        },
    })
    return payload


def test_realtime_connector_test_classifies_coded_failures(
    tmp_path: Path, monkeypatch,
) -> None:
    """MQTT/Modbus failures speak the same stable-code envelope as REST —
    code + validated params + curated text, never the raw exception."""
    client, headers, _ = _client(tmp_path)
    from oxpecker.errors import OxError
    from oxpecker.server import router_configuration

    class FailedSource:
        def __init__(self, error: Exception) -> None:
            self._error = error

        async def pull(self, start: datetime, end: datetime) -> list[dict[str, Any]]:
            raise self._error

        async def aclose(self) -> None:
            pass

    cases = [
        (_mqtt_test_payload(), OxError("disc_mqtt_auth"), "disc_mqtt_auth", {}),
        (_modbus_test_payload(), OxError("disc_modbus_connect"), "disc_modbus_connect", {}),
        # a raw provider exception reduces to type name + generic run issue
        (_mqtt_test_payload(), RuntimeError("broker secret detail"), "", {}),
    ]
    for payload, error, expected_code, expected_params in cases:
        monkeypatch.setattr(
            router_configuration, "create_source",
            lambda *_args, _error=error, **_kwargs: FailedSource(_error),
        )
        response = client.post("/api/connectors/test", json=payload, headers=headers)
        assert response.status_code == 200, response.text
        result = response.json()["data"]
        assert result["ok"] is False
        assert len(result["runs"]) == 1
        run = result["runs"][0]
        assert run["code"] == expected_code
        assert run["error_params"] == expected_params
        if expected_code:
            assert run["error"] == str(error)
            assert result["issues"][0] == str(error)
        else:
            assert run["error"] == "Connector raised RuntimeError"
            assert result["issues"][0] == "Run 1 failed"
            # the uncoded run failure still carries a localizable code + params
            assert run["issue_code"] == "test_run_failed"
            assert run["issue_params"] == {"run": 1}
        # summary issues pair 1:1 with stable codes and safe params
        assert len(result["issue_codes"]) == len(result["issues"])
        assert len(result["issue_params"]) == len(result["issues"])
        no_values = "Metric temp received no valid values"
        idx = result["issues"].index(no_values)
        assert result["issue_codes"][idx] == "test_metric_no_values"
        assert result["issue_params"][idx] == {"metric": "temp"}
        assert "secret detail" not in response.text


def test_realtime_connector_test_classifies_outer_timeout(
    tmp_path: Path, monkeypatch,
) -> None:
    client, headers, _ = _client(tmp_path)
    from oxpecker.errors import OxError
    from oxpecker.server import router_configuration

    real_wait_for = router_configuration.asyncio.wait_for

    async def outer_timeout(awaitable, timeout):
        return await real_wait_for(awaitable, timeout=0)

    monkeypatch.setattr(router_configuration.asyncio, "wait_for", outer_timeout)
    for payload, code in (
        (_mqtt_test_payload(), "disc_mqtt_timeout"),
        (_modbus_test_payload(), "disc_modbus_timeout"),
    ):
        response = client.post("/api/connectors/test", json=payload, headers=headers)
        assert response.status_code == 200, response.text
        result = response.json()["data"]
        assert result["ok"] is False
        assert result["runs"][0]["code"] == code
        assert result["runs"][0]["error"] == str(OxError(code))


def test_realtime_connector_test_no_data_carries_protocol_code(
    tmp_path: Path, monkeypatch,
) -> None:
    client, headers, _ = _client(tmp_path)
    from oxpecker.errors import OxError
    from oxpecker.server import router_configuration

    class SilentSource:
        async def pull(self, start: datetime, end: datetime) -> list[dict[str, Any]]:
            return []

        async def aclose(self) -> None:
            pass

    monkeypatch.setattr(
        router_configuration, "create_source", lambda *_args, **_kwargs: SilentSource(),
    )
    for payload, code in (
        (_mqtt_test_payload(), "disc_mqtt_no_data"),
        (_modbus_test_payload(), "disc_modbus_no_data"),
    ):
        response = client.post("/api/connectors/test", json=payload, headers=headers)
        assert response.status_code == 200, response.text
        result = response.json()["data"]
        assert result["ok"] is False
        assert result["runs"][0]["code"] == code
        assert result["runs"][0]["error"] == str(OxError(code))
        assert str(OxError(code)) in result["issues"]


def test_opcua_configuration_and_live_connection_test(
    tmp_path: Path, monkeypatch,
) -> None:
    monkeypatch.setenv("OXPECKER_CREDENTIAL_KEY", Fernet.generate_key().decode("ascii"))
    client, headers, _ = _client(tmp_path)
    from oxpecker.server import router_configuration
    credentials = {
        "username": "opc-operator",
        "password": "opc-password",
        "private_key_password": "private-key-password",
    }
    saved_credentials = client.put(
        "/api/connector-credentials/opcua-cred",
        json=credentials,
        headers=headers,
    )
    assert saved_credentials.status_code == 200, saved_credentials.text
    assert all(value not in saved_credentials.text for value in credentials.values())
    assert client.app.state.edge.credential_vault.get("opcua-cred") == credentials

    payload = _rest_asset(credential_id="")
    payload["source"].update({
        "kind": "opcua",
        "url": "opc.tcp://192.168.10.20:4840/UA/Server",
        "poll_interval_s": 1,
        "params": {
            "timeout_s": 5,
            "security_mode": "none",
            "node_map": {"temp": "ns=2;s=Pump.Temperature"},
        },
    })
    created = client.post("/api/assets", json=payload, headers=headers)
    assert created.status_code == 200, created.text
    data = client.get("/api/configuration", headers=headers).json()["data"]
    assert data["protocols"]["opcua"] == "ready"

    calls: list[tuple[datetime, datetime]] = []

    class LiveSource:
        async def pull(self, start: datetime, end: datetime) -> list[dict[str, Any]]:
            calls.append((start, end))
            return [{
                "ts": datetime.now(UTC).isoformat(),
                "temp": 63.2,
            }]

        async def aclose(self) -> None:
            pass

    monkeypatch.setattr(
        router_configuration, "create_source", lambda *_args, **_kwargs: LiveSource(),
    )
    test_response = client.post(
        "/api/connectors/test", json=payload, headers=headers,
    )
    assert test_response.status_code == 200, test_response.text
    result = test_response.json()["data"]
    assert result["ok"] is True
    assert len(result["runs"]) == 1
    assert result["total_samples"] == 1
    assert len(calls) == 1

    invalid = {
        **payload,
        "source": {
            **payload["source"],
            "params": {"node_map": {"unexpected": "ns=2;s=Pump.Temperature"}},
        },
    }
    assert client.post("/api/assets", json=invalid, headers=headers).status_code == 400


# --------------------------------------------------------------------------- #
# provider timeout budgets (per-iteration + total deadline)
# --------------------------------------------------------------------------- #
def test_provider_timeout_defaults_and_total_override(tmp_path: Path) -> None:
    from oxpecker.config.loader import load_config

    p = tmp_path / "config.json"
    p.write_text(json.dumps({
        "workspace": str(tmp_path / "ws"),
        "assets": [],
        "sources": [],
        "providers": {
            "routine": {"model_preset": "ollama-qwen"},
            "offline": {"model_preset": "ollama-qwen",
                        "timeout_s": 200, "total_timeout_s": 900},
        },
    }), encoding="utf-8")
    c = load_config(p)
    # omitted timeout falls back to the thinking-model-safe 300 s, total auto
    assert c.providers["routine"].timeout_s == 300.0
    assert c.providers["routine"].total_timeout_s == 0.0
    # explicit values pass through verbatim
    assert c.providers["offline"].timeout_s == 200.0
    assert c.providers["offline"].total_timeout_s == 900.0


# --------------------------------------------------------------------------- #
# v0.7 retrospective evaluation loop config fields
# --------------------------------------------------------------------------- #
def test_eval_config_fields_load_and_default(tmp_path: Path) -> None:
    from oxpecker.config.loader import load_config

    # explicit values are loaded verbatim
    p = tmp_path / "config.json"
    p.write_text(json.dumps({
        "workspace": str(tmp_path / "ws"),
        "assets": [],
        "sources": [],
        "eval_cron": "0 4 * * *",
        "eval_cases_per_asset": 8,
        "eval_reviewer_role": "online",
    }), encoding="utf-8")
    c = load_config(p)
    assert c.eval_cron == "0 4 * * *"
    assert c.eval_cases_per_asset == 8
    assert c.eval_reviewer_role == "online"

    # legacy config without the fields: disabled-by-default, no migration
    p2 = tmp_path / "legacy.json"
    p2.write_text(json.dumps({
        "workspace": str(tmp_path / "ws2"),
        "assets": [],
        "sources": [],
    }), encoding="utf-8")
    c2 = load_config(p2)
    assert c2.eval_cron == ""          # empty = loop off
    assert c2.eval_cases_per_asset == 5
    assert c2.eval_reviewer_role == "routine"


# --------------------------------------------------------------------------- #
# v0.8 trust-chain config fields + enum validation
# --------------------------------------------------------------------------- #
def test_trust_chain_config_fields_load_and_default(tmp_path: Path) -> None:
    from oxpecker.config.loader import load_config

    p = tmp_path / "config.json"
    p.write_text(json.dumps({
        "workspace": str(tmp_path / "ws"),
        "assets": [],
        "sources": [],
        "learn_validation": "off",
        "memory_conflict_policy": "flag",
        "read_gate": "off",
        "report_number_check": "strict",
        "learn_validate_max_untraceable": 5,
    }), encoding="utf-8")
    c = load_config(p)
    assert c.learn_validation == "off"
    assert c.memory_conflict_policy == "flag"      # legacy opt-in preserved
    assert c.read_gate == "off"
    assert c.report_number_check == "strict"
    assert c.learn_validate_max_untraceable == 5

    # defaults carry the v0.8 safer behavior
    p2 = tmp_path / "legacy.json"
    p2.write_text(json.dumps({
        "workspace": str(tmp_path / "ws2"),
        "assets": [],
        "sources": [],
    }), encoding="utf-8")
    c2 = load_config(p2)
    assert c2.learn_validation == "on"
    assert c2.memory_conflict_policy == "conservative"
    assert c2.read_gate == "strict"
    assert c2.report_number_check == "stamp"
    assert c2.learn_trace_tol_abs == 0.5
    assert c2.learn_trace_tol_rel == 0.05


def test_trust_chain_config_rejects_unknown_enum_values(tmp_path: Path) -> None:
    from oxpecker.config.loader import load_config

    base = {"workspace": str(tmp_path / "ws"), "assets": [], "sources": []}
    for field, bad in [
        ("learn_validation", "maybe"),
        ("memory_conflict_policy", "auto"),
        ("report_number_check", "verify"),
        ("read_gate", "loose"),
        ("learn_gate", "warn"),
    ]:
        p = tmp_path / f"bad_{field}.json"
        p.write_text(json.dumps({**base, field: bad}), encoding="utf-8")
        with pytest.raises(ValueError, match=field):
            load_config(p)


def test_configuration_edit_roundtrip_preserves_connector_mappings(tmp_path: Path) -> None:
    """GET /api/configuration is what the editor re-fills from: its params must
    survive redaction, else saving an edited asset fails (OPC UA node_map /
    Modbus register_map) or silently drops the mapping (MQTT field_map).
    The regression: the redact allowlist only covered rest + opcua, so a
    fetched opcua asset came back with params == {} and re-saving it was
    rejected with "节点映射必须为每个已配置指标各指定一个 NodeId".
    """
    client, headers, _ = _client(tmp_path)

    def _asset(kind: str, params: dict[str, Any], *, url: str, poll: float = 1.0,
               extra: dict[str, Any] | None = None) -> dict[str, Any]:
        return {
            "asset_id": f"asset-{kind}",
            "name": f"Asset {kind}",
            "kind": "machine",
            "description": "",
            "sample_freq_s": 1,
            "window_s": 30,
            "enabled": True,
            "metrics": [{"key": "temp", "unit": "C", "min_samples": 1}],
            "source": {
                "kind": kind,
                "url": url,
                "poll_interval_s": poll,
                "credential_id": "",
                "params": params,
            },
            **(extra or {}),
        }

    opcua = _asset("opcua", {
        "timeout_s": 5,
        "security_mode": "none",
        "node_map": {"temp": "ns=2;s=Pump.Temperature"},
    }, url="opc.tcp://127.0.0.1:4840")
    mqtt = _asset("mqtt", {
        "timeout_s": 5, "qos": 1,
        "timestamp_field": "ts", "response_path": "",
        "field_map": {"temp": "payload.temp"},
    }, url="mqtt://127.0.0.1:1883", poll=1.0,
        extra={"metrics": [
            {"key": "temp", "unit": "C", "min_samples": 1}],
            "source": {
                "kind": "mqtt", "url": "mqtt://127.0.0.1:1883",
                "topic": "plant/line1", "poll_interval_s": 1.0,
                "credential_id": "",
                "params": {
                    "timeout_s": 5, "qos": 1, "timestamp_field": "ts",
                    "response_path": "", "field_map": {"temp": "payload.temp"},
                },
            }})
    modbus = _asset("modbus", {
        "timeout_s": 5, "unit_id": 1, "frozen_after_s": 60,
        "register_map": {"temp": {
            "area": "holding_registers", "address": 0, "type": "uint16",
        }},
    }, url="modbus://127.0.0.1:502")

    for payload in (opcua, mqtt, modbus):
        created = client.post("/api/assets", json=payload, headers=headers)
        assert created.status_code == 200, created.text

    configuration = client.get("/api/configuration", headers=headers).json()["data"]
    by_id = {a["asset_id"]: a for a in configuration["assets"]}

    # 1) the mapping params survive redaction in the view the editor re-fills from
    assert by_id["asset-opcua"]["source"]["params"]["node_map"] == {
        "temp": "ns=2;s=Pump.Temperature"}
    assert by_id["asset-mqtt"]["source"]["params"]["field_map"] == {
        "temp": "payload.temp"}
    assert by_id["asset-modbus"]["source"]["params"]["register_map"] == {
        "temp": {"area": "holding_registers", "address": 0, "type": "uint16"}}
    # the opt-in watchdog param must survive redaction too (both allowlists)
    assert by_id["asset-modbus"]["source"]["params"]["frozen_after_s"] == 60

    # 2) the full edit round-trip: PUT back exactly what GET returned. Before
    #    the fix the opcua payload had params == {} and this PUT failed with
    #    "节点映射必须为每个已配置指标各指定一个 NodeId".
    for asset_id in ("asset-opcua", "asset-mqtt", "asset-modbus"):
        source_dict = by_id[asset_id]["source"]
        replay = {
            "asset_id": asset_id,
            "name": by_id[asset_id]["name"],
            "kind": by_id[asset_id]["kind"],
            "description": by_id[asset_id]["description"],
            "sample_freq_s": by_id[asset_id]["sample_freq_s"],
            "window_s": by_id[asset_id]["window_s"],
            "enabled": by_id[asset_id]["enabled"],
            "metrics": by_id[asset_id]["metrics"],
            "source": {
                "kind": source_dict["kind"],
                "url": source_dict["url"],
                "topic": source_dict["topic"],
                "poll_interval_s": source_dict["poll_interval_s"],
                "credential_id": "",
                "params": source_dict["params"],
            },
        }
        resaved = client.put(
            f"/api/assets/{asset_id}/configuration", json=replay, headers=headers)
        assert resaved.status_code == 200, resaved.text

    # 3) the on-disk config still carries the full mapping after the round-trip
    state = client.app.state.edge
    opcua_spec = next(s for s in state.config.sources if s.asset_id == "asset-opcua")
    assert opcua_spec.params["node_map"] == {"temp": "ns=2;s=Pump.Temperature"}

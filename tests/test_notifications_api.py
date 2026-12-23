"""Notification channel configuration API tests (v0.11).

CRUD through the HMI-facing endpoints under the connector-configuration
discipline: PIN protection (even reads), secrets in the vault with masked
echo only, config-JSON persistence + in-memory hot update, honest test-send
feedback, orphan secret cleanup, and notify_config audit rows.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from oxpecker.server.app import create_app

_SECRET_URL = "https://oapi.dingtalk.com/robot/send?access_token=SUPERSECRET123"


class StubGateway:
    async def astart(self) -> None:
        pass

    async def aclose(self) -> None:
        pass


def _client(tmp_path: Path, *, pin: str = "2468") -> tuple[TestClient, dict[str, str], Path]:
    config_path = tmp_path / "config.json"
    config_path.write_text(json.dumps({
        "workspace": str(tmp_path / "workspace"),
        "assets": [{"asset_id": "pump1", "name": "一号泵", "window_s": 60,
                    "metrics": [{"key": "temp", "unit": "degC"}]}],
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


def _body(**over: Any) -> dict[str, Any]:
    payload = {"id": "nightshift", "name": "夜班群", "url": _SECRET_URL,
               "min_level": "warn", "cooldown_s": 60}
    payload.update(over)
    return payload


@pytest.fixture
def vault_env(monkeypatch):
    monkeypatch.setenv("OXPECKER_CREDENTIAL_KEY", Fernet.generate_key().decode("ascii"))


def test_notifications_require_pin_even_for_reads(tmp_path: Path, vault_env) -> None:
    client, _, _ = _client(tmp_path, pin="none")
    r = client.get("/api/notifications")
    assert r.status_code == 403
    assert r.json()["code"] == "http_pin_required_configuration"
    assert client.post("/api/notifications", json=_body()).status_code == 403


def test_create_masks_secret_and_persists_config(tmp_path: Path, vault_env) -> None:
    client, headers, config_path = _client(tmp_path)
    r = client.post("/api/notifications", json=_body(), headers=headers)
    assert r.status_code == 200, r.text
    assert r.json()["data"]["id"] == "nightshift"

    # secret never leaves the vault: not in the config JSON, not in any echo
    raw_text = config_path.read_text(encoding="utf-8")
    assert "SUPERSECRET123" not in raw_text
    raw = json.loads(raw_text)
    assert raw["notification_channels"][0]["secret_ref"] == "notify-nightshift"

    listing = client.get("/api/notifications", headers=headers)
    assert listing.status_code == 200
    assert "SUPERSECRET123" not in listing.text
    data = listing.json()["data"]
    assert data["credential_store_available"] is True
    ch = data["channels"][0]
    assert ch["secret_configured"] is True
    assert ch["url_masked"] == "https://oapi.dingtalk.com/…****"
    assert ch["min_level"] == "warn" and ch["cooldown_s"] == 60

    # in-memory hot update: the dispatcher reads this list on every dispatch
    state = client.app.state.edge
    assert [c.id for c in state.config.notification_channels] == ["nightshift"]
    secret = state.credential_vault.get("notify-nightshift")
    assert secret["url"] == _SECRET_URL

    # duplicate id → 409
    r = client.post("/api/notifications", json=_body(), headers=headers)
    assert r.status_code == 409 and r.json()["code"] == "notify_id_exists"


def test_create_validation_errors(tmp_path: Path, vault_env) -> None:
    client, headers, _ = _client(tmp_path)
    cases = [
        (_body(url=""), "notify_url_required"),
        (_body(url="ftp://x.example.com/h"), "notify_url_invalid"),
        (_body(url="https://user:pw@x.example.com/h"), "notify_url_parts"),
        (_body(url="http://169.254.169.254/latest"), "notify_url_target"),
        (_body(id="-bad"), "notify_id_invalid"),
        (_body(min_level="info"), "notify_min_level"),
        (_body(assets=["ghost"]), "notify_assets_unknown"),
        (_body(template='{"x":"{evil}"}'), "notify_template_placeholder"),
        (_body(headers={"X-Bad": "line1\nline2"}), "notify_header_invalid"),
    ]
    for payload, code in cases:
        r = client.post("/api/notifications", json=payload, headers=headers)
        assert r.status_code == 400, (payload, r.text)
        assert r.json()["code"] == code, payload


def test_update_keeps_stored_secret_when_url_omitted(tmp_path: Path, vault_env) -> None:
    client, headers, config_path = _client(tmp_path)
    assert client.post("/api/notifications", json=_body(), headers=headers).status_code == 200
    r = client.put("/api/notifications/nightshift",
                   json=_body(url="", name="夜班群v2", min_level="critical"),
                   headers=headers)
    assert r.status_code == 200, r.text
    state = client.app.state.edge
    assert state.credential_vault.get("notify-nightshift")["url"] == _SECRET_URL
    ch = state.config.notification_channels[0]
    assert ch.name == "夜班群v2" and ch.min_level == "critical"
    raw = json.loads(config_path.read_text(encoding="utf-8"))
    assert raw["notification_channels"][0]["name"] == "夜班群v2"
    # id mismatch + unknown channel are honest errors
    r = client.put("/api/notifications/other", json=_body(), headers=headers)
    assert r.status_code == 400 and r.json()["code"] == "notify_id_mismatch"
    r = client.put("/api/notifications/ghost", json=_body(id="ghost"), headers=headers)
    assert r.status_code == 404 and r.json()["code"] == "notify_unknown_channel"


def test_update_rotates_url(tmp_path: Path, vault_env) -> None:
    client, headers, _ = _client(tmp_path)
    client.post("/api/notifications", json=_body(), headers=headers)
    new_url = "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=NEWKEY456"
    r = client.put("/api/notifications/nightshift", json=_body(url=new_url), headers=headers)
    assert r.status_code == 200
    state = client.app.state.edge
    assert state.credential_vault.get("notify-nightshift")["url"] == new_url


def test_delete_cleans_config_and_orphan_secret(tmp_path: Path, vault_env) -> None:
    client, headers, config_path = _client(tmp_path)
    client.post("/api/notifications", json=_body(), headers=headers)
    r = client.delete("/api/notifications/nightshift", headers=headers)
    assert r.status_code == 200
    assert r.json()["data"]["deleted"] is True and r.json()["data"]["warnings"] == []
    state = client.app.state.edge
    assert state.config.notification_channels == []
    with pytest.raises(KeyError):
        state.credential_vault.get("notify-nightshift")
    raw = json.loads(config_path.read_text(encoding="utf-8"))
    assert raw["notification_channels"] == []
    r = client.delete("/api/notifications/nightshift", headers=headers)
    assert r.status_code == 404


def test_locked_vault_returns_clear_error(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("OXPECKER_CREDENTIAL_KEY", raising=False)
    client, headers, _ = _client(tmp_path)
    listing = client.get("/api/notifications", headers=headers).json()["data"]
    assert listing["credential_store_available"] is False
    r = client.post("/api/notifications", json=_body(), headers=headers)
    assert r.status_code == 400
    assert "OXPECKER_CREDENTIAL_KEY" in r.json()["error"]


def test_test_endpoint_delivers_sample(tmp_path: Path, vault_env, monkeypatch) -> None:
    client, headers, _ = _client(tmp_path)
    client.post("/api/notifications", json=_body(), headers=headers)
    sent: dict[str, Any] = {}

    async def fake_send_test(channel):
        sent["channel"] = channel.id
        return {"ok": True, "status_code": 200, "error": ""}

    monkeypatch.setattr(client.app.state.edge.notifier, "send_test", fake_send_test)
    r = client.post("/api/notifications/nightshift/test", headers=headers)
    assert r.status_code == 200
    assert r.json()["data"] == {"ok": True, "status_code": 200, "error": ""}
    assert sent["channel"] == "nightshift"
    r = client.post("/api/notifications/ghost/test", headers=headers)
    assert r.status_code == 404


def test_mutations_land_in_runlog_audit(tmp_path: Path, vault_env) -> None:
    client, headers, _ = _client(tmp_path)
    state = client.app.state.edge
    client.post("/api/notifications", json=_body(), headers=headers)
    client.put("/api/notifications/nightshift", json=_body(url="", name="改名"), headers=headers)
    client.delete("/api/notifications/nightshift", headers=headers)
    rows = [r for r in state.store.read_runlog("", limit=0) if r["kind"] == "notify_config"]
    reasons = [r["reason"] for r in rows]
    assert any("created" in x for x in reasons)
    assert any("updated" in x for x in reasons)
    assert any("removed" in x for x in reasons)
    assert all(r["actor"] == "hmi" for r in rows)
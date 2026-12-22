"""Single-user B/S access security: PIN rotation, session revocation, SSE liveness.

Design: docs/specs/2026-12-21-single-user-bs-security-design.md — tokens carry a
credential generation; change-pin/logout bump it so every issued token dies
(the rotating caller alone gets a fresh-generation token). New PINs must be
≥8 chars; legacy short PINs keep working. Native TLS is config-driven.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from oxpecker.server.app import create_app
from oxpecker.server.security import token_for, token_status, verify_token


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
    }), encoding="utf-8")
    client = TestClient(create_app(config_path, gateway=StubGateway()))
    r = client.post("/api/auth/pin", json={"pin": pin})
    assert r.status_code == 200
    token = r.json()["data"]["token"]
    return client, {"Authorization": f"Bearer {token}"}, config_path


# --------------------------------------------------------------------------- #
# token generation primitives
# --------------------------------------------------------------------------- #
def test_token_generation_roundtrip_and_revocation() -> None:
    secret = "s" * 64
    t0 = token_for(secret, gen=0)
    assert verify_token(t0, secret, gen=0)
    # bumping the generation revokes the old token without touching the secret
    assert not verify_token(t0, secret, gen=1)
    # the revoked token stays cryptographically valid → classified "stale"
    assert token_status(t0, secret, gen=1) == "stale"
    t1 = token_for(secret, gen=1)
    assert verify_token(t1, secret, gen=1)
    assert not verify_token(t1, secret, gen=0)


def test_token_generation_tamper_rejected() -> None:
    secret = "s" * 64
    t = token_for(secret, gen=0)
    exp, gen, sig = t.split(".")
    forged = f"{exp}.1.{sig}"          # bump gen without re-signing
    assert token_status(forged, secret, gen=1) == "invalid"
    assert token_status(forged, secret, gen=0) == "invalid"
    # legacy shape (no gen segment) fails closed
    legacy = f"{exp}.{sig}"
    assert token_status(legacy, secret, gen=0) == "invalid"
    # expired tokens are invalid even with a perfect signature
    expired = token_for(secret, gen=0, ttl=-1)
    assert token_status(expired, secret, gen=0) == "invalid"


# --------------------------------------------------------------------------- #
# change-pin endpoint
# --------------------------------------------------------------------------- #
def test_change_pin_revokes_old_sessions_and_renews_caller(tmp_path: Path) -> None:
    client, headers, config_path = _client(tmp_path)
    old_token = headers["Authorization"].removeprefix("Bearer ")

    r = client.post("/api/auth/change-pin", headers=headers,
                    json={"current_pin": "2468", "new_pin": "long-pass-9"})
    assert r.status_code == 200
    new_token = r.json()["data"]["token"]
    assert new_token and new_token != old_token

    # old token is revoked (403 stale-generation, NOT 401 — the SPA must not
    # hijack a merely-raced session into its re-PIN flow); caller's fresh
    # token keeps working
    stale = client.get("/api/config", headers=headers)
    assert stale.status_code == 403
    assert stale.json()["code"] == "http_session_revoked"
    fresh = {"Authorization": f"Bearer {new_token}"}
    cfg = client.get("/api/config", headers=fresh)
    assert cfg.status_code == 200
    assert cfg.json()["data"]["hmi_pin_short"] is False

    # persisted to config.json — a restart keeps the new credential
    raw = json.loads(config_path.read_text(encoding="utf-8"))
    assert raw["hmi_pin"] == "long-pass-9"
    # the OLD pin no longer authenticates; the new one does
    assert client.post("/api/auth/pin", json={"pin": "2468"}).status_code == 401
    assert client.post("/api/auth/pin", json={"pin": "long-pass-9"}).status_code == 200


def test_change_pin_wrong_current_counts_failure(tmp_path: Path) -> None:
    client, headers, config_path = _client(tmp_path)
    r = client.post("/api/auth/change-pin", headers=headers,
                    json={"current_pin": "0000", "new_pin": "long-pass-9"})
    assert r.status_code == 401
    assert r.json()["code"] == "auth_current_pin_wrong"
    v = client.get("/api/version").json()["data"]
    assert v["pin_failed_attempts"] == 1
    # credential untouched
    raw = json.loads(config_path.read_text(encoding="utf-8"))
    assert raw["hmi_pin"] == "2468"


def test_change_pin_rejects_weak_and_same(tmp_path: Path) -> None:
    client, headers, _ = _client(tmp_path)
    weak = client.post("/api/auth/change-pin", headers=headers,
                       json={"current_pin": "2468", "new_pin": "short"})
    assert weak.status_code == 400
    assert weak.json()["code"] == "auth_new_pin_weak"
    # "same as current" is only reachable once the current PIN is itself ≥8
    long_dir = tmp_path / "long"
    long_dir.mkdir()
    c2, h2, _ = _client(long_dir, pin="already-long-8")
    same = c2.post("/api/auth/change-pin", headers=h2,
                   json={"current_pin": "already-long-8",
                         "new_pin": "already-long-8"})
    assert same.status_code == 400
    assert same.json()["code"] == "auth_new_pin_same"


def test_change_pin_requires_auth(tmp_path: Path) -> None:
    client, _, _ = _client(tmp_path)
    r = client.post("/api/auth/change-pin",
                    json={"current_pin": "2468", "new_pin": "long-pass-9"})
    assert r.status_code == 401


def test_change_pin_disabled_when_no_pin(tmp_path: Path) -> None:
    config_path = tmp_path / "config.json"
    config_path.write_text(json.dumps({
        "workspace": str(tmp_path / "ws"), "assets": [], "sources": [],
        "hmi_host": "127.0.0.1", "hmi_pin": "none",
    }), encoding="utf-8")
    client = TestClient(create_app(config_path, gateway=StubGateway()))
    r = client.post("/api/auth/change-pin",
                    json={"current_pin": "x", "new_pin": "long-pass-9"})
    assert r.status_code == 400
    assert r.json()["code"] == "auth_pin_disabled"


# --------------------------------------------------------------------------- #
# logout
# --------------------------------------------------------------------------- #
def test_logout_revokes_every_session(tmp_path: Path) -> None:
    client, headers, _ = _client(tmp_path)
    # a second session (another browser tab) shares the same generation
    r2 = client.post("/api/auth/pin", json={"pin": "2468"})
    other = {"Authorization": f"Bearer {r2.json()['data']['token']}"}

    assert client.post("/api/auth/logout", headers=headers).status_code == 200
    for h in (headers, other):
        r = client.get("/api/config", headers=h)
        assert r.status_code == 403
        assert r.json()["code"] == "http_session_revoked"
    # re-authentication still works after logout
    assert client.post("/api/auth/pin", json={"pin": "2468"}).status_code == 200


# --------------------------------------------------------------------------- #
# SSE liveness — revoked sessions stop receiving data
# --------------------------------------------------------------------------- #
def test_sse_auth_check_revocation() -> None:
    """stream_bus(auth_check=...) ends the stream when the credential rotates.

    Drives the body iterator directly (same pattern as test_bus.py) so the
    liveness boundary is exercised deterministically without a 25 s heartbeat.
    """
    import asyncio

    from oxpecker.core.bus import EventBus, KIND_SNAPSHOT
    from oxpecker.server import streaming

    async def scenario() -> None:
        bus = EventBus()
        valid = True
        resp = await streaming.stream_bus(
            bus, [KIND_SNAPSHOT], replay=False, auth_check=lambda: valid)
        body = resp.body_iterator
        first = asyncio.create_task(body.__anext__())
        await asyncio.sleep(0)
        await bus.publish(KIND_SNAPSHOT, "a1", payload={"n": 1})
        assert '"n": 1' in (await first)["data"]  # healthy session receives it

        # revoke, then publish again: the loop's auth check must end the stream
        # BEFORE the post-revocation event is delivered
        valid = False
        await bus.publish(KIND_SNAPSHOT, "a1", payload={"n": 2})
        with pytest.raises(StopAsyncIteration):
            await asyncio.wait_for(body.__anext__(), timeout=2)

    asyncio.run(scenario())


def test_sse_routes_wire_auth_check(tmp_path: Path) -> None:
    """The three /stream routes build a liveness closure bound to live state."""
    client, headers, _ = _client(tmp_path)
    from oxpecker.server.router_actions import _sse_auth

    state = client.app.state.edge  # type: ignore[attr-defined]
    token = headers["Authorization"].removeprefix("Bearer ")

    class _Req:
        headers = {"authorization": f"Bearer {token}"}
        query_params: dict[str, str] = {}

    check = _sse_auth(_Req(), state)  # type: ignore[arg-type]
    assert check is not None and check() is True
    state.auth_gen += 1                     # rotation / logout
    assert check() is False


# --------------------------------------------------------------------------- #
# config surface
# --------------------------------------------------------------------------- #
def test_config_reports_pin_short_hint(tmp_path: Path) -> None:
    client, headers, _ = _client(tmp_path, pin="2468")
    data = client.get("/api/config", headers=headers).json()["data"]
    assert data["hmi_pin_enabled"] is True
    assert data["hmi_pin_short"] is True
    # never leaks the credential itself
    assert "2468" not in json.dumps(data)


def test_loader_parses_tls_fields(tmp_path: Path) -> None:
    from oxpecker.config.loader import load_config

    p = tmp_path / "config.json"
    p.write_text(json.dumps({
        "workspace": str(tmp_path / "ws"), "assets": [], "sources": [],
        "hmi_ssl_certfile": "/tls/a.crt", "hmi_ssl_keyfile": "/tls/a.key",
    }), encoding="utf-8")
    c = load_config(p)
    assert c.hmi_ssl_certfile == "/tls/a.crt"
    assert c.hmi_ssl_keyfile == "/tls/a.key"
    # defaults: plain HTTP, no TLS
    p2 = tmp_path / "plain.json"
    p2.write_text(json.dumps({"workspace": str(tmp_path / "ws2"),
                              "assets": [], "sources": []}), encoding="utf-8")
    c2: Any = load_config(p2)
    assert c2.hmi_ssl_certfile == "" and c2.hmi_ssl_keyfile == ""
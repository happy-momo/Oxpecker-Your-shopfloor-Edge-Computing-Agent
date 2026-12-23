"""Outbound notification dispatcher tests (v0.11).

Covers the push-outlet contract: template rendering + JSON-escape injection
defense, routing semantics (level/assets/subjects, offline/stale always pass),
channel-level cooldown, bounded retries + honest failure audit, locked-vault
errors, and the hard rule that dispatch NEVER breaks the alert pipeline.
"""
from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from oxpecker.config.loader import notification_channel_from_dict
from oxpecker.config.model import (
    AdviserConfig, AssetSpec, MetricSpec, NotificationChannelSpec,
)
from oxpecker.core.asset_store import AssetStore
from oxpecker.core.notify import (
    DEFAULT_TEMPLATE, NotificationDispatcher, channel_matches, render_body,
    validate_template,
)
from oxpecker.errors import OxError


def _config(tmp: Path, channels: list[NotificationChannelSpec]) -> AdviserConfig:
    asset = AssetSpec(asset_id="pump1", name="一号泵", window_s=60,
                      metrics=[MetricSpec(key="temp", unit="degC")])
    return AdviserConfig(workspace=tmp / "ws", assets=[asset],
                         notification_channels=channels)


def _alert(**over: Any) -> dict[str, Any]:
    rec = {"asset_id": "pump1", "subject": "critical", "overall_level": "critical",
           "headline": "油温超临界", "reason": "temp > crit_max", "window_end": "",
           "ts": time.time(), "dedup_key": "pump1:critical"}
    rec.update(over)
    return rec


def _channel(**over: Any) -> NotificationChannelSpec:
    base = {"id": "hook", "name": "夜班群", "secret_ref": "notify-hook"}
    base.update(over)
    return notification_channel_from_dict(base)


def _dispatcher(tmp: Path, channels: list[NotificationChannelSpec],
                secrets: dict[str, dict[str, str]] | None = None,
                ) -> tuple[NotificationDispatcher, AssetStore]:
    cfg = _config(tmp, channels)
    store = AssetStore(cfg.workspace)
    secrets = secrets if secrets is not None else {
        "notify-hook": {"url": "https://hook.example.com/send?token=SECRET123",
                        "headers": json.dumps({"X-Api-Key": "k"})}}

    def vault_get(ref: str) -> dict[str, str]:
        return dict(secrets[ref])  # KeyError mirrors CredentialVault.get

    return NotificationDispatcher(cfg, store, vault_get), store


def _runlog(store: AssetStore, asset_id: str = "pump1") -> list[dict[str, Any]]:
    return store.read_runlog(asset_id, limit=0)


class _FakeClient:
    """httpx.AsyncClient stand-in: scripted responses, recorded requests."""

    def __init__(self, script: list[Any]):
        self.script = list(script)
        self.requests: list[dict[str, Any]] = []
        self.calls = 0

    def __call__(self, *a: Any, **k: Any) -> _FakeClient:
        return self

    async def __aenter__(self) -> _FakeClient:
        return self

    async def __aexit__(self, *a: Any) -> bool:
        return False

    async def post(self, url: str, **kwargs: Any) -> SimpleNamespace:
        self.requests.append({"url": url, **kwargs})
        item = self.script[min(self.calls, len(self.script) - 1)]
        self.calls += 1
        if isinstance(item, Exception):
            raise item
        return SimpleNamespace(status_code=item)


@pytest.fixture
def fast_retry(monkeypatch):
    """Collapse the 2s/8s retry backoff to zero for tests."""
    monkeypatch.setattr("oxpecker.core.notify._RETRY_DELAYS_S", (0.0, 0.0))


# --------------------------------------------------------------------------- #
# template validation + rendering
# --------------------------------------------------------------------------- #
def test_validate_template_rejects_unknown_placeholder_and_size() -> None:
    validate_template('{"x":"{asset_id} {headline}"}')  # whitelist ok
    with pytest.raises(OxError) as exc:
        validate_template('{"x":"{evil}"}')
    assert exc.value.code == "notify_template_placeholder"
    with pytest.raises(OxError) as exc:
        validate_template("x" * 8193)
    assert exc.value.code == "notify_template_size"


def test_render_body_escapes_json_injection() -> None:
    hostile = '","injected":"yes'
    body = render_body(_channel(), _alert(headline=hostile, reason='line1\nline2 "q" \\'))
    parsed = json.loads(body)
    assert "injected" not in parsed
    assert hostile in parsed["text"]["content"]


def test_render_body_custom_template_and_invalid_json() -> None:
    ch = _channel(template='{"text":"{asset_name}|{level}|{hmi_url}"}')
    body = render_body(ch, _alert(), asset_name="一号泵", hmi_url="http://hmi:8000")
    assert json.loads(body)["text"] == "一号泵|critical|http://hmi:8000"
    bad = _channel(template='{"broken": ')
    with pytest.raises(OxError) as exc:
        render_body(bad, _alert())
    assert exc.value.code == "notify_template_json"


def test_default_template_is_valid_wecom_text_shape() -> None:
    parsed = json.loads(render_body(_channel(), _alert()))
    assert parsed["msgtype"] == "text"
    assert "[Oxpecker critical]" in parsed["text"]["content"]
    assert DEFAULT_TEMPLATE  # exported for docs/tests parity


# --------------------------------------------------------------------------- #
# routing
# --------------------------------------------------------------------------- #
def test_channel_routing_semantics() -> None:
    crit = _channel()
    assert channel_matches(crit, _alert(subject="critical"))
    assert not channel_matches(crit, _alert(subject="warn"))
    # offline/stale data faults pass BOTH min levels
    for subject in ("offline", "stale"):
        assert channel_matches(crit, _alert(subject=subject))
        assert channel_matches(_channel(min_level="warn"), _alert(subject=subject))
    warn = _channel(min_level="warn")
    assert channel_matches(warn, _alert(subject="warn"))
    assert not channel_matches(_channel(enabled=False), _alert())
    scoped = _channel(assets=["other"])
    assert not channel_matches(scoped, _alert())
    narrowed = _channel(subjects=["offline"])
    assert channel_matches(narrowed, _alert(subject="offline"))
    assert not channel_matches(narrowed, _alert(subject="critical"))


# --------------------------------------------------------------------------- #
# delivery: success / retry / failure audit / vault / cooldown
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_dispatch_success_posts_body_and_audits(tmp_path, monkeypatch, fast_retry):
    fake = _FakeClient([200])
    monkeypatch.setattr("oxpecker.core.notify.httpx.AsyncClient", fake)
    d, store = _dispatcher(tmp_path, [_channel()])
    d.dispatch(_alert())
    await asyncio.gather(*d._tasks)
    assert fake.calls == 1
    req = fake.requests[0]
    assert req["url"] == "https://hook.example.com/send?token=SECRET123"
    assert req["headers"]["Content-Type"] == "application/json"
    assert req["headers"]["X-Api-Key"] == "k"
    assert json.loads(req["content"].decode("utf-8"))["msgtype"] == "text"
    rows = [r for r in _runlog(store) if r["kind"] == "notify"]
    assert rows and rows[-1]["outcome"] == "ok"
    assert rows[-1]["actor"] == "system" and rows[-1]["reason"] == "hook"


@pytest.mark.asyncio
async def test_retries_then_success(tmp_path, monkeypatch, fast_retry):
    fake = _FakeClient([500, httpx.ConnectError("boom"), 204])
    monkeypatch.setattr("oxpecker.core.notify.httpx.AsyncClient", fake)
    d, store = _dispatcher(tmp_path, [_channel()])
    d.dispatch(_alert())
    await asyncio.gather(*d._tasks)
    assert fake.calls == 3
    rows = [r for r in _runlog(store) if r["kind"] == "notify"]
    assert len(rows) == 1 and rows[-1]["outcome"] == "ok"


@pytest.mark.asyncio
async def test_retry_exhaustion_audits_failure(tmp_path, monkeypatch, fast_retry):
    fake = _FakeClient([503])
    monkeypatch.setattr("oxpecker.core.notify.httpx.AsyncClient", fake)
    d, store = _dispatcher(tmp_path, [_channel()])
    d.dispatch(_alert())
    await asyncio.gather(*d._tasks)
    assert fake.calls == 3, "1 initial + 2 retries, then honest failure"
    rows = [r for r in _runlog(store) if r["kind"] == "notify"]
    assert rows[-1]["outcome"] == "failed" and "503" in rows[-1]["detail"]


@pytest.mark.asyncio
async def test_cooldown_suppresses_same_dedup_key(tmp_path, monkeypatch, fast_retry):
    fake = _FakeClient([200])
    monkeypatch.setattr("oxpecker.core.notify.httpx.AsyncClient", fake)
    d, _ = _dispatcher(tmp_path, [_channel(cooldown_s=300)])
    d.dispatch(_alert())
    await asyncio.gather(*d._tasks)
    d.dispatch(_alert())  # same dedup_key inside the window
    await asyncio.gather(*d._tasks)
    assert fake.calls == 1
    d.dispatch(_alert(dedup_key="pump1:critical:2"))  # different key sends
    await asyncio.gather(*d._tasks)
    assert fake.calls == 2


@pytest.mark.asyncio
async def test_locked_vault_fails_honestly(tmp_path, monkeypatch, fast_retry):
    fake = _FakeClient([200])
    monkeypatch.setattr("oxpecker.core.notify.httpx.AsyncClient", fake)
    cfg = _config(tmp_path, [_channel()])
    store = AssetStore(cfg.workspace)

    def locked(ref: str) -> dict[str, str]:
        raise RuntimeError("credential vault is locked; set OXPECKER_CREDENTIAL_KEY")

    d = NotificationDispatcher(cfg, store, locked)
    d.dispatch(_alert())
    await asyncio.gather(*d._tasks)
    assert fake.calls == 0
    rows = [r for r in _runlog(store) if r["kind"] == "notify"]
    assert rows[-1]["outcome"] == "failed" and "vault" in rows[-1]["detail"]


@pytest.mark.asyncio
async def test_one_broken_channel_does_not_kill_the_rest(tmp_path, monkeypatch, fast_retry):
    fake = _FakeClient([200])
    monkeypatch.setattr("oxpecker.core.notify.httpx.AsyncClient", fake)
    good = _channel(id="good", secret_ref="notify-good")
    bad = _channel(id="bad", secret_ref="notify-missing")  # vault KeyError
    d, store = _dispatcher(tmp_path, [bad, good],
                           secrets={"notify-good": {"url": "https://ok.example.com/h"}})
    d.dispatch(_alert())
    await asyncio.gather(*d._tasks)
    assert fake.calls == 1, "the healthy channel still delivered"
    rows = [r for r in _runlog(store) if r["kind"] == "notify"]
    assert {r["outcome"] for r in rows} == {"ok", "failed"}


@pytest.mark.asyncio
async def test_send_test_bypasses_cooldown_and_marks_test(tmp_path, monkeypatch, fast_retry):
    fake = _FakeClient([200])
    monkeypatch.setattr("oxpecker.core.notify.httpx.AsyncClient", fake)
    d, _ = _dispatcher(tmp_path, [_channel()])
    for _ in range(2):
        result = await d.send_test(_channel())
        assert result["ok"] is True and result["status_code"] == 200
    assert fake.calls == 2, "test sends are never cooldown-suppressed"
    assert "[TEST]" in fake.requests[0]["content"].decode("utf-8")


def test_dispatch_without_running_loop_is_a_noop(tmp_path) -> None:
    d, _ = _dispatcher(tmp_path, [_channel()])
    d.dispatch(_alert())  # sync context: must not raise
    assert not d._tasks


@pytest.mark.asyncio
async def test_publish_alert_survives_broken_notifier(tmp_path):
    """The alert pipeline contract: dispatch failure NEVER breaks publish."""
    from oxpecker.server.alerts import publish_alert
    from oxpecker.server.deps import AppState

    class _StubGateway:
        async def astart(self): pass
        async def aclose(self): pass

    cfg = _config(tmp_path, [])
    state = AppState(cfg, AssetStore(cfg.workspace), gateway=_StubGateway())

    class _Boom:
        def dispatch(self, alert):
            raise RuntimeError("notifier exploded")

    state.notifier = _Boom()  # type: ignore[assignment]
    snap = {"asset_id": "pump1", "status": "healthy",
            "overall_level": "critical", "headline": "油温超临界",
            "state_reason": "temp", "window_end": "", "ts": time.time()}
    await publish_alert(state, "pump1", snap)
    from oxpecker.server.alerts import list_alerts
    alerts = list_alerts(state, "pump1")
    assert len(alerts) == 1 and alerts[0]["subject"] == "critical"


# --------------------------------------------------------------------------- #
# config validation (shared by loader and API)
# --------------------------------------------------------------------------- #
def test_channel_validation_stable_codes() -> None:
    cases = [
        ({"id": "-bad", "name": "x"}, "notify_id_invalid"),
        ({"id": "ok", "name": "  "}, "notify_name_required"),
        ({"id": "ok", "name": "x", "min_level": "info"}, "notify_min_level"),
        ({"id": "ok", "name": "x", "subjects": ["nope"]}, "notify_subject_invalid"),
        ({"id": "ok", "name": "x", "timeout_s": 0.5}, "notify_timeout_range"),
        ({"id": "ok", "name": "x", "cooldown_s": -1}, "notify_cooldown_range"),
        ({"id": "ok", "name": "x", "template": "{evil}"}, "notify_template_placeholder"),
    ]
    for payload, code in cases:
        with pytest.raises(OxError) as exc:
            notification_channel_from_dict(payload)
        assert exc.value.code == code, payload
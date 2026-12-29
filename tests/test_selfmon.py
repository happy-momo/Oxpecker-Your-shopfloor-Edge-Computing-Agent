"""W2 — self-monitoring + workspace disk budget.

The agent watches the machines; these tests watch the watcher:
  * health conditions must PERSIST (2 consecutive checks) before firing,
    dedup while unacked, re-fire only after the cooldown;
  * self alerts land in the reserved _system ledger, never a machine's;
  * webhook routing requires explicit opt-in ("_system" asset or "self"
    subject) — agent trouble must not spam machine-fault channels;
  * the disk budget prunes oldest SNAPSHOTS only (knowledge is untouchable),
    keeps ≥1 snapshot per asset, and flags `over` when pruning cannot help;
  * the dedicated /api/self/* routes read/ack without polluting the learner.
"""

from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime, UTC
from pathlib import Path
from types import SimpleNamespace

import pytest

from oxpecker.config.loader import load_config, notification_channel_from_dict
from oxpecker.config.model import NotificationChannelSpec
from oxpecker.core.asset_store import AssetStore
from oxpecker.core.notify import channel_matches
from oxpecker.core.selfmon import (
    SYSTEM_ASSET_ID,
    SelfMonitor,
    _recent_provider_rate,
    enforce_disk_budget,
)
from oxpecker.errors import OxError

from test_stats import _seed_alerts, _seed_runlog


def _api_client(tmp: Path):
    """TestClient on a loopback-bound config so local writes pass the
    no-PIN exemption (same topology as the local CLI tooling)."""
    from fastapi.testclient import TestClient
    from oxpecker.server.app import create_app

    class _Stub:
        async def astart(self): pass
        async def aclose(self): pass

    return TestClient(create_app(_cfg(tmp, hmi_host="127.0.0.1"), gateway=_Stub()))


def _cfg(tmp: Path, **extra) -> Path:
    cfg = {
        "workspace": str(tmp / "ws"),
        "assets": [{"asset_id": "pump1", "name": "p", "window_s": 60,
                    "metrics": [{"key": "temp", "unit": "degC"}]}],
        "sources": [],
        # loopback bind: TestClient writes pass the local-caller exemption
        "hmi_host": "127.0.0.1",
        **extra,
    }
    p = tmp / "config.json"
    p.write_text(json.dumps(cfg), encoding="utf-8")
    return p


def _monitor(store: AssetStore, *, tick_age: float = 0.0,
             queued: int = 0, interval: float = 60.0, **extra) -> SelfMonitor:
    knobs = dict(
        assets=[SimpleNamespace(asset_id="pump1")],
        monitor_interval_s=30.0,
        selfcheck_interval_s=interval,
        selfcheck_queue_max=8,
        selfcheck_llm_success_min=0.5,
        workspace_budget_mb=0,
    )
    knobs.update(extra)
    config = SimpleNamespace(**knobs)
    gateway = SimpleNamespace(queue_stats=lambda: {"interactive": queued, "batch": 0})
    return SelfMonitor(config, store, gateway, notifier=None,
                       tick_age=lambda: tick_age)


# --------------------------------------------------------------------------- #
# health conditions
# --------------------------------------------------------------------------- #
def test_scheduler_stall_needs_two_persistent_checks(tmp_path: Path) -> None:
    store = AssetStore(tmp_path / "ws")
    mon = _monitor(store, tick_age=9999.0)   # threshold = max(30*3, 120) = 120
    mon._check_health()
    assert store.read_alerts(SYSTEM_ASSET_ID) == []   # one slow tick ≠ incident
    mon._check_health()
    alerts = store.read_alerts(SYSTEM_ASSET_ID)
    assert len(alerts) == 1
    a = alerts[0]
    assert a["asset_id"] == SYSTEM_ASSET_ID
    assert a["subject"] == "self" and a["overall_level"] == "critical"
    assert a["dedup_key"] == "_system:scheduler_stall"
    assert not a["acked"]
    # machine ledger untouched — the learner must not digest agent trouble
    assert store.read_alerts("pump1") == []
    # audit trail lands in the SYSTEM runlog
    assert any(r.get("kind") == "selfcheck" and r.get("reason") == "scheduler_stall"
               for r in store.read_runlog(SYSTEM_ASSET_ID, limit=0))


def test_recovery_resets_strikes(tmp_path: Path) -> None:
    store = AssetStore(tmp_path / "ws")
    age = [9999.0]
    mon = _monitor(store)
    mon._tick_age = lambda: age[0]
    mon._check_health()          # strike 1
    age[0] = 0.0
    mon._check_health()          # healthy → strikes cleared
    age[0] = 9999.0
    mon._check_health()          # strike 1 again — must NOT fire
    assert store.read_alerts(SYSTEM_ASSET_ID) == []


def test_unacked_dedup_then_refire_after_ack_and_cooldown(tmp_path: Path) -> None:
    store = AssetStore(tmp_path / "ws")
    mon = _monitor(store, tick_age=9999.0)
    mon._check_health()
    mon._check_health()
    assert len(store.read_alerts(SYSTEM_ASSET_ID)) == 1
    # still bad, still unacked → dedup, no second row
    mon._check_health()
    assert len(store.read_alerts(SYSTEM_ASSET_ID)) == 1
    # operator acks, but the cooldown window blocks an immediate re-fire
    rows = store.read_alerts(SYSTEM_ASSET_ID)
    rows[0]["acked"] = True
    store.rewrite_rows(store.alerts_path(SYSTEM_ASSET_ID), rows)
    mon._check_health()
    assert len(store.read_alerts(SYSTEM_ASSET_ID)) == 1
    # cooldown elapsed → the persisted condition fires again
    mon._last_fired["scheduler_stall"] = time.time() - 3600
    mon._check_health()
    alerts = store.read_alerts(SYSTEM_ASSET_ID)
    assert len(alerts) == 2 and not alerts[-1]["acked"]


def test_queue_backlog_and_llm_success_conditions(tmp_path: Path) -> None:
    store = AssetStore(tmp_path / "ws")
    now = datetime.now(UTC).timestamp()
    # 6 audited provider calls, only 1 ok → rate 0.167 < 0.5, sample ≥ 5
    _seed_runlog(store, "pump1", [
        {"timestamp": datetime.fromtimestamp(now - 60 * i, tz=UTC).isoformat(),
         "kind": "qa", "outcome": "ok" if i == 0 else "provider_failed"}
        for i in range(6)
    ] + [
        # gate refusals are NOT provider health evidence
        {"timestamp": datetime.fromtimestamp(now - 10, tz=UTC).isoformat(),
         "kind": "qa", "outcome": "gated"},
    ])
    mon = _monitor(store, queued=99)
    mon._check_health()
    mon._check_health()
    keys = {a["dedup_key"] for a in store.read_alerts(SYSTEM_ASSET_ID)}
    assert keys == {"_system:llm_queue", "_system:llm_success"}
    assert all(a["overall_level"] == "warn"
               for a in store.read_alerts(SYSTEM_ASSET_ID))


def test_llm_success_silent_below_min_sample(tmp_path: Path) -> None:
    """A quiet night shift (2 calls, both failed) is not a collapse."""
    store = AssetStore(tmp_path / "ws")
    now = datetime.now(UTC).isoformat()
    _seed_runlog(store, "pump1", [
        {"timestamp": now, "kind": "qa", "outcome": "provider_failed"},
        {"timestamp": now, "kind": "qa", "outcome": "provider_failed"},
    ])
    mon = _monitor(store)
    mon._check_health()
    mon._check_health()
    assert store.read_alerts(SYSTEM_ASSET_ID) == []
    calls, rate = _recent_provider_rate(store, ["pump1"])
    assert calls == 2 and rate == 0.0


def test_maybe_check_opt_out_and_bus_publish(tmp_path: Path) -> None:
    store = AssetStore(tmp_path / "ws")
    # defaults: everything off → no checks, no state touched
    mon = _monitor(store, tick_age=9999.0, interval=0.0)
    asyncio.run(mon.maybe_check())
    assert store.read_alerts(SYSTEM_ASSET_ID) == []
    assert mon.last_budget_result is None
    # enabled + wedged scheduler: two ticks fire and broadcast on the bus
    published: list[dict] = []

    async def scenario() -> None:
        m = _monitor(store, tick_age=9999.0)

        async def pub(alert: dict) -> None:
            published.append(alert)

        m._publish = pub
        await m.maybe_check()
        m._last_check = 0.0    # bypass the 30s rate limit for the second tick
        await m.maybe_check()

    asyncio.run(scenario())
    assert len(published) == 1
    assert published[0]["dedup_key"] == "_system:scheduler_stall"


# --------------------------------------------------------------------------- #
# disk budget
# --------------------------------------------------------------------------- #
def _big_snapshot(store: AssetStore, asset_id: str, day: int) -> None:
    store.save_snapshot(asset_id, {
        "window_end": f"2026-11-{day:02d}T10:00:00+00:00",
        "blob": "x" * 300_000,
    })


def test_budget_prunes_oldest_snapshots_keeps_one_and_knowledge(tmp_path: Path) -> None:
    store = AssetStore(tmp_path / "ws")
    for day in (20, 21, 22, 23):
        _big_snapshot(store, "pump1", day)
    mem = store.asset_dir("pump1") / "MEMORY.md"
    mem.parent.mkdir(parents=True, exist_ok=True)
    mem.write_text("# 学到的知识 — 不可删除", encoding="utf-8")
    result = enforce_disk_budget(store, ["pump1"], budget_mb=1)
    # pruning stops as soon as the tree fits — not "delete everything but one"
    assert result["removed"] >= 1
    assert not result["over"]
    left = store.list_snapshots("pump1", limit=10)
    assert 1 <= len(left) < 4              # ≥1 snapshot always survives
    assert "2026-11-23" in left[0].name    # the NEWEST one
    assert mem.exists()                    # knowledge is untouchable


def test_budget_over_when_knowledge_dominates(tmp_path: Path) -> None:
    """Pruning cannot help when the ledgers themselves exceed the budget —
    flag `over` (→ critical self alert) instead of deleting knowledge."""
    store = AssetStore(tmp_path / "ws")
    d = store.asset_dir("pump1")
    d.mkdir(parents=True, exist_ok=True)
    (d / "MEMORY.md").write_text("知" * 700_000, encoding="utf-8")  # ~2MB UTF-8
    _big_snapshot(store, "pump1", 20)
    _big_snapshot(store, "pump1", 21)
    result = enforce_disk_budget(store, ["pump1"], budget_mb=1)
    assert result["removed"] == 1
    assert result["over"] is True
    assert (d / "MEMORY.md").exists()
    assert len(store.list_snapshots("pump1", limit=10)) == 1


def test_budget_off_is_noop(tmp_path: Path) -> None:
    store = AssetStore(tmp_path / "ws")
    _big_snapshot(store, "pump1", 20)
    _big_snapshot(store, "pump1", 21)
    result = enforce_disk_budget(store, ["pump1"], budget_mb=0)
    assert result["removed"] == 0 and not result["over"]
    assert len(store.list_snapshots("pump1", limit=10)) == 2


def test_budget_sweep_fires_critical_self_alert(tmp_path: Path) -> None:
    store = AssetStore(tmp_path / "ws")
    d = store.asset_dir("pump1")
    d.mkdir(parents=True, exist_ok=True)
    (d / "MEMORY.md").write_text("知" * 700_000, encoding="utf-8")
    mon = _monitor(store, workspace_budget_mb=1)
    mon._sweep_budget(1)
    assert mon.last_budget_result is not None
    assert mon.last_budget_result["over"] is True
    assert "checked_at" in mon.last_budget_result
    alerts = store.read_alerts(SYSTEM_ASSET_ID)
    assert len(alerts) == 1
    assert alerts[0]["dedup_key"] == "_system:disk_budget"
    assert alerts[0]["overall_level"] == "critical"


# --------------------------------------------------------------------------- #
# notification routing — self alerts need explicit opt-in
# --------------------------------------------------------------------------- #
def _self_alert() -> dict:
    return {"asset_id": SYSTEM_ASSET_ID, "subject": "self",
            "overall_level": "critical"}


def test_channel_routing_requires_self_opt_in() -> None:
    a = _self_alert()
    # fully-open machine channel: must NOT receive agent incidents
    assert not channel_matches(NotificationChannelSpec(id="open"), a)
    # machine-only scopes exclude the system pseudo-asset
    assert not channel_matches(
        NotificationChannelSpec(id="m", assets=["pump1"]), a)
    assert not channel_matches(
        NotificationChannelSpec(id="w", subjects=["warn", "critical"]), a)
    # explicit opt-in via either scope admits it
    assert channel_matches(
        NotificationChannelSpec(id="s", assets=[SYSTEM_ASSET_ID]), a)
    assert channel_matches(NotificationChannelSpec(id="s", subjects=["self"]), a)
    # a machine alert still routes to the open channel as before
    assert channel_matches(NotificationChannelSpec(id="open"),
                           {"asset_id": "pump1", "subject": "critical"})


def test_loader_accepts_self_channel_and_clamps_knobs(tmp_path: Path) -> None:
    p = _cfg(tmp_path, notification_channels=[
        {"id": "ops", "name": "值班群", "subjects": ["self"],
         "assets": [SYSTEM_ASSET_ID]},
    ], workspace_budget_mb=-5, selfcheck_interval_s=-1,
        selfcheck_llm_success_min=1.7, selfcheck_queue_max=0)
    cfg = load_config(p)
    assert cfg.notification_channels[0].subjects == ["self"]
    assert cfg.workspace_budget_mb == 0        # clamped, not negative
    assert cfg.selfcheck_interval_s == 0.0
    assert cfg.selfcheck_llm_success_min == 1.0
    assert cfg.selfcheck_queue_max == 1


def test_loader_still_rejects_unknown_asset_and_subject(tmp_path: Path) -> None:
    p = _cfg(tmp_path, notification_channels=[
        {"id": "bad", "name": "x", "assets": ["ghost"]}])
    with pytest.raises(ValueError):
        load_config(p)
    with pytest.raises(OxError):
        notification_channel_from_dict(
            {"id": "bad", "name": "x", "subjects": ["bogus"]})


# --------------------------------------------------------------------------- #
# /api/self/* routes + stats/config exposure
# --------------------------------------------------------------------------- #
def test_self_alert_api_list_ack_and_learner_isolation(tmp_path: Path) -> None:
    store = AssetStore(tmp_path / "ws")
    _seed_alerts(store, SYSTEM_ASSET_ID, [
        {"ts": 100.0, "acked": False, "subject": "self",
         "overall_level": "critical", "dedup_key": "_system:scheduler_stall"},
        {"ts": 200.0, "acked": False, "subject": "self",
         "overall_level": "warn", "dedup_key": "_system:llm_queue"},
    ])
    c = _api_client(tmp_path)
    # the machine-asset route refuses the pseudo-asset (not a config asset)
    assert c.get(f"/api/assets/{SYSTEM_ASSET_ID}/alerts").json()["ok"] is False
    rows = c.get("/api/self/alerts").json()["data"]
    assert len(rows) == 2
    # signature required, same discipline as machine acks
    r = c.post("/api/self/alerts/100/ack", json={"ts": 100.0, "note": "已重启"})
    assert r.status_code == 400
    assert r.json()["code"] == "ack_operator_required"
    r = c.post("/api/self/alerts/100/ack",
               json={"ts": 100.0, "note": "已重启调度线程", "operator": "王工"})
    assert r.json()["data"]["acked"] is True
    remaining = c.get("/api/self/alerts").json()["data"]
    assert [a["ts"] for a in remaining] == [200.0]
    acked = next(a for a in c.get("/api/self/alerts?include_acked=true").json()["data"]
                 if a["ts"] == 100.0)
    assert acked["ack_by"] == "王工"
    # agent trouble is NOT machine maintenance knowledge: no feedback recorded
    assert store.read_feedback("pump1") == []
    assert store.read_feedback(SYSTEM_ASSET_ID) == []
    # bulk ack finishes the sweep
    r = c.post("/api/self/alerts/ack-all", json={"operator": "李工"})
    assert r.json()["data"]["acked"] == 1
    assert c.get("/api/self/alerts").json()["data"] == []


def test_fleet_ack_all_does_not_sweep_self_alerts(tmp_path: Path) -> None:
    """The fleet sweep is the post-outage MACHINE ack — agent incidents need
    their own deliberate handling, not a blanket clearance."""
    store = AssetStore(tmp_path / "ws")
    _seed_alerts(store, SYSTEM_ASSET_ID, [
        {"ts": 100.0, "acked": False, "subject": "self"}])
    _seed_alerts(store, "pump1", [
        {"ts": 300.0, "acked": False, "subject": "warn"}])
    c = _api_client(tmp_path)
    r = c.post("/api/alerts/ack-all", json={"operator": "王工"})
    assert r.json()["data"]["acked"] == 1
    assert len(c.get("/api/self/alerts").json()["data"]) == 1


def test_stats_and_config_expose_budget_knobs(tmp_path: Path) -> None:
    cfg_path = _cfg(tmp_path, workspace_budget_mb=64, selfcheck_interval_s=120)
    from fastapi.testclient import TestClient
    from oxpecker.server.app import create_app

    class _Stub:
        async def astart(self): pass
        async def aclose(self): pass

    c = TestClient(create_app(cfg_path, gateway=_Stub()))
    conf = c.get("/api/config").json()["data"]
    assert conf["workspace_budget_mb"] == 64
    assert conf["selfcheck_interval_s"] == 120.0
    assert "selfcheck_llm_success_min" in conf and "selfcheck_queue_max" in conf
    storage = c.get("/api/stats").json()["data"]["storage"]
    assert storage["budget_mb"] == 64
    assert storage["budget_sweep"] is None   # budget on, no sweep yet
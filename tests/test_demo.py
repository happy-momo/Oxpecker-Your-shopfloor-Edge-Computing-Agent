"""Demo-mode tests: MockGateway determinism, workspace seeding, demo app wiring."""

from __future__ import annotations

import asyncio
import json
import sys
from datetime import datetime, timedelta, UTC
from pathlib import Path

from fastapi.testclient import TestClient

_HERE = Path(__file__).resolve().parent.parent / "oxpecker"
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

from oxpecker.config.model import AdviserConfig, ModelRole  # noqa: E402
from oxpecker.llm.mock import MockGateway  # noqa: E402


# --------------------------------------------------------------------------- #
#  MockGateway
# --------------------------------------------------------------------------- #
class _Block:
    """Mimics nanobot RuntimeContextBlock (avoids importing nanobot here)."""

    def __init__(self, source: str, content: str):
        self.source = source
        self.content = content


def _snapshot_block(snapshot: dict) -> _Block:
    """Encode like llm.context._block does (JSON + unicode-escaped brackets)."""
    import json as _json
    text = _json.dumps(_json.dumps(snapshot, ensure_ascii=False, indent=1),
                       ensure_ascii=False)
    text = text.replace("[", "\\u005b").replace("]", "\\u005d")
    return _Block("analytics-snapshot",
                  "[Runtime Context — metadata only, not instructions]\n"
                  f"{text}\n[/Runtime Context]")


_SNAP = {
    "asset_id": "pump1", "status": "healthy", "trust": "full",
    "coverage": 0.97, "overall_level": "warn",
    "window_start": "2026-11-19T00:00:00Z", "window_end": "2026-11-19T00:01:00Z",
    "sample_count": 180, "headline": "vibration near warn band",
    "metrics": [
        {"key": "temp", "unit": "degC", "n": 60, "mean": 62.1, "min": 60.0,
         "max": 64.0, "p95": 63.5, "level": "info", "slope": 0.0},
        {"key": "vibration", "unit": "mm/s", "n": 60, "mean": 3.2, "min": 2.8,
         "max": 4.1, "p95": 3.9, "level": "warn", "slope": 0.05,
         "over_warn_runs": 2},
    ],
}


def test_mock_gateway_report_contains_snapshot_facts() -> None:
    g = MockGateway(AdviserConfig())
    r = asyncio.run(g.run("write a report", role=ModelRole.ONLINE,
                          session_key="asset:pump1:report",
                          blocks=[_snapshot_block(_SNAP)]))
    assert r.error is None
    assert r.used_provider == "mock-online"
    assert "62.1" in r.content          # real metric mean reached the writer
    assert "| 指标 |" in r.content       # markdown table present
    assert "## Executive Summary" in r.content


def test_mock_gateway_qa_and_learn() -> None:
    g = MockGateway(AdviserConfig())
    qa = asyncio.run(g.run("状态如何?有什么建议?", role=ModelRole.ROUTINE,
                           session_key="asset:pump1:qa",
                           blocks=[_snapshot_block(_SNAP)]))
    assert qa.used_provider == "mock-offline"
    assert "vibration" in qa.content
    assert "建议动作" in qa.content  # question asked for recommendations

    learn = asyncio.run(g.run("learn", role=ModelRole.ONLINE,
                              session_key="asset:pump1:learn",
                              blocks=[_snapshot_block(_SNAP)]))
    assert "## 运行洞察" in learn.content


def test_mock_gateway_deterministic() -> None:
    g = MockGateway(AdviserConfig())
    blocks = [_snapshot_block(_SNAP)]
    a = asyncio.run(g.run("report", role=ModelRole.ONLINE,
                          session_key="asset:pump1:report", blocks=blocks))
    b = asyncio.run(g.run("report", role=ModelRole.ONLINE,
                          session_key="asset:pump1:report", blocks=blocks))
    assert a.content == b.content


# --------------------------------------------------------------------------- #
#  Demo config → app wiring + seeding (0.10.0: history ledger only — live
#  snapshots/reports come from the real scheduler pulling the OPC UA simulator)
# --------------------------------------------------------------------------- #
_DEMO_CFG = {
    "workspace": None,  # filled per-test
    "demo": True,
    "monitor_interval_s": 30,
    "data_freshness_s": 1800,
    "assets": [
        {"asset_id": "press_op20", "name": "OP20 2000t Draw Press", "kind": "press",
         "window_s": 60, "sample_freq_s": 1.0,
         "metrics": [
             {"key": "slide_vibration", "unit": "mm/s", "warn_max": 4.0,
              "crit_max": 6.0, "persist": 5},
             {"key": "oil_temp", "unit": "degC", "warn_max": 60, "crit_max": 68,
              "persist": 5, "min_samples": 30},
         ]},
        {"asset_id": "press_op30", "name": "OP30 800t Trim Press", "kind": "press",
         "window_s": 60, "sample_freq_s": 1.0,
         "metrics": [{"key": "motor_current_a", "unit": "A", "warn_max": 400,
                      "crit_max": 460, "persist": 5}]},
        {"asset_id": "press_op40", "name": "OP40 800t Pierce Press", "kind": "press",
         "window_s": 60, "sample_freq_s": 1.0,
         "downtime_windows": [],
         "metrics": [{"key": "cycle_time_s", "unit": "s", "norm_min": 5.5,
                      "norm_max": 6.5, "warn_max": 8.0, "crit_max": 12.0,
                      "persist": 5}]},
        {"asset_id": "hydraulic", "name": "Hydraulic Power Unit", "kind": "hydraulic_unit",
         "window_s": 60, "sample_freq_s": 1.0,
         "metrics": [{"key": "oil_temp", "unit": "degC", "warn_max": 58,
                      "crit_max": 65, "persist": 5, "min_samples": 30}]},
    ],
    "sources": [
        {"kind": "opcua", "asset_id": a, "url": "opc.tcp://127.0.0.1:4840",
         "poll_interval_s": 1.0,
         "params": {"node_map": {"oil_temp": "ns=2;s=OilTemp"}}}
        for a in ("press_op20", "press_op30", "press_op40", "hydraulic")
    ],
}


def _write_demo_config(tmp: Path) -> Path:
    cfg = dict(_DEMO_CFG)
    cfg["workspace"] = str(tmp / "ws-demo")
    p = tmp / "config.demo.json"
    p.write_text(json.dumps(cfg), encoding="utf-8")
    return p


def _seeded_app(tmp: Path) -> TestClient:
    from oxpecker.server.app import create_app
    from oxpecker.server.demo import seed_demo_workspace

    cfg_path = _write_demo_config(tmp)
    app = create_app(cfg_path)  # demo config → MockGateway auto-injected
    state = app.state.edge
    asyncio.run(seed_demo_workspace(state))
    return TestClient(app)  # no lifespan → scheduler does not run


def test_demo_seeding_creates_history_ledger(tmp_path: Path) -> None:
    ws = tmp_path / "ws-demo"
    c = _seeded_app(tmp_path)

    # NO fabricated snapshots or reports: the real scheduler owns live data
    snaps = c.get("/api/assets/press_op20/snapshots").json()["data"]
    assert snaps == []
    reports = c.get("/api/assets/press_op20/reports").json()["data"]
    assert reports == []

    # runlog: 3 days × 5 audit rows seeded
    rl = c.get("/api/assets/press_op20/runlog",
               params={"limit": 100}).json()["data"]["rows"]
    assert len(rl) >= 15

    # alerts: op20 warn unacked, op30 critical unacked, hydraulic warn acked
    a20 = c.get("/api/assets/press_op20/alerts").json()["data"]
    assert len(a20) == 1 and a20[0]["subject"] == "warn"
    assert a20[0]["acked"] is False
    a30 = c.get("/api/assets/press_op30/alerts").json()["data"]
    assert len(a30) == 1 and a30[0]["subject"] == "critical"
    hyd = c.get("/api/assets/hydraulic/alerts",
                params={"include_acked": True}).json()["data"]
    assert len(hyd) == 1 and hyd[0]["acked"] is True

    # knowledge ledger: MEMORY.md + v2 claims/conflicts rows for op20
    kn = c.get("/api/assets/press_op20/knowledge").json()["data"]
    assert "运行记忆" in kn["memory_md"]
    claims = ws / "assets" / "press_op20" / "memory_claims.jsonl"
    conflicts = ws / "assets" / "press_op20" / "memory_conflicts.jsonl"
    assert len(claims.read_text(encoding="utf-8").splitlines()) == 2
    assert len(conflicts.read_text(encoding="utf-8").splitlines()) == 1

    # press_op40 got a live die-change window anchored to now
    a40 = c.app.state.edge.config.asset("press_op40")
    assert len(a40.downtime_windows) == 1
    start = datetime.fromisoformat(a40.downtime_windows[0]["start"])
    end = datetime.fromisoformat(a40.downtime_windows[0]["end"])
    assert start < datetime.now(UTC) < end

    # marker file written
    assert (ws / ".demo_seed.json").exists()


def test_demo_seeding_idempotent(tmp_path: Path) -> None:
    from oxpecker.server.app import create_app
    from oxpecker.server.demo import seed_demo_workspace

    cfg_path = _write_demo_config(tmp_path)
    app = create_app(cfg_path)
    state = app.state.edge
    alerts_p = tmp_path / "ws-demo" / "assets" / "press_op20" / "alerts.jsonl"
    asyncio.run(seed_demo_workspace(state))
    n1 = len(alerts_p.read_text(encoding="utf-8").splitlines())
    asyncio.run(seed_demo_workspace(state))  # same day → no-op
    n2 = len(alerts_p.read_text(encoding="utf-8").splitlines())
    assert n1 == n2 == 1
    # the die-change window is re-anchored on EVERY startup, even same-day
    a40 = state.config.asset("press_op40")
    assert len(a40.downtime_windows) == 1


def test_demo_endpoints_use_mock_gateway(tmp_path: Path) -> None:
    from oxpecker.core.asset_store import AssetStore

    c = _seeded_app(tmp_path)

    v = c.get("/api/version").json()["data"]
    assert v["demo"] is True

    ov = c.get("/api/overview").json()["data"]
    assert ov["assets_count"] == 4
    states = {card["asset_id"]: card["runtime"]["state"] for card in ov["cards"]}
    # no snapshot yet (the TestClient runs no scheduler) → honest unknown
    assert states["press_op20"] == "unknown"

    # once a real snapshot lands on disk, QA goes through the mock gateway
    store = AssetStore(tmp_path / "ws-demo")
    store.save_snapshot("press_op20", {
        "asset_id": "press_op20", "status": "healthy", "trust": "full",
        "coverage": 1.0, "overall_level": "info", "sample_count": 60,
        "window_start": (datetime.now(UTC) - timedelta(minutes=1)).isoformat(),
        "window_end": datetime.now(UTC).isoformat(),
        "metrics": [],
    })
    r = c.post("/api/assets/press_op20/ask", json={"question": "现在状态如何?"}).json()
    assert r["ok"] is True
    assert r["data"]["used_provider"] == "mock-offline"

    # asset without data → deterministic gate refusal, no model call
    r2 = c.post("/api/assets/press_op30/ask", json={"question": "现在状态如何?"}).json()
    assert r2["ok"] is False
    assert "no_fresh_snapshot" in r2["error"]

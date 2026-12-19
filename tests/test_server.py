"""HMI server tests — offline, no model, exercising the real FastAPI app with a
stubbed gateway and a temp workspace. The app's lifespan is NOT started by the
TestClient lifespan, so no scheduler loop runs; we drive write-side actions that
only touch deterministic paths or a stub model.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from fastapi.testclient import TestClient

_HERE = Path(__file__).resolve().parent.parent / "oxpecker"
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

from oxpecker.server.app import create_app  # noqa: E402
from datetime import UTC, datetime, timedelta
from oxpecker.ingest import create_source  # noqa: E402


# --------------------------------------------------------------------------- #
#  stub gateway — records calls, never hits the network
# --------------------------------------------------------------------------- #
class StubGateway:
    def __init__(self):
        self.calls = 0

    async def astart(self):
        pass

    async def aclose(self):
        pass

    async def run(self, prompt, *, role=None, session_key=None, blocks=None,
                  parse_json=False, model_preset=None, attributes=None,
                  ephemeral=False):
        self.calls += 1
        from oxpecker.llm.gateway import LLMResult
        return LLMResult(content="stub answer", used_provider="stub", degraded=False)


def _write_config(tmp: Path, *, fresh_snapshot: bool, min_samples: int = 30) -> Path:
    """Write a minimal config into tmp and optionally seed a fresh snapshot."""
    cfg = {
        "workspace": str(tmp / "ws"),
        # loopback bind: keeps the no-PIN loopback write exemption (0.8.8 P0-3)
        "hmi_host": "127.0.0.1",
        "assets": [{
            "asset_id": "pump1",
            "name": "test pump",
            "window_s": 60,
            "sample_freq_s": 1.0,
            "metrics": [{
                "key": "temp", "unit": "degC", "norm_max": 68,
                "warn_max": 68, "crit_max": 73, "persist": 5,
                "min_samples": min_samples, "description": "bearing temp",
            }],
        }],
        "sources": [{"kind": "opcua", "asset_id": "pump1",
                     "url": "opc.tcp://127.0.0.1:48400",
                     "params": {"node_map": {"temp": "ns=2;s=T"}}}],
        "data_freshness_s": 1800,
    }
    cfg_path = tmp / "config.json"
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
    if fresh_snapshot:
        _seed_fresh_snapshot(tmp / "ws", "pump1")
    return cfg_path


def _now_window() -> tuple[str, str]:
    """Now-relative (window_start, window_end) so the freshness gate accepts it."""
    from datetime import datetime, timedelta
    end = datetime.now(UTC)
    start = end - timedelta(minutes=1)
    fmt = lambda d: d.strftime("%Y-%m-%dT%H:%M:%SZ")
    return fmt(start), fmt(end)


def _seed_fresh_snapshot(ws: Path, asset_id: str) -> None:
    """Seed one healthy, fresh snapshot so read-gates pass (now-relative window)."""
    snap = {
        "asset_id": asset_id,
        "window_start": "2026-01-01T00:00:00Z",
        "window_end": "2026-01-01T00:01:00Z",
        "source": "test",
        "regime": "clean",
        "overall_level": "info",
        "status": "healthy",
        "trust": "full",
        "coverage": 1.0,
        "expected_samples": 60,
        "sample_count": 60,
        "headline": "Nominal",
        "metrics": [{
            "key": "temp", "unit": "degC", "n": 60, "mean": 62.0,
            "min": 60.0, "max": 64.0, "p95": 63.0, "level": "info",
        }],
    }
    start, end = _now_window()
    snap["window_start"], snap["window_end"] = start, end
    d = ws / "assets" / asset_id / "snapshots"
    d.mkdir(parents=True, exist_ok=True)
    safe = snap["window_end"].replace(":", "-").replace("/", "-")
    (d / f"{safe}.json").write_text(json.dumps(snap), encoding="utf-8")


def _make_app(tmp: Path, *, fresh: bool, stub: StubGateway,
              sim_endpoint: str = "") -> TestClient:
    cfg = _write_config(tmp, fresh_snapshot=fresh)
    app = create_app(cfg, gateway=stub)
    if sim_endpoint:
        # inject a REAL OPC UA source so run-now/monitor paths have data to
        # pull (the lifespan that normally builds sources doesn't run under
        # TestClient). 5 s window @ 1 Hz matches the OP20 1 s device tick.
        from conftest import pump1_node_map
        from oxpecker.config.model import SourceSpec, SourceKind
        spec = SourceSpec(kind=SourceKind.OPCUA, asset_id="pump1",
                          url=sim_endpoint, poll_interval_s=0.2,
                          params={"node_map": pump1_node_map()})
        app.state.edge.supervisor._sources["pump1"] = create_source(spec)
        state = app.state.edge
        state.config.assets[0].window_s = 5
        state.config.assets[0].metrics[0].min_samples = 0
    return TestClient(app)  # no lifespan → scheduler loop does not run


# --------------------------------------------------------------------------- #
#  read side
# --------------------------------------------------------------------------- #
def test_health_and_assets(tmp_path: Path) -> None:
    stub = StubGateway()
    c = _make_app(tmp_path, fresh=False, stub=stub)
    r = c.get("/api/health")
    assert r.status_code == 200
    data = r.json()["data"]
    # health now reports scheduler liveness honestly: the web loop has not
    # ticked yet under TestClient, so status must NOT claim ok
    assert data["status"] == "degraded"
    assert data["scheduler"]["running"] is False
    assert "gateway" in data

    r = c.get("/api/assets")
    assert r.status_code == 200
    cards = r.json()["data"]
    assert len(cards) == 1
    assert cards[0]["asset_id"] == "pump1"
    assert cards[0]["metrics"][0]["crit_max"] == 73
    assert cards[0]["runtime"]["status"] in ("unknown", "insufficient")


def test_overview(tmp_path: Path) -> None:
    stub = StubGateway()
    c = _make_app(tmp_path, fresh=True, stub=stub)
    r = c.get("/api/overview")
    assert r.status_code == 200
    cards = r.json()["data"]["cards"]
    assert len(cards) == 1
    rt = cards[0]["runtime"]
    assert rt["state"] in ("healthy", "stale")  # seeded snapshot present
    assert "coverage" in rt


def test_latest_snapshot_read(tmp_path: Path) -> None:
    stub = StubGateway()
    c = _make_app(tmp_path, fresh=True, stub=stub)
    r = c.get("/api/assets/pump1/latest-snapshot")
    assert r.status_code == 200
    body = r.json()["data"]
    assert body["ok"] is True
    assert body["snapshot"]["status"] == "healthy"


# --------------------------------------------------------------------------- #
#  gate: no fresh snapshot → ask refuses to drive the model
# --------------------------------------------------------------------------- #
def test_ask_refuses_without_fresh_snapshot(tmp_path: Path) -> None:
    stub = StubGateway()
    c = _make_app(tmp_path, fresh=False, stub=stub)
    r = c.post("/api/assets/pump1/ask", json={"question": "状态如何?"})
    body = r.json()
    # refusal is a 200 envelope with ok=false and no model call
    assert body["ok"] is False
    assert "no_fresh_snapshot" in (body["error"] or "")
    assert stub.calls == 0


def test_ask_allowed_with_fresh_snapshot(tmp_path: Path) -> None:
    stub = StubGateway()
    c = _make_app(tmp_path, fresh=True, stub=stub)
    r = c.post("/api/assets/pump1/ask",
               json={"question": "状态如何?", "allow_stale": True})
    body = r.json()
    # the seeded snapshot is now-relative and passes the gate normally;
    # allow_stale is a no-op here, so the answer is NOT degraded
    assert body["ok"] is True
    assert "stub answer" in body["data"]["content"]
    assert stub.calls == 1
    assert body["data"]["degraded"] is False
    # the override path (stale data + allow_stale) is covered by
    # test_gates.test_allow_stale_override_marks_degraded and test_e2e_flow


# --------------------------------------------------------------------------- #
#  report / runlog / feedback
# --------------------------------------------------------------------------- #
def test_reports_listing_empty(tmp_path: Path) -> None:
    stub = StubGateway()
    c = _make_app(tmp_path, fresh=False, stub=stub)
    r = c.get("/api/assets/pump1/reports")
    assert r.status_code == 200
    assert r.json()["data"] == []


def test_runlog_roundtrip(tmp_path: Path, pressline_server) -> None:
    stub = StubGateway()
    c = _make_app(tmp_path, fresh=False, stub=stub,
                  sim_endpoint=pressline_server.endpoint)
    # warm the real OPC UA poll loop in the portal's loop, then let the 5 s
    # window fill — run-now pulls [now-5s, now) and needs accumulated samples
    import asyncio

    async def warm():
        src = c.app.state.edge.supervisor._sources["pump1"]
        now = datetime.now(UTC)
        await src.pull(now - timedelta(seconds=1), now + timedelta(seconds=1))
        await asyncio.sleep(4.5)
    with c._portal_factory() as portal:
        portal.call(warm)
        # a run-now against the real source succeeds and writes a runlog entry
        r = c.post("/api/assets/pump1/run-now")
    assert r.status_code == 200
    assert r.json()["ok"] is True
    rl = c.get("/api/assets/pump1/runlog", params={"limit": 10})
    rows = rl.json()["data"]["rows"]
    assert any(x.get("kind") == "run_once" for x in rows)
    # manual runs are audited as actor=hmi (distinct from scheduler ticks)
    assert any(x.get("actor") == "hmi" for x in rows)


def test_feedback_roundtrip(tmp_path: Path) -> None:
    stub = StubGateway()
    c = _make_app(tmp_path, fresh=False, stub=stub)
    r = c.post("/api/assets/pump1/feedback", json={"note": "coupling loose yesterday"})
    assert r.status_code == 200 and r.json()["ok"] is True
    out = c.get("/api/assets/pump1/feedback").json()["data"]
    assert out and "coupling" in out[0]["note"]


def test_knowledge_view(tmp_path: Path) -> None:
    stub = StubGateway()
    c = _make_app(tmp_path, fresh=False, stub=stub)
    r = c.get("/api/assets/pump1/knowledge")
    assert r.status_code == 200
    assert "memory_md" in r.json()["data"]
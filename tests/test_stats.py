"""Fleet observability endpoint (/api/stats, 0.4.4).

Verifies the three derived views against seeded on-disk state:
  * provider success rate / latency — from audited runlog rows, with gate
    refusals excluded from the success rate;
  * alert MTTA — mean(acked_at - ts) over acked alerts;
  * storage — workspace byte size + retention caps reported per asset.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent.parent / "oxpecker"
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

from oxpecker.core.asset_store import AssetStore  # noqa: E402


def _seed_runlog(store: AssetStore, asset_id: str, rows: list[dict]) -> None:
    p = store.asset_dir(asset_id) / "runlog.jsonl"
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "a", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


def _seed_alerts(store: AssetStore, asset_id: str, rows: list[dict]) -> None:
    p = store.asset_dir(asset_id) / "alerts.jsonl"
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "a", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


def _client(tmp: Path):
    from fastapi.testclient import TestClient
    from oxpecker.server.app import create_app

    cfg = {
        "workspace": str(tmp / "ws"),
        "assets": [{"asset_id": "pump1", "name": "p", "window_s": 60,
                    "metrics": [{"key": "temp", "unit": "degC"}]}],
        "sources": [{"kind": "opcua", "asset_id": "pump1",
                     "url": "opc.tcp://127.0.0.1:48400",
                     "params": {"node_map": {"temp": "ns=2;s=T"}}}],
    }
    (tmp / "config.json").write_text(json.dumps(cfg), encoding="utf-8")

    class _Stub:
        async def astart(self): pass
        async def aclose(self): pass
        async def run(self, *a, **k):
            from oxpecker.llm.gateway import LLMResult
            return LLMResult(content="stub")

    return TestClient(create_app(tmp / "config.json", gateway=_Stub()))


def test_stats_provider_success_and_latency(tmp_path: Path) -> None:
    store = AssetStore(tmp_path / "ws")
    _seed_runlog(store, "pump1", [
        {"timestamp": "2026-11-23T10:00:00+00:00", "date": "2026-11-23",
         "kind": "qa", "outcome": "ok", "elapsed_s": 1.2, "actor": "hmi"},
        {"timestamp": "2026-11-23T10:01:00+00:00", "date": "2026-11-23",
         "kind": "qa", "outcome": "ok", "elapsed_s": 2.4, "actor": "hmi"},
        {"timestamp": "2026-11-23T10:02:00+00:00", "date": "2026-11-23",
         "kind": "deep_report", "outcome": "provider_failed", "reason": "boom",
         "actor": "hmi"},
        # gate refusal — must NOT count into provider success rate
        {"timestamp": "2026-11-23T10:03:00+00:00", "date": "2026-11-23",
         "kind": "qa", "outcome": "gated", "reason": "no_fresh_snapshot: stale",
         "actor": "hmi"},
    ])
    c = _client(tmp_path)
    d = c.get("/api/stats").json()["data"]
    p = d["providers"]
    assert p["calls"] == 3            # gated row excluded
    assert p["ok"] == 2
    assert p["success_rate"] == round(2 / 3, 3)
    assert p["avg_elapsed_s"] == 1.8  # (1.2 + 2.4) / 2
    assert d["providers"]["gated_refusals"] == 1


def test_stats_mtta(tmp_path: Path) -> None:
    store = AssetStore(tmp_path / "ws")
    t0 = 1000.0
    _seed_alerts(store, "pump1", [
        {"ts": t0, "acked": True, "acked_at": t0 + 60, "subject": "warn"},
        {"ts": t0 + 100, "acked": True, "acked_at": t0 + 260, "subject": "critical"},
        {"ts": t0 + 500, "acked": False, "acked_at": None, "subject": "warn"},
    ])
    c = _client(tmp_path)
    d = c.get("/api/stats").json()["data"]
    # acked gaps: 60s and 160s → MTTA 110; unacked row ignored
    assert d["alerts"]["mtta_s"] == 110.0
    assert d["alerts"]["unacked"] == 1
    a = next(x for x in d["assets"] if x["asset_id"] == "pump1")
    assert a["unacked_alerts"] == 1
    assert a["alert_count"] == 3


def test_stats_storage_and_caps(tmp_path: Path) -> None:
    store = AssetStore(tmp_path / "ws")
    store.save_snapshot("pump1", {"window_end": "2026-11-23T10:00:00+00:00",
                                  "sample_count": 5})
    c = _client(tmp_path)
    d = c.get("/api/stats").json()["data"]
    a = next(x for x in d["assets"] if x["asset_id"] == "pump1")
    assert a["snapshot_count"] == 1
    assert a["snapshot_cap"] > 0 and a["runlog_cap"] > 0
    assert d["storage"]["workspace_bytes"] > 0
    assert d["storage"]["disk_free_bytes"] > 0


def test_stats_empty_workspace(tmp_path: Path) -> None:
    """A cold deployment must return a well-formed skeleton, not an error."""
    c = _client(tmp_path)
    d = c.get("/api/stats").json()
    assert d["ok"] is True
    assert d["data"]["providers"]["calls"] == 0
    assert d["data"]["providers"]["success_rate"] is None
    assert d["data"]["alerts"]["mtta_s"] is None


def test_stats_payload_cached_within_ttl(tmp_path: Path) -> None:
    """Repeat polls inside the TTL share one aggregation (Settings polls 60s,
    several tabs at once); the expensive ledger scan must not run per scrape."""
    c = _client(tmp_path)
    d1 = c.get("/api/stats").json()["data"]
    d2 = c.get("/api/stats").json()["data"]
    # same generated_at ⇒ served from the payload cache, not recomputed
    assert d1["generated_at"] == d2["generated_at"]


def test_stats_does_not_block_event_loop(tmp_path: Path, monkeypatch) -> None:
    """The aggregation runs in a worker thread — a slow /stats must not stall
    unrelated handlers (the credential panel behind it stayed frozen for 10s+
    when the scan ran inline on the loop). Driven on one loop, test_bus style."""
    import asyncio
    import time as _time
    import httpx
    from oxpecker.server import router_stats

    real_collect = router_stats._collect_stats

    def slow_collect(state):
        _time.sleep(0.5)  # stand-in for a multi-second ledger scan
        return real_collect(state)

    monkeypatch.setattr(router_stats, "_collect_stats", slow_collect)
    c = _client(tmp_path)

    async def scenario() -> None:
        async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=c.app),
                base_url="http://test") as ac:
            stats_task = asyncio.create_task(ac.get("/api/stats", timeout=10))
            await asyncio.sleep(0.1)  # stats is now inside its worker thread
            t0 = _time.monotonic()
            v = await ac.get("/api/version", timeout=10)
            latency = _time.monotonic() - t0
            assert v.status_code == 200
            assert latency < 0.4, f"event loop stalled {latency:.2f}s behind /stats"
            s = await stats_task
            assert s.json()["ok"] is True

    asyncio.run(scenario())

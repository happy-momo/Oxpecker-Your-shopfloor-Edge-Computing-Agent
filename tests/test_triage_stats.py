"""W1 — triage-card quality baseline (does the advice actually help?).

The product's core numbers: cards delivered vs honest refusals, and the
operator useful-rate from explicit votes only. All inputs are ledgers that
already exist (runlog kind="triage", feedback kind="triage_vote") — these
tests seed them on disk and assert the /api/stats aggregate: totals over ALL
history, per-asset only where data exists, and an 8-ISO-week trend bounded by
the 56-day cutoff.
"""

from __future__ import annotations

import json
from datetime import datetime, UTC
from pathlib import Path

from oxpecker.core.asset_store import AssetStore

from test_stats import _client, _seed_runlog


def _seed_votes(store: AssetStore, asset_id: str, rows: list[dict]) -> None:
    p = store.asset_dir(asset_id) / "feedback.jsonl"
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "a", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


def _triage_row(ts: float, outcome: str) -> dict:
    return {"timestamp": datetime.fromtimestamp(ts, tz=UTC).isoformat(),
            "kind": "triage", "outcome": outcome, "actor": "hmi"}


def _vote_row(ts: float, verdict: str) -> dict:
    return {"timestamp": datetime.fromtimestamp(ts, tz=UTC).isoformat(),
            "kind": "triage_vote", "verdict": verdict, "note": "vote"}


def test_triage_totals_cards_refused_and_useful_rate(tmp_path: Path) -> None:
    now = datetime.now(UTC).timestamp()
    store = AssetStore(tmp_path / "ws")
    _seed_runlog(store, "pump1", [
        _triage_row(now - 3600, "ok"),
        _triage_row(now - 3000, "ok"),
        # a degraded card still delivers deterministic facts → counts as a card
        _triage_row(now - 2400, "degraded"),
        # gate refusal — honest refusal, NOT a model failure
        _triage_row(now - 1800, "gated"),
        # provider failure — neither card nor refusal
        _triage_row(now - 1200, "provider_failed"),
        # non-triage rows must not leak into the baseline
        {"timestamp": datetime.fromtimestamp(now - 600, tz=UTC).isoformat(),
         "kind": "qa", "outcome": "ok", "actor": "hmi"},
    ])
    _seed_votes(store, "pump1", [
        _vote_row(now - 3500, "useful"),
        _vote_row(now - 2900, "useful"),
        _vote_row(now - 2300, "not_useful"),
        # a handling note is NOT a vote — silence is not consent
        {"timestamp": datetime.fromtimestamp(now - 500, tz=UTC).isoformat(),
         "kind": "note", "note": "换了滤芯"},
    ])
    c = _client(tmp_path)
    t = c.get("/api/stats").json()["data"]["triage"]
    totals = t["totals"]
    assert totals["cards"] == 3
    assert totals["ok"] == 2 and totals["degraded"] == 1
    assert totals["refused"] == 1
    assert totals["useful"] == 2 and totals["not_useful"] == 1
    assert totals["votes"] == 3
    assert totals["useful_rate"] == round(2 / 3, 3)
    # single-asset fleet: per-asset mirrors the totals
    assert t["per_asset"]["pump1"]["cards"] == 3
    # every seeded row is inside the 56-day window → one weekly bucket
    assert len(t["weekly"]) == 1
    w = t["weekly"][0]
    y, wk, _ = datetime.fromtimestamp(now, tz=UTC).isocalendar()
    assert w["week"] == f"{y}-W{wk:02d}"
    assert w["cards"] == 3 and w["votes"] == 3


def test_triage_weekly_cutoff_and_per_asset_scope(tmp_path: Path) -> None:
    """Old history counts into totals but not the trend; assets without any
    triage rows or votes stay OUT of per_asset (no zero-row noise)."""
    now = datetime.now(UTC).timestamp()
    store = AssetStore(tmp_path / "ws")
    _seed_runlog(store, "pump1", [
        _triage_row(now - 70 * 86400, "ok"),   # beyond the 56-day cutoff
        _triage_row(now - 86400, "gated"),
    ])
    _seed_votes(store, "pump1", [_vote_row(now - 70 * 86400, "useful")])
    c = _client(tmp_path)
    t = c.get("/api/stats").json()["data"]["triage"]
    assert t["totals"]["cards"] == 1 and t["totals"]["refused"] == 1
    assert t["totals"]["useful"] == 1
    # only the recent refusal survives into the weekly trend
    assert len(t["weekly"]) == 1
    assert t["weekly"][0]["cards"] == 0 and t["weekly"][0]["refused"] == 1
    assert "pump1" in t["per_asset"]


def test_triage_empty_workspace_skeleton(tmp_path: Path) -> None:
    """A cold deployment: well-formed zeros, useful_rate None (no votes yet —
    the honest answer, not a fabricated 0% or 100%)."""
    c = _client(tmp_path)
    t = c.get("/api/stats").json()["data"]["triage"]
    assert t["totals"]["cards"] == 0 and t["totals"]["refused"] == 0
    assert t["totals"]["votes"] == 0 and t["totals"]["useful_rate"] is None
    assert t["per_asset"] == {} and t["weekly"] == []


def test_triage_baseline_from_real_vote_api(tmp_path: Path) -> None:
    """End-to-end plumbing: the vote the UI sends lands in feedback.jsonl with
    kind="triage_vote" and shows up in the aggregate without any new state."""
    import json as _json
    from fastapi.testclient import TestClient
    from oxpecker.server.app import create_app

    cfg = {
        "workspace": str(tmp_path / "ws"),
        "assets": [{"asset_id": "pump1", "name": "p", "window_s": 60,
                    "metrics": [{"key": "temp", "unit": "degC"}]}],
        "sources": [],
        "hmi_host": "127.0.0.1",   # loopback bind → local writes allowed
    }
    (tmp_path / "config.json").write_text(_json.dumps(cfg), encoding="utf-8")

    class _Stub:
        async def astart(self): pass
        async def aclose(self): pass

    c = TestClient(create_app(tmp_path / "config.json", gateway=_Stub()))
    r = c.post("/api/assets/pump1/triage/vote",
               json={"verdict": "useful", "operator": "王工"})
    assert r.status_code == 200 and r.json()["ok"] is True
    r = c.post("/api/assets/pump1/triage/vote", json={"verdict": "not_useful"})
    assert r.status_code == 200
    # /stats caches within a TTL — read the fresh aggregate via a new client
    c2 = _client(tmp_path)
    t = c2.get("/api/stats").json()["data"]["triage"]
    assert t["totals"]["votes"] == 2
    assert t["totals"]["useful"] == 1 and t["totals"]["not_useful"] == 1
    assert t["totals"]["useful_rate"] == 0.5
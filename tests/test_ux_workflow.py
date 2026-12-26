"""UX-workflow backend tests (0.4.3): ack loop, audit, pagination, CSV,
threshold editing, mock failure injection, honest health.

Covers the M-A/M-B/M-D milestone backend work:
  * MB1  — ack with note (persisted + echoed to feedback), bulk ack per asset
           and fleet-wide, ack/feedback/qa land in runlog
  * MD1  — runlog cursor pagination + CSV export; actor/elapsed fields;
           /api/health reports scheduler liveness honestly
  * MA4  — report/learn return a task token immediately (background execution)
  * MD4  — threshold PATCH: validation, atomic config write, runlog audit
  * F7   — MockGateway deterministic failure injection
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

_HERE = Path(__file__).resolve().parent.parent / "oxpecker"
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from oxpecker.config.model import AdviserConfig, AssetSpec, MetricSpec  # noqa: E402
from oxpecker.server.alerts import acknowledge_many  # noqa: E402
from oxpecker.llm.mock import MockGateway  # noqa: E402
from oxpecker.config.model import ModelRole  # noqa: E402


def _asset(tmp: Path) -> tuple[AdviserConfig, AssetSpec]:
    asset = AssetSpec(
        asset_id="pump1", name="Test Pump", window_s=60, sample_freq_s=1.0,
        metrics=[MetricSpec(key="temp", unit="degC", warn_max=68, crit_max=73,
                            persist=1)],
    )
    cfg = AdviserConfig(workspace=tmp, assets=[asset])
    return cfg, asset


def _seed_alerts(tmp: Path, n: int = 3, subject: str = "warn") -> None:
    """Seed alert rows into the SAME workspace the config points at (tmp/ws)."""
    from oxpecker.core.asset_store import AssetStore
    store = AssetStore(tmp / "ws")
    now = time.time()
    for i in range(n):
        rec = {
            "asset_id": "pump1", "state": "healthy", "subject": subject,
            "reason": "over warn band", "overall_level": subject,
            "headline": f"alert {i}", "window_end": "", "ts": now + i,
            "acked": False, "acked_at": None, "dedup_key": f"pump1:{subject}",
        }
        p = store.asset_dir("pump1") / "alerts.jsonl"
        with open(p, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")


import time  # noqa: E402


# --------------------------------------------------------------------------- #
# MB1: ack workflow
# --------------------------------------------------------------------------- #
def _state_for(tmp: Path) -> Any:
    """AppState over the SAME workspace the HTTP config uses (tmp/ws)."""
    from oxpecker.server.deps import AppState
    cfg, asset = _asset(tmp / "ws")
    from oxpecker.core.asset_store import AssetStore
    store = AssetStore(tmp / "ws")
    return AppState(cfg, store, gateway=_Stub())


class _Stub:
    async def astart(self): pass
    async def aclose(self): pass

    async def run(self, *a, **k):
        from oxpecker.llm.gateway import LLMResult
        return LLMResult(content="stub", used_provider="stub", degraded=False)


def test_ack_with_note_persists_and_feeds_feedback(tmp_path: Path) -> None:
    _seed_alerts(tmp_path, n=1)
    c = _client(tmp_path)
    # read the seeded alert's ts via the API
    alerts = c.get("/api/assets/pump1/alerts").json()["data"]
    assert len(alerts) == 1
    ts_val = alerts[0]["ts"]
    # ack through the HTTP endpoint with a handling note
    r = c.post(f"/api/assets/pump1/alerts/{ts_val}/ack", json={"ts": ts_val, "operator": "operator",
                                                               "note": "replaced coupling"})
    assert r.json()["ok"] is True and r.json()["data"]["acked"] is True
    # note persisted on the alert
    alerts = c.get("/api/assets/pump1/alerts", params={"include_acked": "true"}).json()["data"]
    assert alerts[0]["acked"] is True
    assert alerts[0]["ack_note"] == "replaced coupling"
    # the note must reach the learn loop via the feedback ledger
    fb = c.get("/api/assets/pump1/feedback").json()["data"]
    assert any("告警处理" in f.get("note", "") and "coupling" in f.get("note", "")
               for f in fb)


def test_ack_writes_runlog(tmp_path: Path) -> None:
    _seed_alerts(tmp_path, n=1)
    c = _client(tmp_path)
    alerts = c.get("/api/assets/pump1/alerts").json()["data"]
    ts_val = alerts[0]["ts"]
    c.post(f"/api/assets/pump1/alerts/{ts_val}/ack",
               json={"ts": ts_val, "note": "ok", "operator": "operator"})
    rl = c.get("/api/assets/pump1/runlog", params={"limit": 10}).json()["data"]["rows"]
    assert any(e.get("kind") == "ack" for e in rl)
    ack_rows = [e for e in rl if e.get("kind") == "ack"]
    assert ack_rows[-1].get("elapsed_s") is not None


def test_ack_all_fleet_endpoint(tmp_path: Path) -> None:
    _seed_alerts(tmp_path, n=3, subject="warn")
    c = _client(tmp_path)
    r = c.post("/api/alerts/ack-all", json={"subject": "warn", "note": "storm passed",
                                                "operator": "operator"})
    assert r.json()["ok"] is True
    assert r.json()["data"]["acked"] == 3
    alerts = c.get("/api/assets/pump1/alerts").json()["data"]
    assert alerts == [], "all unacked warn alerts must be acked"
    # audited + feedback echo
    rl = c.get("/api/assets/pump1/runlog", params={"limit": 10}).json()["data"]["rows"]
    assert any(e.get("kind") == "ack" for e in rl)
    fb = c.get("/api/assets/pump1/feedback").json()["data"]
    assert any("批量确认" in f.get("note", "") for f in fb)


@pytest.mark.asyncio
async def test_ack_many_per_subject(tmp_path: Path) -> None:
    _seed_alerts(tmp_path, n=2, subject="warn")
    _seed_alerts(tmp_path, n=2, subject="critical")
    state = _state_for(tmp_path)
    n = await acknowledge_many(state, "pump1", subject="critical", note="bulk")
    assert n == 2
    p = state.store.asset_dir("pump1") / "alerts.jsonl"
    recs = [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]
    acked_subjects = {r["subject"] for r in recs if r["acked"]}
    assert acked_subjects == {"critical"}
    unacked = [r for r in recs if not r["acked"]]
    assert len(unacked) == 2 and all(r["subject"] == "warn" for r in unacked)


# --------------------------------------------------------------------------- #
# MD1: pagination + CSV + honest health (HTTP level)
# --------------------------------------------------------------------------- #
def _write_config(tmp: Path) -> Path:
    cfg = {
        "workspace": str(tmp / "ws"),
        # loopback bind: the no-PIN write guard (0.8.8 P0-3) exempts
        # loopback callers only when the server is NOT network-exposed
        "hmi_host": "127.0.0.1",
        "assets": [{"asset_id": "pump1", "name": "p", "window_s": 60,
                    "metrics": [{"key": "temp", "unit": "degC",
                                 "warn_max": 68, "crit_max": 73}]}],
        "sources": [{"kind": "opcua", "asset_id": "pump1",
                     "url": "opc.tcp://127.0.0.1:48400",
                     "params": {"node_map": {"temp": "ns=2;s=T"}}}],
    }
    p = tmp / "config.json"
    p.write_text(json.dumps(cfg), encoding="utf-8")
    return p


class _Stub2:
    async def astart(self): pass
    async def aclose(self): pass

    async def run(self, *a, **k):
        from oxpecker.llm.gateway import LLMResult
        return LLMResult(content="stub", used_provider="stub", degraded=False)


def _client(tmp: Path) -> TestClient:
    from oxpecker.server.app import create_app
    return TestClient(create_app(_write_config(tmp), gateway=_Stub2()))


def test_runlog_pagination_and_csv(tmp_path: Path) -> None:
    c = _client(tmp_path)
    # generate >5 audit rows via repeated feedback posts (distinct notes so
    # same-second rows stay distinguishable)
    for i in range(6):
        r = c.post("/api/assets/pump1/feedback", json={"note": f"unique note {i}"})
        assert r.json()["ok"] is True
    r = c.get("/api/assets/pump1/runlog", params={"limit": 3})
    data = r.json()["data"]
    assert len(data["rows"]) == 3
    assert data["total"] >= 6
    assert data["next_before"] == 3, "full page must carry the offset cursor"
    # follow the cursor: next page, no overlap with page 1 (offset cursors are
    # positional; identical same-second rows are fine, positions are not)
    r2 = c.get("/api/assets/pump1/runlog",
               params={"limit": 3, "before": data["next_before"]})
    rows2 = r2.json()["data"]["rows"]
    assert len(rows2) >= 3
    # identify rows by their feedback detail (each note is unique)
    details1 = {x.get("detail", "") for x in data["rows"]}
    details2 = {x.get("detail", "") for x in rows2}
    assert not (details1 & details2), "pages must not overlap"
    # CSV export includes header + the audited rows
    rc = c.get("/api/assets/pump1/runlog.csv")
    assert rc.status_code == 200
    assert rc.text.startswith("timestamp,date,kind,outcome")
    assert "feedback" in rc.text


def test_feedback_and_qa_audited(tmp_path: Path) -> None:
    c = _client(tmp_path)
    c.post("/api/assets/pump1/feedback", json={"note": "coupling loose"})
    r = c.get("/api/assets/pump1/runlog", params={"limit": 10})
    kinds = [x.get("kind") for x in r.json()["data"]["rows"]]
    assert "feedback" in kinds
    # QA is audited even when refused (no fresh snapshot in this cold workspace)
    c.post("/api/assets/pump1/ask", json={"question": "status?"})
    r = c.get("/api/assets/pump1/runlog", params={"limit": 10})
    kinds = [x.get("kind") for x in r.json()["data"]["rows"]]
    assert "qa" in kinds


def test_health_reports_scheduler_liveness(tmp_path: Path) -> None:
    c = _client(tmp_path)
    r = c.get("/api/health")
    data = r.json()["data"]
    # TestClient never runs the scheduler loop: status must be degraded, not ok
    assert data["status"] == "degraded"
    assert data["scheduler"]["running"] is False
    assert data["gateway"] == "_Stub2"


def test_feedback_note_length_bounded(tmp_path: Path) -> None:
    c = _client(tmp_path)
    r = c.post("/api/assets/pump1/feedback", json={"note": "x" * 3000})
    assert r.status_code == 422  # pydantic max_length


# --------------------------------------------------------------------------- #
# MA4: report/learn return tokens immediately
# --------------------------------------------------------------------------- #
def test_report_returns_token_without_blocking(tmp_path: Path) -> None:
    c = _client(tmp_path)
    import time as _t
    t0 = _t.time()
    r = c.post("/api/assets/pump1/report")
    dt = _t.time() - t0
    assert r.status_code == 200
    data = r.json()["data"]
    assert data.get("token"), "token must be returned immediately"
    assert dt < 5.0, f"report endpoint must not block ({dt:.1f}s)"


def test_learn_returns_token_without_blocking(tmp_path: Path) -> None:
    c = _client(tmp_path)
    r = c.post("/api/assets/pump1/learn")
    assert r.json()["data"].get("token")


# --------------------------------------------------------------------------- #
# MD4: threshold editing
# --------------------------------------------------------------------------- #
def test_threshold_patch_validates_and_persists(tmp_path: Path) -> None:
    c = _client(tmp_path)
    r = c.patch("/api/assets/pump1/metrics/temp/thresholds",
                json={"warn_max": 70, "crit_max": 75})
    assert r.status_code == 200
    data = r.json()["data"]
    assert data["changed"]["warn_max"] == [68, 70]
    # persisted to the config file
    raw = json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))
    m = raw["assets"][0]["metrics"][0]
    assert m["warn_max"] == 70 and m["crit_max"] == 75
    # audited
    rl = c.get("/api/assets/pump1/runlog", params={"limit": 5})
    assert any(x.get("kind") == "threshold_edit" for x in rl.json()["data"]["rows"])


def test_threshold_patch_synchronizes_generated_asset_profile(tmp_path: Path) -> None:
    c = _client(tmp_path)
    r = c.patch("/api/assets/pump1/metrics/temp/thresholds",
                json={"norm_min": 10, "norm_max": 65, "warn_max": 70, "crit_max": 75})
    assert r.status_code == 200 and r.json()["ok"] is True
    profile = c.app.state.edge.store.read_asset_md("pump1")
    assert "normal=[10.0,65.0]" in profile
    assert "warn=[-inf,70]" in profile


def test_threshold_patch_updates_normal_bounds(tmp_path: Path) -> None:
    c = _client(tmp_path)
    r = c.patch("/api/assets/pump1/metrics/temp/thresholds",
                json={"norm_min": 40, "norm_max": 70})
    assert r.status_code == 200 and r.json()["ok"] is True
    data = r.json()["data"]
    assert data["changed"]["norm_min"] == [None, 40]
    assert data["changed"]["norm_max"] == [None, 70]
    assert data["metric"]["norm_min"] == 40
    assert data["metric"]["norm_max"] == 70
    raw = json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))
    metric = raw["assets"][0]["metrics"][0]
    assert metric["norm_min"] == 40 and metric["norm_max"] == 70


def test_calibration_returns_complete_uat_candidate_and_replaces_old_bounds(
        tmp_path: Path) -> None:
    """The original two-sided suggestion conflict must be resolved by the
    same response, not by asking the engineer to derive a missing normal band."""
    c = _client(tmp_path)
    snapshots = c.app.state.edge.store.snapshots_dir("pump1")
    for i in range(10):
        snapshots.joinpath(f"calibration-{i:02}.json").write_text(json.dumps({
            "status": "healthy",
            "metrics": [{"key": "temp", "n": 30, "p50": 0.303,
                         "p95": 0.343, "std": 0.028, "min": 0.25}],
        }), encoding="utf-8")
    r = c.get("/api/assets/pump1/metrics/temp/calibration")
    assert r.status_code == 200 and r.json()["ok"] is True
    data = r.json()["data"]
    assert data["sufficient"] is True and data["total_samples"] == 300
    suggest = data["suggest"]
    assert set(suggest) == {"norm_min", "norm_max", "warn_min", "warn_max",
                            "crit_min", "crit_max"}
    assert suggest["norm_min"] is not None
    from oxpecker.server.band_check import validate_band_overlap
    assert validate_band_overlap(suggest) is None
    # Reproduce the old normal band without the old alarm bounds (the latter
    # would conflict with it even at config-load time). Merging only warn/crit
    # from the response then retains the conflict and must remain rejected.
    raw = json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))
    raw["assets"][0]["metrics"][0].update({
        "norm_min": 0.1385, "norm_max": 0.4155,
        "warn_min": None, "warn_max": None,
        "crit_min": None, "crit_max": None,
    })
    (tmp_path / "config.json").write_text(json.dumps(raw), encoding="utf-8")
    from oxpecker.server.app import create_app
    c = TestClient(create_app(tmp_path / "config.json", gateway=_Stub2()))
    legacy = c.patch("/api/assets/pump1/metrics/temp/thresholds", json={
        name: suggest[name] for name in ("warn_min", "warn_max", "crit_min", "crit_max")})
    assert legacy.json()["ok"] is False
    saved = c.patch("/api/assets/pump1/metrics/temp/thresholds",
                    json={**suggest, "replace": True})
    assert saved.json()["ok"] is True, saved.text
    assert saved.json()["data"]["metric"]["norm_min"] == suggest["norm_min"]
    profile = c.app.state.edge.store.read_asset_md("pump1")
    assert f"normal=[{suggest['norm_min']},{suggest['norm_max']}]" in profile


def test_threshold_replacement_clears_bounds_without_changing_legacy_nulls(
        tmp_path: Path) -> None:
    c = _client(tmp_path)
    keep = c.patch("/api/assets/pump1/metrics/temp/thresholds",
                   json={"warn_max": None})
    assert keep.json()["ok"] is True
    assert keep.json()["data"]["changed"] == {}
    assert keep.json()["data"]["metric"]["warn_max"] == 68
    replaced = c.patch("/api/assets/pump1/metrics/temp/thresholds", json={
        "replace": True, "norm_min": 1, "norm_max": 2,
        "warn_max": 3, "crit_max": 4,
    })
    assert replaced.json()["ok"] is True, replaced.text
    metric = replaced.json()["data"]["metric"]
    assert metric["warn_min"] is None and metric["crit_min"] is None
    raw = json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))
    assert raw["assets"][0]["metrics"][0].get("warn_min") is None
    assert raw["assets"][0]["metrics"][0].get("crit_min") is None


def test_threshold_replacement_rejects_bad_snapshot_without_side_effects(
        tmp_path: Path) -> None:
    c = _client(tmp_path)
    cfg_path = tmp_path / "config.json"
    old_config = cfg_path.read_bytes()
    old_profile = c.app.state.edge.store.asset_md("pump1").read_bytes()
    old_audit = c.app.state.edge.store.runlog_path("pump1").read_bytes() \
        if c.app.state.edge.store.runlog_path("pump1").exists() else b""
    rejected = c.patch("/api/assets/pump1/metrics/temp/thresholds", json={
        "replace": True, "norm_min": 0, "norm_max": 10, "crit_max": 5,
    })
    assert rejected.json()["ok"] is False
    assert cfg_path.read_bytes() == old_config
    assert c.app.state.edge.store.asset_md("pump1").read_bytes() == old_profile
    assert c.app.state.edge.config.asset("pump1").metric("temp").crit_max == 73
    current_audit = c.app.state.edge.store.runlog_path("pump1").read_bytes() \
        if c.app.state.edge.store.runlog_path("pump1").exists() else b""
    assert current_audit == old_audit


def test_threshold_replacement_persist_failure_has_no_side_effects(
        tmp_path: Path, monkeypatch) -> None:
    c = _client(tmp_path)
    cfg_path = tmp_path / "config.json"
    old_config = cfg_path.read_bytes()
    old_profile = c.app.state.edge.store.asset_md("pump1").read_bytes()

    def fail_commit(*args, **kwargs):
        raise RuntimeError("injected configuration commit failure")

    monkeypatch.setattr("oxpecker.core.asset_store.persist_config_json", fail_commit)
    response = c.patch("/api/assets/pump1/metrics/temp/thresholds",
                       json={"replace": True, "warn_max": 70, "crit_max": 75})
    assert response.json()["ok"] is False
    assert response.json()["code"] == "cfg_persist_failed"
    assert cfg_path.read_bytes() == old_config
    assert c.app.state.edge.store.asset_md("pump1").read_bytes() == old_profile
    assert c.app.state.edge.config.asset("pump1").metric("temp").warn_max == 68
    backups = list(tmp_path.glob("config.json.bak-*"))
    assert backups and all(p.read_bytes() == old_config for p in backups)


def test_calibration_insufficient_and_invalid_snapshot_stats(tmp_path: Path) -> None:
    c = _client(tmp_path)
    r = c.get("/api/assets/pump1/metrics/temp/calibration").json()["data"]
    assert r["sufficient"] is False and r["needed"] == 10
    snapshots = c.app.state.edge.store.snapshots_dir("pump1")
    for i in range(10):
        snapshots.joinpath(f"calibration-{i:02}.json").write_text(json.dumps({
            "status": "offline" if i == 0 else "healthy",
            "metrics": [{"key": "temp", "n": 5, "p50": 1,
                         "p95": 1, "std": 0, "min": 0}],
        }), encoding="utf-8")
    r = c.get("/api/assets/pump1/metrics/temp/calibration").json()["data"]
    assert r["sufficient"] is False and r["snapshots"] == 9
    for i in range(10):
        snapshots.joinpath(f"calibration-{i:02}.json").write_text(json.dumps({
            "status": "healthy", "metrics": [{"key": "temp", "n": 30}],
        }), encoding="utf-8")
    r = c.get("/api/assets/pump1/metrics/temp/calibration").json()["data"]
    assert r["sufficient"] is False and "percentile" in r["reason"]


def test_threshold_patch_rejects_normal_bounds_that_conflict_with_critical(
        tmp_path: Path) -> None:
    c = _client(tmp_path)
    r = c.patch("/api/assets/pump1/metrics/temp/thresholds",
                json={"norm_min": 60, "norm_max": 80})
    assert r.json()["ok"] is False
    assert "normal" in r.json()["error"]


def test_threshold_patch_rejects_inverted_band(tmp_path: Path) -> None:
    c = _client(tmp_path)
    r = c.patch("/api/assets/pump1/metrics/temp/thresholds",
                json={"warn_min": 80, "warn_max": 60})
    assert r.json()["ok"] is False
    assert "warn_min" in r.json()["error"]


def test_threshold_patch_rejects_overlapping_bands(tmp_path: Path) -> None:
    """A crit bound strictly inside the warn interior inverts the escalation
    order: samples trip critical while still inside the warn range. A nested
    layout (crit wider on BOTH sides, like the shipped rpm metrics) stays
    legal — the engine's independent low/high masks escalate it correctly."""
    c = _client(tmp_path)
    # warn band [60..68] merged with crit_max=65: 65 sits inside (60,68)
    r = c.patch("/api/assets/pump1/metrics/temp/thresholds",
                json={"warn_min": 60, "crit_min": 55, "crit_max": 65})
    assert r.json()["ok"] is False
    assert "warn" in r.json()["error"]
    # the nested shape (crit wider both sides) is NOT an overlap
    r2 = c.patch("/api/assets/pump1/metrics/temp/thresholds",
                 json={"warn_min": 60, "crit_min": 55, "crit_max": 70})
    assert r2.json()["ok"] is True


def test_threshold_patch_accepts_low_side_crit(tmp_path: Path) -> None:
    """A crit band entirely BELOW the warn band is a legitimate low-side trip
    (e.g. pressure collapse): crit [40..50] vs warn_min=60 — no overlap."""
    c = _client(tmp_path)
    r = c.patch("/api/assets/pump1/metrics/temp/thresholds",
                json={"warn_min": 60, "crit_min": 40, "crit_max": 50})
    assert r.json()["ok"] is True
    assert r.json()["data"]["changed"]["crit_max"] == [73, 50]


def test_band_check_unset_reference_claims_nothing() -> None:
    """Live-journey regression (press-line walkthrough): editing only warn_max
    on a metric whose warn_min was unset got rejected — the absent warn band
    was treated as a claim against the metric's own two-sided crit band. A
    band with BOTH bounds unset must be skipped entirely."""
    from oxpecker.server.band_check import validate_band_overlap
    # two-sided crit, warn fully unset → legal (high-side layout)
    assert validate_band_overlap({
        "norm_min": None, "norm_max": 3.5,
        "warn_min": None, "warn_max": 4.6,
        "crit_min": 4.5, "crit_max": 6.0,
    }) is None
    # warn high-side only: crit_min at/below warn_max is the escalation point
    assert validate_band_overlap({
        "norm_min": None, "norm_max": 3.5,
        "warn_min": None, "warn_max": 4.6,
        "crit_min": 4.0, "crit_max": 6.0,
    }) is None
    # a HIGH-SIDE-ONLY reference claims (-inf, warn_max]: crit_min anywhere
    # is legal — below the bound it is the escalation point, above it the
    # reference claims nothing (mirror of the upper-side escape)
    assert validate_band_overlap({
        "norm_min": None, "norm_max": 3.5,
        "warn_min": None, "warn_max": 5.5,
        "crit_min": 6.0, "crit_max": None,
    }) is None
    # a real inversion needs a BOUNDED reference: crit_min inside (warn_min,
    # warn_max) trips critical while samples are still inside the warn band
    err = validate_band_overlap({
        "norm_min": None, "norm_max": 3.5,
        "warn_min": 4.0, "warn_max": 5.5,
        "crit_min": 4.5, "crit_max": 6.0,
    })
    assert err is not None and "crit_min" in err
    # crit band entirely above warn_max is a plain high-side trip
    assert validate_band_overlap({
        "norm_min": None, "norm_max": 3.5,
        "warn_min": None, "warn_max": 4.6,
        "crit_min": 5.0, "crit_max": 6.0,
    }) is None
    # everything unset → nothing to invert
    assert validate_band_overlap({}) is None


def test_threshold_patch_unknown_metric(tmp_path: Path) -> None:
    c = _client(tmp_path)
    r = c.patch("/api/assets/pump1/metrics/nosuch/thresholds", json={"warn_max": 1})
    assert r.json()["ok"] is False


def test_threshold_patch_rejects_crit_inside_norm(tmp_path: Path) -> None:
    """The weld-line simulation bug (2026-12-19): crit_max pulled inside the
    norm range re-tags in-norm samples as critical. The merged band is
    checked against the read-only norm bounds, not just warn/crit."""
    c = _client(tmp_path)
    # temp: warn_max 68, crit_max 73; a crit_max=2.0 vs norm_max... use the
    # config's own bands: crit_max=50 sits between nothing and warn — but the
    # sim metric has no norm_max, so seed one via the config file instead.
    cfg = json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))
    cfg["assets"][0]["metrics"][0]["norm_max"] = 65
    (tmp_path / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
    from oxpecker.server.app import create_app
    c = TestClient(create_app(tmp_path / "config.json", gateway=_Stub2()))
    # crit_max=50 < norm_max=65 with no low-side escape → reject
    r = c.patch("/api/assets/pump1/metrics/temp/thresholds",
                json={"crit_max": 50})
    assert r.json()["ok"] is False
    # the merged band violates both warn and norm ordering; the message names
    # whichever band is checked first — assert the invariant, not the band
    assert "escalate" in r.json()["error"]
    # crit_max at the warn bound (68, at/above the norm bound 65) is fine —
    # equality with the milder bound is the intended escalation semantics
    r2 = c.patch("/api/assets/pump1/metrics/temp/thresholds",
                 json={"crit_max": 68})
    assert r2.json()["ok"] is True


def test_threshold_patch_accepts_low_side_crit_below_norm(tmp_path: Path) -> None:
    """A crit band entirely BELOW the norm band (low-side trip vs normal
    operating range) must stay legal."""
    c = _client(tmp_path)
    cfg = json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))
    m = cfg["assets"][0]["metrics"][0]
    m["norm_min"] = 40
    m["norm_max"] = 65
    (tmp_path / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
    from oxpecker.server.app import create_app
    c = TestClient(create_app(tmp_path / "config.json", gateway=_Stub2()))
    # crit band [10..30] entirely below norm_min=40
    r = c.patch("/api/assets/pump1/metrics/temp/thresholds",
                json={"crit_min": 10, "crit_max": 30})
    assert r.json()["ok"] is True
    assert r.json()["data"]["changed"]["crit_max"] == [73, 30]


# --------------------------------------------------------------------------- #
# F7: MockGateway deterministic failure injection
# --------------------------------------------------------------------------- #
def test_mock_gateway_failure_injection_deterministic() -> None:
    cfg = AdviserConfig(workspace=Path("."), demo=True)
    gw = MockGateway(cfg, failure_spec={
        "assets": ["pump1"], "modes": ["qa"], "every": 2,
        "error": "simulated outage"})
    asyncio.run(gw.astart())

    async def two_calls():
        r1 = await gw.run("q", role=ModelRole.ROUTINE, session_key="asset:pump1:qa")
        r2 = await gw.run("q", role=ModelRole.ROUTINE, session_key="asset:pump1:qa")
        return r1, r2

    r1, r2 = asyncio.run(two_calls())
    assert r1.error is None       # call 1: passes
    assert r2.error == "simulated outage"  # call 2: every=2 fires
    # a different mode is untouched
    async def learn_call():
        return await gw.run("q", role=ModelRole.ONLINE, session_key="asset:pump1:learn")
    assert asyncio.run(learn_call()).error is None


# --------------------------------------------------------------------------- #
#  0.5.2: background tasks — timeout + gate/provider error passthrough
# --------------------------------------------------------------------------- #
def test_report_gate_failure_carries_reason(tmp_path: Path) -> None:
    """A real report action must publish the gate refusal on its task stream."""
    c = _client(tmp_path)
    r = c.post("/api/assets/pump1/report")
    assert r.status_code == 200 and r.json()["ok"] is True
    token = r.json()["data"]["token"]
    payload = next(
        event["payload"] for event in c.app.state.edge.bus.snapshot_replay()
        if event["kind"] == "task" and event["asset_id"] == "pump1"
        and event["payload"].get("token") == token
    )
    assert payload["phase"] == "failed"
    assert payload["error"].startswith("no_fresh_snapshot")


def test_report_timeout_publishes_timeout_phase(tmp_path: Path, monkeypatch) -> None:
    """A wedged provider is cancelled and its real task stream reaches timeout."""
    from oxpecker.server import router_actions

    monkeypatch.setattr(router_actions, "TASK_TIMEOUT_S", 0.01)
    c = _client(tmp_path)
    edge = c.app.state.edge

    async def hung_report(asset):
        await asyncio.sleep(10)

    monkeypatch.setattr(edge.supervisor, "run_deep_report", hung_report)
    r = c.post("/api/assets/pump1/report")
    assert r.status_code == 200 and r.json()["ok"] is True
    token = r.json()["data"]["token"]
    payload = next(
        event["payload"] for event in edge.bus.snapshot_replay()
        if event["kind"] == "task" and event["asset_id"] == "pump1"
        and event["payload"].get("token") == token
    )
    assert payload["phase"] == "timeout"
    assert payload["code"] == "task_timeout"
    assert "timed out" in payload["error"]


# --------------------------------------------------------------------------- #
#  0.5.2: per-asset scheduler mutex — concurrent jobs serialize, don't interleave
# --------------------------------------------------------------------------- #
def test_per_asset_mutex_serializes_concurrent_runs(tmp_path: Path) -> None:
    """Two concurrent run_once calls on one asset must not overlap."""
    from oxpecker.core.asset_store import AssetStore
    from oxpecker.core.scheduler import Supervisor

    cfg, asset = _asset(tmp_path)
    store = AssetStore(tmp_path)
    from oxpecker.report.generator import ReportGenerator
    from oxpecker.learn.learner import Learner
    sup = Supervisor(config=cfg, store=store, gateway=_Stub(),
                     report_gen=ReportGenerator(cfg, store, _Stub()),
                     learner=Learner(cfg, store, _Stub()))
    # a source whose pull is slow enough to prove serialization
    class SlowSrc:
        active = 0
        peak = 0
        kind = "fake-slow"
        async def pull(self, start, end):
            SlowSrc.active += 1
            SlowSrc.peak = max(SlowSrc.peak, SlowSrc.active)
            await asyncio.sleep(0.05)
            SlowSrc.active -= 1
            return [{"ts": (end.strftime("%Y-%m-%dT%H:%M:%S")), "temp": 50.0}]
        async def aclose(self):
            pass
    sup._sources["pump1"] = SlowSrc()

    async def two_runs():
        return await asyncio.gather(
            sup.run_once(asset), sup.run_once(asset))
    r1, r2 = asyncio.run(two_runs())
    assert SlowSrc.peak == 1, f"pulls must not overlap (peak concurrency {SlowSrc.peak})"
    # both runs complete (second waits on the lock) and each archives a snapshot
    assert r1.get("asset_id") == "pump1" or r2.get("asset_id") == "pump1"
    snaps = store.list_snapshots("pump1", limit=10)
    assert len(snaps) >= 1

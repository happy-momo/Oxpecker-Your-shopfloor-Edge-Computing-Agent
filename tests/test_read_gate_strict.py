"""Strict read-gate tests for v0.8."""

from datetime import datetime, timezone
from pathlib import Path

from oxpecker.analytics.gates import gate_snapshot_for_read, has_real_alert
from oxpecker.config.model import AdviserConfig, AssetSpec
from oxpecker.core.asset_store import AssetStore


def make_asset() -> AssetSpec:
    return AssetSpec(asset_id="pump1", name="Pump")


def save_snapshot(tmp_path: Path, snapshot: dict) -> tuple[AssetStore, AdviserConfig]:
    store = AssetStore(tmp_path)
    store.ensure_asset(make_asset())
    store.save_snapshot("pump1", snapshot)
    return store, AdviserConfig(
        workspace=tmp_path,
        read_gate="strict",
        coverage_threshold=0.8,
        data_freshness_s=3600,
    )


def test_strict_gate_rejects_offline(tmp_path: Path) -> None:
    snap = {
        "window_end": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "status": "offline",
        "coverage": 0.0,
    }
    store, cfg = save_snapshot(tmp_path, snap)
    gate = gate_snapshot_for_read(store, make_asset(), cfg)
    assert not gate.ok
    assert gate.reason == "offline"


def test_strict_gate_rejects_low_coverage(tmp_path: Path) -> None:
    snap = {
        "window_end": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "status": "healthy",
        "coverage": 0.3,
    }
    store, cfg = save_snapshot(tmp_path, snap)
    gate = gate_snapshot_for_read(store, make_asset(), cfg)
    assert not gate.ok
    assert gate.reason == "low_coverage"


def test_read_gate_off_preserves_freshness_only(tmp_path: Path) -> None:
    snap = {
        "window_end": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "status": "offline",
        "coverage": 0.0,
    }
    store, cfg = save_snapshot(tmp_path, snap)
    cfg.read_gate = "off"
    gate = gate_snapshot_for_read(store, make_asset(), cfg)
    assert gate.ok


# --------------------------------------------------------------------------- #
# MED-6 (v0.8.7): a real alert computed by the deterministic layer must not be
# hidden behind a data-coverage verdict — degraded pass with annotation.
# --------------------------------------------------------------------------- #
def _now_snap(status: str, coverage: float,
              metrics: list[dict] | None = None) -> dict:
    return {
        "window_end": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "status": status,
        "trust": "low",
        "coverage": coverage,
        "metrics": metrics or [],
    }


def test_degraded_pass_insufficient_with_critical_metric(tmp_path: Path) -> None:
    """INSUFFICIENT (below min_samples) + a real critical metric → the gate
    PASSES with a degraded: reason so the alarm reaches the operator."""
    snap = _now_snap("insufficient", 0.2, [
        {"key": "temp", "level": "critical", "mean": 75.0,
         "over_crit_runs": 1, "n": 5},
    ])
    store, cfg = save_snapshot(tmp_path, snap)
    gate = gate_snapshot_for_read(store, make_asset(), cfg)
    assert gate.ok
    assert gate.reason == "degraded:insufficient_with_real_alert"
    # the snapshot's own honest verdicts stay untouched
    assert gate.snapshot["status"] == "insufficient"


def test_degraded_pass_low_coverage_with_warn_metric(tmp_path: Path) -> None:
    """healthy state but below coverage_threshold + a real warn → degraded pass."""
    snap = _now_snap("healthy", 0.3, [
        {"key": "temp", "level": "warning", "mean": 70.0, "over_warn_runs": 2},
    ])
    store, cfg = save_snapshot(tmp_path, snap)
    gate = gate_snapshot_for_read(store, make_asset(), cfg)
    assert gate.ok
    assert gate.reason == "degraded:low_coverage_with_real_alert"


def test_insufficient_without_real_alert_still_rejected(tmp_path: Path) -> None:
    """Thin window, nothing alarming: the strict gate keeps rejecting — the
    degraded pass only opens for genuine deterministic alarms."""
    snap = _now_snap("insufficient", 0.2, [
        {"key": "temp", "level": "info", "mean": 50.0},
    ])
    store, cfg = save_snapshot(tmp_path, snap)
    gate = gate_snapshot_for_read(store, make_asset(), cfg)
    assert not gate.ok
    assert gate.reason == "insufficient"


def test_offline_and_unknown_never_degrade(tmp_path: Path) -> None:
    """Hard states (no analyzable data) reject even with an alert-shaped row —
    an empty window cannot contain a real alarm, so any 'alert' there is junk."""
    for i, status in enumerate(("offline", "unknown")):
        snap = _now_snap(status, 0.0, [
            {"key": "temp", "level": "critical", "over_crit_runs": 1},
        ])
        store, cfg = save_snapshot(tmp_path / f"ws-{i}", snap)
        gate = gate_snapshot_for_read(store, make_asset(), cfg)
        assert not gate.ok, status
        assert gate.reason == status, status


def test_has_real_alert_detects_exceedance_runs_beyond_level() -> None:
    """A stored snapshot whose level field was re-tagged still degrades when
    the engine's exceedance runs are present (defensive dual signal)."""
    assert has_real_alert({"metrics": [{"level": "info",
                                        "under_crit_runs": 1}]})
    assert not has_real_alert({"metrics": [{"level": "info"}]})
    assert not has_real_alert({"metrics": []})

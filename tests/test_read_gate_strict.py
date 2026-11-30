"""Strict read-gate tests for v0.8."""

from datetime import datetime, timezone
from pathlib import Path

from oxpecker.analytics.gates import gate_snapshot_for_read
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

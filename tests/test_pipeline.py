"""End-to-end deterministic tests for the Oxpecker pipeline.

These run fully offline: they exercise the config loader, asset store, the
REAL press-line OPC UA source (session simulator), analytics engine, and
report archiver with a stub LLM gateway — no model API is called. The goal
is to prove the fact-extraction and archiving layers work before any
provider is configured.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

# ensure the inner package is importable regardless of CWD
_HERE = Path(__file__).resolve().parent.parent / "oxpecker"
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

from oxpecker.config.model import (  # noqa: E402
    AssetSpec,
    MetricSpec,
)
from oxpecker.core import AssetStore  # noqa: E402
from oxpecker.analytics import analyze  # noqa: E402
from oxpecker.ingest import create_source  # noqa: E402


def make_asset() -> AssetSpec:
    # legacy metric keys, real OP20 semantics: temp→OilTemp, vibration→
    # SlideVibration, rpm→MotorCurrent (amp band, NOT the old 1200–1600 rpm)
    return AssetSpec(
        asset_id="pump1",
        name="Test Pump",
        window_s=60,
        sample_freq_s=1.0,
        metrics=[
            MetricSpec(key="temp", unit="degC", warn_max=68, crit_max=73, persist=5),
            MetricSpec(key="vibration", unit="mm/s", warn_max=3.0, crit_max=4.5, persist=5),
            MetricSpec(key="rpm", unit="A", norm_min=60, norm_max=400),
        ],
    )


def test_analytics_over_real_opcua_window(opcua_source_spec) -> None:
    """A live window from the real simulator analyzes into a fact snapshot.

    The OP20 PLC re-stamps every 1 s, so hygiene dedups the 0.2 s polls down
    to the device's unique timestamps — n counts real device samples, not
    polls. A 6 s window covers a full stroke: the stamping peak may push
    vibration to warn for one sample, so only the slow oil_temp must be info
    (wear escalation is covered by the press-line model/server tests)."""
    from conftest import collect_window, device_node_map

    asset = make_asset()
    dev = device_node_map("press_op20")
    src = create_source(opcua_source_spec(
        "press_op20", asset_id="pump1",
        node_map={"temp": dev["oil_temp"], "vibration": dev["slide_vibration"],
                  "rpm": dev["motor_current_a"]}))

    async def run():
        try:
            return await collect_window(src, seconds=6.0)
        finally:
            await src.aclose()

    samples = asyncio.run(run())
    assert len(samples) >= 8  # raw polls: 6 s @ 0.2 s, device-clock straddle tolerant
    snap = analyze(asset, samples, source="opcua")
    # every metric must produce a fact snapshot over the same sanitized batch
    assert len(snap.metrics) == 3
    n0 = snap.metrics[0].n
    for m in snap.metrics:
        assert m.n == n0 and m.n >= 3
        assert m.mean is not None
    temp = next(m for m in snap.metrics if m.key == "temp")
    assert temp.level.value == "info"


def test_snapshot_json_roundtrip(opcua_source_spec) -> None:
    from conftest import collect_window, device_node_map

    asset = make_asset()
    dev = device_node_map("press_op20")
    src = create_source(opcua_source_spec(
        "press_op20", asset_id="pump1",
        node_map={"temp": dev["oil_temp"], "vibration": dev["slide_vibration"],
                  "rpm": dev["motor_current_a"]}))

    async def run():
        try:
            return await collect_window(src, seconds=3.0)
        finally:
            await src.aclose()

    samples = asyncio.run(run())
    snap = analyze(asset, samples, source="opcua")
    d = snap.to_dict()
    # JSON-serializable (no numpy types leaking)
    json.dumps(d)
    assert d["asset_id"] == "pump1"
    assert d["overall_level"] in ("info", "warn", "critical")


def test_asset_store_materializes_profile(tmp_path: Path) -> None:
    store = AssetStore(tmp_path)
    asset = make_asset()
    p = store.ensure_asset(asset)
    assert p.exists()
    md = p.read_text(encoding="utf-8")
    assert "Test Pump" in md
    assert "vibration" in md


def test_asset_profile_is_regenerated_with_backup_without_touching_memory(
        tmp_path: Path) -> None:
    from dataclasses import replace

    store = AssetStore(tmp_path)
    asset = make_asset()
    path = store.ensure_asset(asset)
    store.write_memory_md(asset.asset_id, "# Existing operator knowledge\n")
    path.write_text("# Manually edited legacy profile\n", encoding="utf-8")

    updated = replace(asset, description="Current configured description",
                      scenario_notes=["night shift"],
                      downtime_windows=[{"start": "2026-01-01T00:00:00Z",
                                         "end": "2026-01-01T01:00:00Z"}])
    store.ensure_asset(updated)

    profile = path.read_text(encoding="utf-8")
    assert "Current configured description" in profile
    assert "night shift" in profile and "Planned Downtime" in profile
    assert store.read_memory_md(asset.asset_id) == "# Existing operator knowledge\n"
    backups = list(path.parent.glob("ASSET.md.bak-*"))
    assert len(backups) == 1
    assert backups[0].read_text(encoding="utf-8") == "# Manually edited legacy profile\n"


def test_report_archive_without_llm(tmp_path: Path) -> None:
    """Archiving writes report.md + snapshot.json even with a stub gateway."""
    from oxpecker.report.generator import ReportGenerator
    from oxpecker.llm.gateway import LLMResult
    from oxpecker.config.model import AdviserConfig

    store = AssetStore(tmp_path)
    asset = make_asset()
    config = AdviserConfig(workspace=tmp_path, assets=[asset])

    class _Stub:
        async def run(self, *a, **k):  # pragma: no cover
            return LLMResult(content="# Test Pump — Operational Report\n\n## Executive Summary\nNominal.")

    gateway = _Stub()  # type: ignore
    gen = ReportGenerator(config, store, gateway)
    snap = {"asset_id": "pump1", "overall_level": "info", "headline": "ok"}
    out = gen.archive(asset, snap, "# Test Pump — Operational Report\n\n## Executive Summary\nNominal.")
    assert (out / "report.md").exists()
    assert (out / "snapshot.json").exists()
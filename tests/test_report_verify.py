"""Report number verification tests."""

from pathlib import Path

from oxpecker.config.model import AdviserConfig, AssetSpec
from oxpecker.core.asset_store import AssetStore
from oxpecker.report.verify import verify_report_numbers
from oxpecker.report.generator import ReportGenerator
from oxpecker.llm.gateway import LLMGateway


def snapshot() -> dict:
    return {
        "asset_id": "pump1",
        "window_start": "2026-11-30T02:00:00+00:00",
        "window_end": "2026-11-30T02:01:00+00:00",
        "status": "healthy",
        "coverage": 1.0,
        "sample_count": 60,
        "metrics": [
            {"key": "temp", "n": 60, "mean": 62.1, "min": 59.9,
             "max": 64.0, "p95": 63.5, "slope": 1.5}
        ],
    }


def test_verify_report_accepts_snapshot_numbers() -> None:
    result = verify_report_numbers(
        "温度均值 62.1 度，峰值 64.0 度。",
        snapshot(),
    )
    assert result.ok


def test_verify_report_rejects_fabricated_number() -> None:
    result = verify_report_numbers(
        "温度均值 62.1 度，峰值 123.4 度。",
        snapshot(),
    )
    assert not result.ok
    assert 123.4 in result.untraceable_numbers


def _asset_with_bands() -> AssetSpec:
    from oxpecker.config.model import MetricSpec
    return AssetSpec(
        asset_id="pump1",
        name="Pump",
        metrics=[
            MetricSpec(key="temp", unit="degC",
                       norm_min=60.0, norm_max=68.0,
                       warn_min=60.0, warn_max=68.0,
                       crit_min=66.0, crit_max=73.0),
        ],
    )


def test_verify_report_allows_asset_thresholds_when_passed() -> None:
    """A model citing ASSET.md thresholds is quoting prompt material → allowed."""
    result = verify_report_numbers(
        "温度均值 62.1 度，峰值 64.0 度。临界阈值 73 度。",
        snapshot(),
        asset=_asset_with_bands(),
    )
    assert result.ok, f"untraceable: {result.untraceable_numbers}"


def test_verify_report_flags_threshold_when_no_asset_passed() -> None:
    """Backward-compat: without asset, threshold values stay untraceable."""
    result = verify_report_numbers(
        "临界阈值 73 度。",
        snapshot(),
    )
    assert not result.ok
    assert 73.0 in result.untraceable_numbers


def test_stamp_archives_with_numbers_verified_false(tmp_path: Path) -> None:
    asset = AssetSpec(asset_id="pump1", name="Pump")
    store = AssetStore(tmp_path)
    cfg = AdviserConfig(
        workspace=tmp_path,
        report_number_check="stamp",
    )
    gen = ReportGenerator(cfg, store, LLMGateway(cfg, None))
    out = gen.archive(
        asset,
        snapshot(),
        "## Executive Summary\n\n峰值 123.4 库。",
    )
    assert out is not None
    doc = store.read_report("pump1", out.name)
    assert doc is not None
    assert doc["numbers_verified"] is False
    assert doc["conclusion"] == ""


def test_strict_refuses_unverified_archive(tmp_path: Path) -> None:
    asset = AssetSpec(asset_id="pump1", name="Pump")
    store = AssetStore(tmp_path)
    cfg = AdviserConfig(
        workspace=tmp_path,
        report_number_check="strict",
    )
    gen = ReportGenerator(cfg, store, LLMGateway(cfg, None))
    out = gen.archive(
        asset,
        snapshot(),
        "## Executive Summary\n\n峰值 123.4 库。",
    )
    assert out is None

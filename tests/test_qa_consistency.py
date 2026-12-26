"""QA numeric-relation validation: reject contradictions, not model prose."""

from __future__ import annotations

import asyncio
from datetime import datetime, UTC
from pathlib import Path
from types import SimpleNamespace

from oxpecker.config.model import AssetSpec, MetricSpec, AdviserConfig
from oxpecker.core.asset_store import AssetStore
from oxpecker.core.runlog import read_runlog
from oxpecker.llm.gateway import LLMResult
from oxpecker.qa.consistency import deterministic_fallback, has_numeric_contradiction
from oxpecker.qa.engine import QAEngine


def _asset(two_metrics: bool = False) -> AssetSpec:
    metrics = [MetricSpec(key="temp", unit="degC", norm_max=900,
                          warn_max=1001.0, crit_max=1200)]
    if two_metrics:
        metrics.append(MetricSpec(key="vibration", unit="mm/s", warn_max=1001.0))
    return AssetSpec(asset_id="pump1", name="Pump 1", metrics=metrics)


def _snapshot(two_metrics: bool = False) -> dict:
    metrics = [{"key": "temp", "unit": "degC", "mean": 2.1, "max": 2.546,
                "min": 1.9, "p95": 2.5, "level": "info"}]
    if two_metrics:
        metrics.append({"key": "vibration", "unit": "mm/s", "mean": 2.546,
                        "max": 4.0, "min": 1.0, "level": "info"})
    return {"window_start": "2026-12-19T02:00:00+00:00",
            "window_end": "2026-12-19T02:01:00+00:00",
            "status": "healthy", "overall_level": "info", "trust": "full",
            "metrics": metrics}


def test_rejects_original_numeric_contradiction_verbatim() -> None:
    assert has_numeric_contradiction(
        "当前温度最大值 2.546 已超出 1001.0 的告警阈值。",
        _asset(), _snapshot())


def test_rejects_original_prose_with_threshold_qualifier_verbatim() -> None:
    for answer in (
        "当前温度最大值 2.546（超出 normal 上限 1001.0）。",
        "当前窗口 slide_vibration 最大 2.546 超出正常上限 1001.0。",
        "temp 2.546 虽高于 1001.0。",
    ):
        asset = AssetSpec(asset_id="pump1", name="Pump 1", metrics=[
            MetricSpec(key="slide_vibration" if "slide_vibration" in answer else "temp",
                       norm_max=1001.0)])
        snapshot = _snapshot()
        snapshot["metrics"][0]["key"] = asset.metrics[0].key
        assert has_numeric_contradiction(answer, asset, snapshot), answer


def test_accepts_correct_relations_and_negations() -> None:
    for answer in (
        "temp max 2.546 低于 1001.0，未超过告警阈值。",
        "temp max 2.546 未超出 1001.0。",
        "temp max 2.546 未超出正常上限 1001.0。",
        "temp max 2.546 does not exceed 1001.0.",
        "The temp maximum is 2.546, below the 1001.0 warning threshold.",
        "1001.0 > 2.546 (temp warning threshold and maximum).",
    ):
        assert not has_numeric_contradiction(answer, _asset(), _snapshot()), answer


def test_rejects_english_and_reversed_false_comparisons() -> None:
    for answer in (
        "temp max 2.546 exceeds 1001.0.",
        "1001.0 < 2.546 for temp.",
        "temp max 2.546 未低于 1001.0。",
    ):
        assert has_numeric_contradiction(answer, _asset(), _snapshot()), answer


def test_equal_numbers_on_another_metric_do_not_create_a_relation() -> None:
    assert not has_numeric_contradiction(
        "2.546 超出 1001.0。", _asset(two_metrics=True), _snapshot(two_metrics=True))
    assert has_numeric_contradiction(
        "temp max 2.546 超出 1001.0。",
        _asset(two_metrics=True), _snapshot(two_metrics=True))


def test_dates_counts_and_unrelated_sentences_are_not_comparisons() -> None:
    assert not has_numeric_contradiction(
        "2026-12-19T02:01:00 的窗口有 60 个样本，状态正常。",
        _asset(), _snapshot())
    assert not has_numeric_contradiction("2.546 与 1001.0 都是配置提供的数值。",
                                        _asset(), _snapshot())
    assert not has_numeric_contradiction("2.546 > 1001.0", _asset(), None)


def test_fallback_contains_facts_not_model_prose() -> None:
    text = deterministic_fallback(_asset(), _snapshot())
    assert "已撤回模型原文" in text
    assert "2026-12-19T02:01:00+00:00" in text
    assert "max=2.546" in text and "warn_max=1001.0" in text


def test_engine_withdraws_contradiction_and_audits_stable_code(tmp_path: Path) -> None:
    asset = _asset()
    store = AssetStore(tmp_path)

    class _Gateway:
        async def run(self, *args, **kwargs) -> LLMResult:
            return LLMResult(content="2.546 超出 1001.0。",
                             used_provider="injected", usage={"input_tokens": 3})

    engine = QAEngine(AdviserConfig(workspace=tmp_path, assets=[asset]), store,
                      _Gateway())  # type: ignore[arg-type]
    result = asyncio.run(engine.ask_with_snapshot(asset, "状态如何？", _snapshot()))
    assert result.degraded is True
    assert result.error == "degraded_read:numeric_contradiction"
    assert "已撤回模型原文" in result.content
    assert not result.content.startswith("2.546 超出")
    assert result.snapshot_meta["window_end"] == _snapshot()["window_end"]
    rows = read_runlog(store, asset.asset_id)
    assert rows[-1]["outcome"] == "degraded"
    assert rows[-1]["reason"] == "degraded_read:numeric_contradiction"
    assert "2.546 超出" not in rows[-1]["detail"]


def test_engine_preserves_normal_answer_and_provider_failure(tmp_path: Path) -> None:
    asset = _asset()
    store = AssetStore(tmp_path)

    class _Gateway:
        content = "temp max 2.546 低于 1001.0，设备状态 healthy。"
        error: str | None = None

        async def run(self, *args, **kwargs) -> LLMResult:
            return LLMResult(content=self.content, error=self.error)

    gateway = _Gateway()
    engine = QAEngine(AdviserConfig(workspace=tmp_path, assets=[asset]), store,
                      gateway)  # type: ignore[arg-type]
    result = asyncio.run(engine.ask_with_snapshot(asset, "状态如何？", _snapshot()))
    assert result.content == gateway.content and not result.degraded
    gateway.error = "provider offline"
    failed = asyncio.run(engine.ask_with_snapshot(asset, "状态如何？", _snapshot()))
    assert failed.error == "provider offline" and not failed.degraded


def test_numeric_contradiction_is_a_successful_degraded_api_answer(tmp_path: Path) -> None:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from oxpecker.server.router_actions import router

    asset = _asset()
    config = AdviserConfig(workspace=tmp_path, assets=[asset], data_freshness_s=300)
    store = AssetStore(tmp_path)
    snapshot = {**_snapshot(), "window_end": datetime.now(UTC).isoformat(),
                "sample_count": 30, "coverage": 1.0}
    store.save_snapshot(asset.asset_id, snapshot)

    class _Gateway:
        async def run(self, *args, **kwargs) -> LLMResult:
            return LLMResult(content="temp max 2.546 超出 1001.0。",
                             used_provider="injected", used_role=None)

    app = FastAPI()
    app.include_router(router)
    app.state.edge = SimpleNamespace(
        config=config, store=store,
        qa=QAEngine(config, store, _Gateway()),  # type: ignore[arg-type]
    )
    response = TestClient(app).post(
        "/api/assets/pump1/ask", json={"question": "状态如何？"})
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert body["error"] is None
    assert body["data"]["degraded"] is True
    assert body["data"]["degraded_reason"] == "numeric_contradiction"
    assert "已撤回模型原文" in body["data"]["content"]
    assert not body["data"]["content"].startswith("temp max 2.546 超出")
    assert body["data"]["snapshot"]["window_end"] == snapshot["window_end"]
    rows = read_runlog(store, asset.asset_id)
    assert any(row["kind"] == "qa" and row["outcome"] == "degraded"
               and row["reason"] == "degraded_read:numeric_contradiction"
               for row in rows)
    assert any(row["kind"] == "qa" and row["outcome"] == "ok" for row in rows)

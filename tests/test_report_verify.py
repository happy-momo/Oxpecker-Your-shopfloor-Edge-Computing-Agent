"""Report number verification tests."""

import asyncio
from pathlib import Path

from oxpecker.config.model import AdviserConfig, AssetSpec
from oxpecker.core.asset_store import AssetStore
from oxpecker.report.verify import verify_report_numbers
from oxpecker.report.generator import ReportGenerator, _REPORT_PROMPT, _estimate_tokens
from oxpecker.llm.gateway import LLMGateway, LLMResult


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


def _real_report(body: str) -> str:
    """Wrap prose in the mandated section skeleton so the structure gate
    passes and each test isolates the NUMBER verification behavior."""
    filler = "采集窗口完整，数据链路正常，建议按既定周期继续监控。" * 6
    return ("# Pump1 — Operational Report\n\n## Executive Summary\n\n"
            + body + "\n\n## Assessment\n\n" + filler + "\n")


def test_verify_report_accepts_snapshot_numbers() -> None:
    result = verify_report_numbers(
        _real_report("温度均值 62.1 度，峰值 64.0 度。"),
        snapshot(),
    )
    assert result.ok, result.issues


def test_verify_report_rejects_fabricated_number() -> None:
    result = verify_report_numbers(
        _real_report("温度均值 62.1 度，峰值 123.4 度。"),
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
        _real_report("温度均值 62.1 度，峰值 64.0 度。临界阈值 73 度。"),
        snapshot(),
        asset=_asset_with_bands(),
    )
    assert result.ok, f"untraceable: {result.untraceable_numbers}"


def test_verify_report_flags_threshold_when_no_asset_passed() -> None:
    """Backward-compat: without asset, threshold values stay untraceable."""
    result = verify_report_numbers(
        _real_report("临界阈值 73 度。"),
        snapshot(),
    )
    assert not result.ok
    assert 73.0 in result.untraceable_numbers


def test_degenerate_chat_reply_is_not_verified() -> None:
    """Observed live failure: the model answered '报告已生成并发送。' — zero
    numbers made it pass vacuously, get archived as verified, and its chat
    line fed the learn loop. Structure gate must reject it."""
    result = verify_report_numbers("报告已生成并发送。", snapshot())
    assert not result.ok
    assert any(i.startswith("degenerate_report") for i in result.issues)


def test_degenerate_report_conclusion_withheld_from_learning(tmp_path: Path) -> None:
    asset = AssetSpec(asset_id="pump1", name="Pump")
    store = AssetStore(tmp_path)
    cfg = AdviserConfig(workspace=tmp_path, report_number_check="stamp")
    gen = ReportGenerator(cfg, store, LLMGateway(cfg, None))
    out = gen.archive(asset, snapshot(), "报告已生成并发送。")
    assert out is not None                       # stamp mode still archives
    doc = store.read_report("pump1", out.name)
    assert doc["numbers_verified"] is False      # …but honestly unverified
    assert doc["conclusion"] == ""               # learn loop sees nothing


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


# --------------------------------------------------------------------------- #
# B8: the report prompt must respect the provider's context window — soak
# observed 3/7 deep reports fail on "request exceeds the available context
# size" because only the learn path had a budget (P2), not the report path.
# --------------------------------------------------------------------------- #
class _CaptureGw:
    """Records prompt + blocks; never touches a provider."""

    def __init__(self):
        self.calls = 0
        self.blocks: list = []
        self.prompt = ""

    async def astart(self):
        pass

    async def run(self, prompt, *, blocks=None, **kw):
        self.calls += 1
        self.prompt = prompt
        self.blocks = list(blocks or [])
        return LLMResult(content="## Executive Summary\n\n正常。")


def _b8_setup(tmp_path: Path, context_tokens: int, *, knowledge_chars: int = 0):
    from oxpecker.config.model import ModelRole, ProviderSpec
    asset = AssetSpec(asset_id="pump1", name="Pump")
    store = AssetStore(tmp_path)
    store.ensure_asset(asset)
    if knowledge_chars:
        store.write_memory_md("pump1", "# 泵1 运行记忆\n\n## 运行洞察\n\n"
                              + "- 轴承温度均值 62.1 度，处于正常区间。\n"
                              + "- 历史观察记录，供趋势参考。" * (knowledge_chars // 16))
    cfg = AdviserConfig(workspace=tmp_path, assets=[asset], providers={
        "online": ProviderSpec(role=ModelRole.ONLINE, max_tokens=1024,
                               context_tokens=context_tokens),
    })
    gw = _CaptureGw()
    gen = ReportGenerator(cfg, store, gw)  # type: ignore[arg-type]
    return asset, store, gw, gen


def test_report_prompt_fits_context_budget_by_trimming_knowledge(tmp_path: Path) -> None:
    """Over-budget auxiliary knowledge is trimmed, facts stay intact, and the
    provider IS called (a fittable prompt must not be refused)."""
    # budget covers prompt + facts with ~1200 tokens of headroom for knowledge;
    # the generator reserves min(max_tokens, 2048) for the report body
    facts = snapshot()
    budget = (_estimate_tokens(_REPORT_PROMPT) + 500
              + _estimate_tokens(str(facts)) + 1200)
    asset, store, gw, gen = _b8_setup(tmp_path, budget + 2048, knowledge_chars=6000)
    res = asyncio.run(gen.generate(asset, facts))
    assert not res.error
    assert gw.calls == 1
    total = _estimate_tokens(gw.prompt) + sum(
        _estimate_tokens(b.content) for b in gw.blocks)
    assert total <= budget
    sources = [b.source for b in gw.blocks]
    assert "analytics-snapshot" in sources          # facts never dropped
    snap_block = next(b for b in gw.blocks if b.source == "analytics-snapshot")
    assert "62.1" in snap_block.content             # …nor truncated
    assert len(gw.blocks) < 4 or any(               # knowledge WAS trimmed
        b.source.startswith("knowledge:") and len(b.content) < 5000
        for b in gw.blocks)


def test_report_preflight_prompt_too_large_never_calls_provider(tmp_path: Path) -> None:
    """When even the irreducible facts cannot fit, fail honestly BEFORE the
    call and audit prompt_too_large — no provider round-trip, no breaker."""
    asset, store, gw, gen = _b8_setup(tmp_path, 2048)   # absurdly small window
    res = asyncio.run(gen.generate(asset, snapshot()))
    assert res.error and res.error.startswith("prompt_too_large")
    assert gw.calls == 0
    rows = store.read_runlog("pump1")
    assert any(r.get("kind") == "deep_report"
               and r.get("outcome") == "prompt_too_large" for r in rows)


def test_report_preflight_inactive_without_context_config(tmp_path: Path) -> None:
    """context_tokens=0 (unknown window) keeps the legacy behavior."""
    from oxpecker.config.model import ModelRole, ProviderSpec
    asset = AssetSpec(asset_id="pump1", name="Pump")
    store = AssetStore(tmp_path)
    store.ensure_asset(asset)
    cfg = AdviserConfig(workspace=tmp_path, assets=[asset], providers={
        "online": ProviderSpec(role=ModelRole.ONLINE),   # context_tokens=0
    })
    gw = _CaptureGw()
    gen = ReportGenerator(cfg, store, gw)  # type: ignore[arg-type]
    res = asyncio.run(gen.generate(asset, snapshot()))
    assert not res.error
    assert gw.calls == 1


def test_snapshot_block_is_compact_json(tmp_path: Path) -> None:
    """The full asdict() dump (null/zero placeholders + pretty whitespace)
    pushed a 30-metric report prompt over the context window; the block must
    be compact while keeping every meaningful fact."""
    import json
    from oxpecker.llm.context import ContextBuilder
    cfg = AdviserConfig(workspace=tmp_path)
    builder = ContextBuilder(cfg, AssetStore(tmp_path))
    # a realistic wide snapshot: 30 metrics with the engine's full field set
    base = dict(snapshot()["metrics"][0],
                std=1.2, p50=62.0, over_warn_runs=0, under_warn_runs=0,
                over_crit_runs=0, under_crit_runs=0, over_warn_samples=0,
                over_crit_samples=0, slope_r2=0.04, change_point=None,
                moving_mean_std=None, state_reason="")
    snap = snapshot()
    snap["metrics"] = [dict(base, key=f"m{i}") for i in range(30)]
    pretty = json.dumps(snap, ensure_ascii=False, indent=1)
    block = builder.build_snapshot_block(snap)
    assert "62.1" in block.content
    assert len(block.content) < len(pretty) * 0.6   # projection + compact seps
    assert '\\"asset_id\\":\\"pump1\\"' in block.content  # compact separators
    assert "change_point" not in block.content      # null placeholders dropped
    assert "over_warn_runs" not in block.content    # zero counters dropped
    assert "slope_r2" in block.content              # non-zero facts survive


def test_compact_snapshot_keeps_genuine_zero_stats() -> None:
    """A real 0.0 mean/min is data, not a placeholder — it must survive the
    projection; only null/zero EVENT counters and empty strings drop."""
    from oxpecker.llm.context import _compact_snapshot
    snap = {"metrics": [{"key": "flow", "unit": "L/min", "n": 60,
                         "mean": 0.0, "min": 0.0, "max": 0.0, "std": 0.0,
                         "level": "info", "over_crit_runs": 0,
                         "slope": None, "state_reason": ""}]}
    m = _compact_snapshot(snap)["metrics"][0]
    assert m["mean"] == 0.0 and m["min"] == 0.0 and m["std"] == 0.0
    assert "over_crit_runs" not in m and "slope" not in m
    assert "state_reason" not in m


def test_trend_block_is_oldest_to_newest(tmp_path: Path) -> None:
    from oxpecker.llm.context import ContextBuilder

    store = AssetStore(tmp_path)
    first = snapshot()
    first["window_end"] = "2026-11-30T02:01:00+00:00"
    first["metrics"][0]["mean"] = 62.1
    second = dict(first)
    second["window_end"] = "2026-11-30T02:02:00+00:00"
    second["metrics"] = [dict(first["metrics"][0], mean=63.4)]
    store.save_snapshot("pump1", first)
    store.save_snapshot("pump1", second)

    block = ContextBuilder(AdviserConfig(workspace=tmp_path), store).build_trend_block("pump1")
    assert block is not None
    assert block.content.index("02:01:00") < block.content.index("02:02:00")
    assert "62.1" in block.content
    assert "63.4" in block.content


# --------------------------------------------------------------------------- #
# B4: the snapshot projection carries the machine-decided direction word
# --------------------------------------------------------------------------- #
def test_compact_snapshot_injects_trend_word(tmp_path: Path) -> None:
    from oxpecker.llm.context import _compact_snapshot
    snap = snapshot()
    snap["metrics"][0]["slope_r2"] = 0.142   # weak fit: live review residue
    snap["metrics"][0]["std"] = 1.2
    m = _compact_snapshot(snap)["metrics"][0]
    assert m["trend_word"] == "波动（拟合弱）"
    snap["metrics"][0]["slope_r2"] = 0.9
    snap["metrics"][0]["slope"] = 120.0      # material over the 1-minute window
    m = _compact_snapshot(snap)["metrics"][0]
    assert m["trend_word"] == "上升"


# --------------------------------------------------------------------------- #
# B5: structural drift (renamed sections / English body) must be observable
# as warnings — never blocking stamp mode, never mixed into numbers_verified.
# --------------------------------------------------------------------------- #
def _full_skeleton_report() -> str:
    body = "运行正常，各项指标处于正常区间，建议按既定周期继续监控。" * 4
    return (
        "# Pump1 — Operational Report\n\n"
        "## Executive Summary\n\n" + body + "\n\n"
        "## Key Metrics\n\n| metric | mean |\n|---|---|\n| temp | 62.1 |\n\n"
        "## Anomalies & Detections\n\n无。\n\n"
        "## Assessment\n\n" + body + "\n\n"
        "## Recommendations\n\n1. 继续监控。\n\n"
        "## Confidence & Data Scope\n\n覆盖率 1.0，样本数 60。\n"
    )


def test_structure_warnings_empty_for_mandated_skeleton() -> None:
    result = verify_report_numbers(_full_skeleton_report(), snapshot())
    assert result.ok, result.issues
    assert result.warnings == ()


def test_structure_warnings_flag_renamed_sections_without_blocking() -> None:
    """Live drift: 'Anomalies and Observations'/'Conclusion' replaced mandated
    headers — the old gate only checked 'has any heading' and passed it."""
    md = _full_skeleton_report().replace(
        "## Anomalies & Detections", "## Anomalies and Observations").replace(
        "## Assessment", "## Conclusion")
    result = verify_report_numbers(md, snapshot())
    assert result.ok                              # numbers still verified
    assert "missing_section:Anomalies & Detections" in result.warnings
    assert "missing_section:Assessment" in result.warnings


def test_structure_warnings_flag_english_body() -> None:
    md = _full_skeleton_report().replace(
        "运行正常，各项指标处于正常区间，建议按既定周期继续监控。",
        "All metrics are within the normal band; continue routine monitoring. ")
    result = verify_report_numbers(md, snapshot())
    assert result.ok
    assert any(w.startswith("low_cjk_ratio:") for w in result.warnings)


def test_archive_stamps_structure_warnings_in_stamp_mode(tmp_path: Path) -> None:
    asset = AssetSpec(asset_id="pump1", name="Pump")
    store = AssetStore(tmp_path)
    cfg = AdviserConfig(workspace=tmp_path, report_number_check="stamp")
    gen = ReportGenerator(cfg, store, LLMGateway(cfg, None))
    md = _full_skeleton_report().replace("## Assessment", "## Conclusion")
    out = gen.archive(asset, snapshot(), md)
    assert out is not None                        # stamp mode never blocks
    doc = store.read_report("pump1", out.name)
    assert doc["numbers_verified"] is True        # numeric truth untouched
    assert "missing_section:Assessment" in doc["structure_warnings"]
    text = (out / "report.md").read_text(encoding="utf-8")
    assert "structure_warnings:" in text          # observable in the archive


# --------------------------------------------------------------------------- #
# A1: the report generator delegates to the SHARED pre-flight (llm.context) —
# the same estimator/fitter QA and learn now use.
# --------------------------------------------------------------------------- #
def test_preflight_prompt_shared_layer() -> None:
    from types import SimpleNamespace
    from oxpecker.llm.context import preflight_prompt
    spec = SimpleNamespace(context_tokens=0, max_tokens=4096)
    blocks, reason = preflight_prompt(spec, "x" * 100_000)
    assert reason == ""                           # unknown window: legacy path
    spec = SimpleNamespace(context_tokens=16384, max_tokens=4096)
    blocks, reason = preflight_prompt(spec, "泵运行正常。" * 100)
    assert reason == ""                           # small prompt fits
    blocks, reason = preflight_prompt(spec, "泵" * 20_000)
    assert "prompt ~" in reason and "context 16384" in reason
    # output reserve is capped at 2048, not the full max_tokens
    assert "+ 2048 output" in reason


def test_report_and_qa_share_the_same_estimator() -> None:
    from oxpecker.llm import context
    from oxpecker.report import generator
    assert generator._estimate_tokens is context.estimate_tokens
    assert generator._fit_blocks is context.fit_blocks

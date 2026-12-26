"""Learner v0.8 wiring: chronological snapshots, evidence injection, output
validation gate, deterministic confidence stamp, feedback consumption cursor."""

from __future__ import annotations

import asyncio
from pathlib import Path

from oxpecker.config.model import AdviserConfig, AssetSpec, ModelRole
from oxpecker.core.asset_store import AssetStore
from oxpecker.learn.learner import Learner
from oxpecker.llm.gateway import LLMResult


def make_asset() -> AssetSpec:
    return AssetSpec(asset_id="pump1", name="P", kind="pump",
                     metrics=[], sample_freq_s=1.0, window_s=60)


def make_config(tmp_path: Path, **kw) -> AdviserConfig:
    return AdviserConfig(workspace=tmp_path, learn_gate=kw.pop("learn_gate", "soft"),
                         data_freshness_s=kw.pop("data_freshness_s", 7776000),
                         **kw)


class CaptureGateway:
    """Captures prompts; returns a scripted memory body."""

    def __init__(self, content: str = "", error: str = ""):
        self.prompts: list[str] = []
        self.content = content
        self.error = error
        self.calls = 0

    async def run(self, prompt, *, role=ModelRole.ONLINE, session_key="",
                  blocks=None, parse_json=False, model_preset=None,
                  attributes=None, ephemeral=False):
        self.calls += 1
        self.prompts.append(prompt)
        return LLMResult(content=self.content, error=self.error,
                         used_provider="stub", used_role=role, degraded=False)


def _seed_snapshots(store: AssetStore, n: int = 12, newest_status: str = "healthy") -> None:
    """Seed n chronologically distinct snapshots (window_end day = index)."""
    for i in range(n):
        snap = {
            "window_start": f"2026-11-{10 + i:02d}T01:00:00+00:00",
            "window_end": f"2026-11-{10 + i:02d}T02:00:00+00:00",
            "status": newest_status if i == n - 1 else "healthy",
            "overall_level": "info",
            "coverage": 0.97, "sample_count": 58, "expected_samples": 60,
            "metrics": [{"key": "temp", "unit": "degC", "n": 58, "mean": 62.1,
                         "std": 1.2, "min": 59.9, "max": 64.0, "p50": 62.0,
                         "p95": 63.5, "slope": 1.5, "level": "info"}],
        }
        store.save_snapshot("pump1", snap)


_GOOD_MEMORY = ("# 泵1 运行记忆\n\n## 运行洞察\n\n"
                "- 轴承温度均值 62.1 度，最大 64.0 度。\n\n"
                "## 阈值校准\n\n- 当前报警阈值基本匹配实际波动。\n")


def _learn(learner: Learner, asset: AssetSpec):
    return asyncio.run(learner.learn_asset(asset, role=ModelRole.ONLINE))


# --------------------------------------------------------------------------- #
# cold-start ordering: the disk fallback must gate on the NEWEST snapshot
# --------------------------------------------------------------------------- #
def test_disk_snapshots_are_chronological_newest_gates(tmp_path: Path) -> None:
    store = AssetStore(tmp_path)
    store.ensure_asset(make_asset())
    _seed_snapshots(store, n=12, newest_status="offline")
    cfg = make_config(tmp_path, learn_gate="strict")
    gw = CaptureGateway(content=_GOOD_MEMORY)
    learner = Learner(cfg, store, gw)
    res = _learn(learner, make_asset())
    # strict gate must see the offline NEWEST snapshot → skip; before the
    # ordering fix it saw the oldest healthy one and called the model
    assert res.error and res.error.startswith("insufficient_data")
    assert gw.calls == 0


def test_disk_fallback_prompt_shows_newest_window_first(tmp_path: Path) -> None:
    store = AssetStore(tmp_path)
    store.ensure_asset(make_asset())
    _seed_snapshots(store, n=6)
    cfg = make_config(tmp_path, learn_gate="strict")
    gw = CaptureGateway(content=_GOOD_MEMORY)
    learner = Learner(cfg, store, gw)
    _learn(learner, make_asset())
    prompt = gw.prompts[0]
    # evidence block is newest-first: Nov 15 (i=5) before Nov 10 (i=0)
    assert prompt.index("2026-11-15") < prompt.index("2026-11-10")


# --------------------------------------------------------------------------- #
# evidence injection: metric values, not just headlines
# --------------------------------------------------------------------------- #
def test_prompt_contains_evidence_not_just_headlines(tmp_path: Path) -> None:
    store = AssetStore(tmp_path)
    store.ensure_asset(make_asset())
    _seed_snapshots(store, n=3)
    cfg = make_config(tmp_path)
    gw = CaptureGateway(content=_GOOD_MEMORY)
    learner = Learner(cfg, store, gw)
    _learn(learner, make_asset())
    prompt = gw.prompts[0]
    assert "## Evidence (machine generated)" in prompt
    assert "mean=62.1" in prompt          # actual metric values present
    assert "span" in prompt               # derived comparison material


# --------------------------------------------------------------------------- #
# output validation gate
# --------------------------------------------------------------------------- #
def test_fabricated_number_rejected_memory_kept_and_audited(tmp_path: Path) -> None:
    store = AssetStore(tmp_path)
    store.ensure_asset(make_asset())
    _seed_snapshots(store, n=3)
    bad = ("# 泵1 运行记忆\n\n## 运行洞察\n\n- 轴承温度均值 62.1 度。\n\n"
           "## 维护记录\n\n- 振动峰值 123.4 mm/s 需要关注。\n\n"
           "## 阈值校准\n\n- 当前报警阈值基本匹配实际波动。\n")
    cfg = make_config(tmp_path)
    gw = CaptureGateway(content=bad)
    learner = Learner(cfg, store, gw)
    res = _learn(learner, make_asset())
    assert res.error and res.error.startswith("learn_validation_failed")
    assert gw.calls == 1                  # model was called, output just rejected
    assert not store.read_memory_md("pump1").strip()   # nothing persisted
    rows = store.read_runlog("pump1")
    assert any(r["kind"] == "learn" and r["outcome"] == "validation_failed"
               for r in rows)


def test_valid_memory_persisted_and_runlog_ok(tmp_path: Path) -> None:
    store = AssetStore(tmp_path)
    store.ensure_asset(make_asset())
    _seed_snapshots(store, n=3)
    cfg = make_config(tmp_path)
    gw = CaptureGateway(content=_GOOD_MEMORY)
    learner = Learner(cfg, store, gw)
    res = _learn(learner, make_asset())
    assert not res.error
    assert "62.1" in store.read_memory_md("pump1")
    assert res.result == {
        "model_knowledge_written": True,
        "feedback_added": 0,
        "validation_codes": [],
        "outcome": "succeeded",
    }
    rows = store.read_runlog("pump1")
    assert any(r["kind"] == "learn" and r["outcome"] == "ok" for r in rows)


_BAD_MEMORY = ("# 泵1 运行记忆\n\n## 运行洞察\n\n- 温度 62.1 度。\n\n"
               "## 维护记录\n\n- 峰值 555.5 异常。\n\n## 阈值校准\n\n- 匹配。\n")
_TS = "2026-11-21T10:00:00+00:00"


def test_validation_rejection_reports_actual_feedback_count(tmp_path: Path) -> None:
    store = AssetStore(tmp_path)
    store.ensure_asset(make_asset())
    store.write_memory_md("pump1", _GOOD_MEMORY)
    _seed_snapshots(store, n=3)
    _add_feedback(store, "维修后温度降到 55 度", "2026-11-21T10:00:00+00:00")
    cfg = make_config(tmp_path)
    res = _learn(Learner(cfg, store, CaptureGateway(_BAD_MEMORY)), make_asset())
    assert res.result == {
        "model_knowledge_written": False,
        "feedback_added": 1,
        "validation_codes": ["untraceable_number", "no_evidence_numbers"],
        "outcome": "validation_rejected",
    }
    assert "555.5" not in store.read_memory_md("pump1")
    assert "55 度" in store.read_memory_md("pump1")


def test_validation_rejection_reports_zero_for_duplicate_feedback(tmp_path: Path) -> None:
    store = AssetStore(tmp_path)
    store.ensure_asset(make_asset())
    store.write_memory_md("pump1", _GOOD_MEMORY)
    _seed_snapshots(store, n=3)
    _add_feedback(store, "维修后温度降到 55 度", "2026-11-21T10:00:00+00:00")
    cfg = make_config(tmp_path, memory_conflict_policy="off")
    learner = Learner(cfg, store, CaptureGateway(_BAD_MEMORY))
    learner._persist_ledger_only(make_asset(), None,
                                 store.read_feedback("pump1"))
    second = _learn(learner, make_asset())
    assert second.result == {
        "model_knowledge_written": False,
        "feedback_added": 0,
        "validation_codes": ["untraceable_number"],
        "outcome": "validation_rejected",
    }


def test_provider_failure_reports_no_knowledge_write_and_real_feedback_count(
        tmp_path: Path) -> None:
    store = AssetStore(tmp_path)
    store.ensure_asset(make_asset())
    store.write_memory_md("pump1", _GOOD_MEMORY)
    _seed_snapshots(store, n=3)
    _add_feedback(store, "维修后温度降到 55 度", "2026-11-21T10:00:00+00:00")
    gw = CaptureGateway()
    gw.error = "provider unavailable"
    cfg = make_config(tmp_path)
    res = _learn(Learner(cfg, store, gw), make_asset())
    assert res.result == {
        "model_knowledge_written": False,
        "feedback_added": 1,
        "validation_codes": [],
        "outcome": "failed",
    }
    assert store.read_memory_md("pump1").startswith(_GOOD_MEMORY)


def test_failed_memory_persistence_does_not_claim_success(tmp_path: Path) -> None:
    store = AssetStore(tmp_path)
    store.ensure_asset(make_asset())
    _seed_snapshots(store, n=3)
    cfg = make_config(tmp_path, memory_conflict_policy="off")
    learner = Learner(cfg, store, CaptureGateway(_GOOD_MEMORY))

    def fail_write(asset_id: str, content: str):
        raise OSError("disk full")

    store.write_memory_md = fail_write  # type: ignore[method-assign]
    try:
        _learn(learner, make_asset())
        raise AssertionError("a failed durable write must not be reported as success")
    except OSError as exc:
        assert "disk full" in str(exc)


async def _learn_two_assets(cfg, first: AssetSpec, second: AssetSpec,
                            learner: Learner) -> None:
    results = await asyncio.gather(learner.learn_asset(first), learner.learn_asset(second))
    assert results[0].result == {
        "model_knowledge_written": True,
        "feedback_added": 0,
        "validation_codes": [],
        "outcome": "succeeded",
    }
    assert results[1].result == {
        "model_knowledge_written": False,
        "feedback_added": 1,
        "validation_codes": ["untraceable_number", "no_evidence_numbers"],
        "outcome": "validation_rejected",
    }


def test_result_metadata_is_isolated_between_concurrent_assets(tmp_path: Path) -> None:
    store = AssetStore(tmp_path)
    first = make_asset()
    from dataclasses import replace
    second = replace(first, asset_id="pump2")
    store.ensure_asset(first)
    store.ensure_asset(second)
    for asset_id in ("pump1", "pump2"):
        store.write_memory_md(asset_id, _GOOD_MEMORY)
    _seed_snapshots(store, n=3)
    for source in store.list_snapshots("pump1"):
        store.snapshots_dir("pump2").mkdir(parents=True, exist_ok=True)
        (store.snapshots_dir("pump2") / source.name).write_bytes(source.read_bytes())
    store.append_feedback("pump2", "维修后温度降到 55 度", timestamp=_TS)
    cfg = make_config(tmp_path)

    class ConcurrentGateway(CaptureGateway):
        async def run(self, prompt, **kw):
            await asyncio.sleep(0)
            content = _BAD_MEMORY if "维修后温度" in prompt else _GOOD_MEMORY
            return LLMResult(content=content, used_provider="stub")

    asyncio.run(_learn_two_assets(cfg, first, second,
                                  Learner(cfg, store, ConcurrentGateway())))


def test_validation_off_restores_legacy_write(tmp_path: Path) -> None:
    store = AssetStore(tmp_path)
    store.ensure_asset(make_asset())
    _seed_snapshots(store, n=3)
    cfg = make_config(tmp_path, learn_validation="off")
    # >40 chars: R1's minimum is a structural floor, not the validation gate
    gw = CaptureGateway(content="# M\n\n## X\n\n- fabricated 999.9 value here, long enough to pass the length floor.\n")
    learner = Learner(cfg, store, gw)
    res = _learn(learner, make_asset())
    assert not res.error                  # legacy: written unvalidated
    assert "999.9" in store.read_memory_md("pump1")


# --------------------------------------------------------------------------- #
# deterministic confidence stamp
# --------------------------------------------------------------------------- #
def test_soft_gate_stamps_confidence_prefix(tmp_path: Path) -> None:
    store = AssetStore(tmp_path)
    store.ensure_asset(make_asset())
    snap = {
        "window_start": "2026-11-20T01:00:00+00:00",
        "window_end": "2026-11-20T02:00:00+00:00",
        "status": "healthy", "overall_level": "info",
        "coverage": 0.3, "sample_count": 18, "expected_samples": 60,
        "metrics": [{"key": "temp", "unit": "degC", "n": 18, "mean": 62.1,
                     "std": 1.2, "min": 59.9, "max": 64.0, "p50": 62.0,
                     "p95": 63.5, "slope": 1.5, "level": "info"}],
    }
    store.save_snapshot("pump1", snap)
    cfg = make_config(tmp_path, learn_gate="soft")
    gw = CaptureGateway(content=_GOOD_MEMORY)   # model does NOT stamp
    learner = Learner(cfg, store, gw)
    _learn(learner, make_asset())
    assert store.read_memory_md("pump1").startswith("[confidence: low]")


def test_strict_gate_stamps_nothing(tmp_path: Path) -> None:
    store = AssetStore(tmp_path)
    store.ensure_asset(make_asset())
    _seed_snapshots(store, n=3)           # healthy, full coverage
    cfg = make_config(tmp_path, learn_gate="soft")
    gw = CaptureGateway(content=_GOOD_MEMORY)
    learner = Learner(cfg, store, gw)
    _learn(learner, make_asset())
    assert not store.read_memory_md("pump1").startswith("[confidence: low]")


# --------------------------------------------------------------------------- #
# feedback consumption cursor
# --------------------------------------------------------------------------- #
def _add_feedback(store: AssetStore, note: str, ts: str) -> None:
    store.append_feedback("pump1", note, timestamp=ts)


def test_feedback_cursor_advances_only_on_success(tmp_path: Path) -> None:
    store = AssetStore(tmp_path)
    store.ensure_asset(make_asset())
    _seed_snapshots(store, n=3)
    _add_feedback(store, "维修后温度降到 55 度", "2026-11-21T10:00:00+00:00")
    cfg = make_config(tmp_path)
    # pass 1: validation fails → the model rewrite is rejected, but the
    # operator record itself lands deterministically in the feedback ledger
    bad = ("# 泵1 运行记忆\n\n## 运行洞察\n\n- 温度 62.1 度。\n\n"
           "## 维护记录\n\n- 峰值 555.5 异常。\n\n## 阈值校准\n\n- 匹配。\n")
    gw = CaptureGateway(content=bad)
    learner = Learner(cfg, store, gw)
    res = _learn(learner, make_asset())
    assert res.error and res.error.startswith("learn_validation_failed")
    mem = store.read_memory_md("pump1")
    assert "## 运维反馈记录" in mem and "55 度" in mem   # record landed
    assert "555.5" not in mem                            # fabrication kept out
    assert "## 运行洞察" not in mem                       # rewrite NOT persisted
    # pass 2: record already landed → evidence cursor advances on success
    gw2 = CaptureGateway(content=_GOOD_MEMORY)
    learner2 = Learner(cfg, store, gw2)
    _learn(learner2, make_asset())
    assert "55 度" in gw2.prompts[0]
    assert store.read_learn_state("pump1").get("last_feedback_ts") == \
        "2026-11-21T10:00:00+00:00"
    # pass 3: cursor advanced → feedback no longer injected
    gw3 = CaptureGateway(content=_GOOD_MEMORY)
    learner3 = Learner(cfg, store, gw3)
    _learn(learner3, make_asset())
    assert "55 度" not in gw3.prompts[0]


def test_corrupt_learn_state_treated_as_epoch(tmp_path: Path) -> None:
    store = AssetStore(tmp_path)
    store.ensure_asset(make_asset())
    _seed_snapshots(store, n=3)
    _add_feedback(store, "降到 55 度", "2026-11-21T10:00:00+00:00")
    p = store.learn_state_path("pump1")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("{corrupt json!!!", encoding="utf-8")
    cfg = make_config(tmp_path)
    gw = CaptureGateway(content=_GOOD_MEMORY)
    learner = Learner(cfg, store, gw)
    _learn(learner, make_asset())
    assert "55 度" in gw.prompts[0]       # re-included, no crash


def test_feedback_rows_without_timestamp_always_included(tmp_path: Path) -> None:
    store = AssetStore(tmp_path)
    store.ensure_asset(make_asset())
    _seed_snapshots(store, n=3)
    store.append_feedback("pump1", "夜间异响，请关注",
                          timestamp=None)   # legacy: no parseable timestamp
    # advance the cursor past everything
    store.write_learn_state("pump1", {"last_feedback_ts": "2027-01-01T00:00:00"})
    cfg = make_config(tmp_path)
    gw = CaptureGateway(content=_GOOD_MEMORY)
    learner = Learner(cfg, store, gw)
    _learn(learner, make_asset())
    assert "夜间异响" in gw.prompts[0]


# --------------------------------------------------------------------------- #
# v0.8.7: feedback is evidence-block material, not a top-level prompt slot
# --------------------------------------------------------------------------- #
def test_feedback_not_a_standalone_prompt_section(tmp_path: Path) -> None:
    """Operator feedback enters the prompt ONLY via the evidence block (where
    its numbers are in the validator's allowed set). A top-level "Recent
    operator feedback" section was a separate injection point that made the
    feedback text look like system instructions — an injection surface the
    evidence pack already covers."""
    store = AssetStore(tmp_path)
    store.ensure_asset(make_asset())
    _seed_snapshots(store, n=3)
    _add_feedback(store, "维修后温度降到 55 度", "2026-11-21T10:00:00+00:00")
    cfg = make_config(tmp_path)
    gw = CaptureGateway(content=_GOOD_MEMORY)
    learner = Learner(cfg, store, gw)
    _learn(learner, make_asset())
    prompt = gw.prompts[0]
    assert "## Recent operator feedback" not in prompt   # no standalone slot
    assert "操作员记录" in prompt                        # via evidence block
    assert "55 度" in prompt                             # content still there


# --------------------------------------------------------------------------- #
# context budget: evidence pack trimmed to config; oversized prompt fails
# honestly BEFORE the provider call (no circuit-breaker collateral)
# --------------------------------------------------------------------------- #
def test_learn_prompt_respects_evidence_char_budget(tmp_path: Path) -> None:
    store = AssetStore(tmp_path)
    store.ensure_asset(make_asset())
    _seed_snapshots(store, n=12)
    cfg = make_config(tmp_path, learn_evidence_max_chars=1200)
    gw = CaptureGateway(content=_GOOD_MEMORY)
    learner = Learner(cfg, store, gw)
    res = _learn(learner, make_asset())
    assert not res.error
    prompt = gw.prompts[0]
    # newest window kept, budget note present, prompt bounded near the budget
    assert "预算裁剪" in prompt
    assert "2026-11-21" in prompt          # newest of the 12 seeded windows
    assert len(prompt) < 1200 + 3000       # budget + fixed template/memory
    # (B4 added ~200 chars of direction-word discipline to the template;
    #  0.9.2 added ~330 chars of feedback-ledger discipline)


def test_learn_preflight_skips_provider_when_prompt_exceeds_context(tmp_path: Path) -> None:
    from oxpecker.config.model import ProviderSpec
    store = AssetStore(tmp_path)
    store.ensure_asset(make_asset())
    _seed_snapshots(store, n=3)
    cfg = make_config(tmp_path, providers={
        "online": ProviderSpec(role=ModelRole.ONLINE, max_tokens=4096,
                               context_tokens=100),   # absurdly small window
    })
    gw = CaptureGateway(content=_GOOD_MEMORY)
    learner = Learner(cfg, store, gw)
    res = _learn(learner, make_asset())
    assert res.error and res.error.startswith("prompt_too_large")
    assert gw.calls == 0                   # provider never called
    assert not store.read_memory_md("pump1").strip()
    rows = store.read_runlog("pump1")
    assert any(r.get("kind") == "learn" and r.get("outcome") == "prompt_too_large"
               for r in rows)


def test_learn_preflight_inactive_without_context_config(tmp_path: Path) -> None:
    from oxpecker.config.model import ProviderSpec
    store = AssetStore(tmp_path)
    store.ensure_asset(make_asset())
    _seed_snapshots(store, n=3)
    cfg = make_config(tmp_path, providers={
        "online": ProviderSpec(role=ModelRole.ONLINE, max_tokens=4096),
    })
    gw = CaptureGateway(content=_GOOD_MEMORY)
    learner = Learner(cfg, store, gw)
    res = _learn(learner, make_asset())
    assert not res.error                   # context_tokens=0 → legacy behavior
    assert gw.calls == 1


def test_learn_preflight_no_longer_overrefuses_ascii_prompts(tmp_path: Path) -> None:
    """A1: the old 1 tok/char estimate + full max_tokens reserve refused
    prompts the provider accepts. With the shared script-aware estimate and
    the capped output reserve, the same prompt must go through."""
    from oxpecker.config.model import ProviderSpec
    from oxpecker.llm.context import estimate_tokens
    store = AssetStore(tmp_path)
    store.ensure_asset(make_asset())
    _seed_snapshots(store, n=3)
    ctx = 5000
    cfg = make_config(tmp_path, providers={
        "online": ProviderSpec(role=ModelRole.ONLINE, max_tokens=4096,
                               context_tokens=ctx),
    })
    gw = CaptureGateway(content=_GOOD_MEMORY)
    learner = Learner(cfg, store, gw)
    res = _learn(learner, make_asset())
    assert gw.calls == 1                           # admitted, provider called
    assert not (res.error or "").startswith("prompt_too_large")
    prompt = gw.prompts[0]
    # the sizing is honest: the OLD check would have refused this very prompt
    assert len(prompt) + 4096 > ctx
    # …while the NEW estimate + capped reserve fits
    assert estimate_tokens(prompt) + 2048 <= ctx


# --------------------------------------------------------------------------- #
# P9 follow-up: confidence stamps are system bookkeeping, never model-facing
# knowledge — observed live, the model preserved a stale stamped claim forever
# --------------------------------------------------------------------------- #
def test_learn_prompt_strips_confidence_stamps_from_existing_memory(tmp_path: Path) -> None:
    store = AssetStore(tmp_path)
    store.ensure_asset(make_asset())
    _seed_snapshots(store, n=3)
    polluted = ("[confidence: low]\n# 泵1 运行记忆\n\n## 运行洞察\n\n"
                "- 轴承温度均值 62.1 度。\n"
                "[confidence: low] 焊缝持续时间出现明显下降趋势。\n")
    store.write_memory_md("pump1", polluted)
    cfg = make_config(tmp_path)
    gw = CaptureGateway(content=_GOOD_MEMORY)
    learner = Learner(cfg, store, gw)
    _learn(learner, make_asset())
    prompt = gw.prompts[0]
    assert "[confidence: low]" not in prompt.split("## Existing MEMORY.md")[1] \
        .split("## Evidence")[0]           # model never sees the stamps
    assert "轴承温度均值 62.1" in prompt    # knowledge itself survives


def test_learn_strips_model_imitated_stamp_and_restamps_once(tmp_path: Path) -> None:
    store = AssetStore(tmp_path)
    store.ensure_asset(make_asset())
    # thin window → soft gate stamps (full-coverage windows never stamp)
    snap = {
        "window_start": "2026-11-20T01:00:00+00:00",
        "window_end": "2026-11-20T02:00:00+00:00",
        "status": "healthy", "overall_level": "info",
        "coverage": 0.3, "sample_count": 18, "expected_samples": 60,
        "metrics": [{"key": "temp", "unit": "degC", "n": 18, "mean": 62.1,
                     "std": 1.2, "min": 59.9, "max": 64.0, "p50": 62.0,
                     "p95": 63.5, "slope": 1.5, "level": "info"}],
    }
    store.save_snapshot("pump1", snap)
    imitated = ("[confidence: low]\n" + _GOOD_MEMORY
                + "[confidence: low] 额外低置信度备注。\n"
                + "- 行内模仿盖章的条目。[confidence: low]\n")
    cfg = make_config(tmp_path, learn_gate="soft")
    gw = CaptureGateway(content=imitated)
    learner = Learner(cfg, store, gw)
    res = _learn(learner, make_asset())
    assert not res.error
    mem = store.read_memory_md("pump1")
    # exactly ONE stamp: the deterministic header — model copies removed
    assert mem.count("[confidence: low]") == 1
    assert mem.startswith("[confidence: low]\n")
    assert "额外低置信度备注" in mem        # the prose itself is kept
    assert "行内模仿盖章的条目" in mem      # inline stamp stripped, entry kept

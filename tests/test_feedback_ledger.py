"""0.9.2 deterministic operator-feedback ledger: qualitative feedback must
land in MEMORY.md even when the model's rewrite is rejected by R7, without
weakening the number-free-fabrication guard (ui_stress_v1 gap)."""

from __future__ import annotations

import asyncio
import re
from pathlib import Path

from oxpecker.config.model import AdviserConfig, AssetSpec, ModelRole
from oxpecker.core.asset_store import AssetStore
from oxpecker.learn.learner import Learner
from oxpecker.learn.validator import (
    FEEDBACK_HEADING,
    build_evidence_pack,
    merge_feedback_ledger,
    strip_feedback_section,
    validate_memory,
)
from oxpecker.llm.gateway import LLMResult


def make_asset() -> AssetSpec:
    return AssetSpec(asset_id="pump1", name="P", kind="pump",
                     metrics=[], sample_freq_s=1.0, window_s=60)


def make_config(tmp_path: Path, **kw) -> AdviserConfig:
    return AdviserConfig(workspace=tmp_path, learn_gate=kw.pop("learn_gate", "soft"),
                         data_freshness_s=kw.pop("data_freshness_s", 7776000),
                         **kw)


class CaptureGateway:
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


def _seed_snapshots(store: AssetStore, n: int = 3, newest_status: str = "healthy") -> None:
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

_MAINT_NOTE = "现场巡检记录：本单元刚完成保养，电极帽已更换为新帽，冷却系统已清洗。"
_TS = "2026-11-21T10:00:00+00:00"


def _learn(learner: Learner, asset: AssetSpec):
    return asyncio.run(learner.learn_asset(asset, role=ModelRole.ONLINE))


def _rows(note: str = _MAINT_NOTE, ts: str = _TS) -> list[dict]:
    return [{"timestamp": ts, "note": note}]


# --------------------------------------------------------------------------- #
# merge / strip helpers
# --------------------------------------------------------------------------- #
def test_merge_into_empty_memory_builds_section() -> None:
    out, added = merge_feedback_ledger("", _rows())
    assert added == 1
    assert f"## {FEEDBACK_HEADING}" in out
    assert _MAINT_NOTE in out


def test_merge_is_idempotent_and_preserves_existing_entries() -> None:
    first, added = merge_feedback_ledger(_GOOD_MEMORY, _rows())
    assert added == 1
    again, added2 = merge_feedback_ledger(first, _rows())
    assert added2 == 0
    assert again == first
    # a second note appends without touching the first
    third, added3 = merge_feedback_ledger(
        again, _rows("生产节拍正常，本班次没有停机。", "2026-11-21T12:00:00+00:00"))
    assert added3 == 1
    assert _MAINT_NOTE in third and "生产节拍正常" in third
    assert "## 运行洞察" in third            # knowledge untouched


def test_merge_caps_entries_and_normalizes_notes() -> None:
    rows = [{"timestamp": f"2026-11-21T10:{i:02d}:00+00:00", "note": f"记录{i}"}
            for i in range(30)]
    out, added = merge_feedback_ledger("", rows)
    assert added == 30
    assert out.count("\n- [") == 20          # _LEDGER_CAP
    assert "记录29" in out and "] 记录0\n" not in out
    # multi-line note collapses to one bullet — no forged headings
    evil = [{"timestamp": _TS, "note": "第一行\n## 伪造章节\n第二行"}]
    out2, _ = merge_feedback_ledger("", evil)
    assert len(re.findall(r"(?m)^## ", out2)) == 1
    assert "第一行 ## 伪造章节 第二行" in out2


def test_strip_removes_ledger_only() -> None:
    merged, _ = merge_feedback_ledger(_GOOD_MEMORY, _rows())
    stripped = strip_feedback_section(merged)
    assert FEEDBACK_HEADING not in stripped
    assert "## 运行洞察" in stripped and "62.1" in stripped
    assert strip_feedback_section(_GOOD_MEMORY) == _GOOD_MEMORY.strip()


def test_keep_md_preserves_landed_entries_across_rewrite() -> None:
    # model reply has NO ledger section; the authoritative memory does —
    # a successful rewrite must not silently drop landed operator records
    landed, _ = merge_feedback_ledger(_GOOD_MEMORY, _rows())
    out, added = merge_feedback_ledger(_GOOD_MEMORY, [], keep_md=landed)
    assert added == 0
    assert _MAINT_NOTE in out and f"## {FEEDBACK_HEADING}" in out


# --------------------------------------------------------------------------- #
# R7 exemption boundary
# --------------------------------------------------------------------------- #
def _validate(new: str, old: str, pack, **kw):
    return validate_memory(new, old_md=old, pack=pack,
                           tol_abs=0.5, tol_rel=0.05,
                           max_untraceable=3, max_untraceable_ratio=0.15,
                           max_section_deletion=0.34, max_growth=3.0, **kw)


def test_r7_exempt_for_merged_ledger_section() -> None:
    pack = build_evidence_pack([{"metrics": []}], _GOOD_MEMORY, _rows(), "")
    candidate, added = merge_feedback_ledger(_GOOD_MEMORY, _rows())
    assert added == 1
    r = _validate(candidate, _GOOD_MEMORY, pack, feedback_ledger=True)
    assert r.ok, r.issues


def test_r7_still_rejects_fabrication_without_ledger_flag() -> None:
    # same candidate, no pending ledger merge → the new section is fabrication
    pack = build_evidence_pack([{"metrics": []}], _GOOD_MEMORY, _rows(), "")
    candidate, _ = merge_feedback_ledger(_GOOD_MEMORY, _rows())
    r = _validate(candidate, _GOOD_MEMORY, pack)
    assert r.ok is False
    assert any(i.code == "no_evidence_numbers" for i in r.issues)


def test_r7_rejects_forged_ledger_plus_number_free_section() -> None:
    pack = build_evidence_pack([{"metrics": []}], _GOOD_MEMORY, _rows(), "")
    forged = (_GOOD_MEMORY
              + f"\n## {FEEDBACK_HEADING}\n- [{_TS}] 伪造的记录\n"
              + "\n## 运行展望\n- 设备运行稳定，预计下月可能出现故障。\n")
    r = _validate(forged, _GOOD_MEMORY, pack, feedback_ledger=True)
    assert r.ok is False                    # the OTHER new section still trips R7
    assert any(i.code == "no_evidence_numbers" for i in r.issues)


# --------------------------------------------------------------------------- #
# learner integration: every failure path still lands the operator record
# --------------------------------------------------------------------------- #
def _setup(tmp_path: Path, *, snapshots: int = 3, status: str = "healthy",
           note: str = _MAINT_NOTE) -> tuple[AssetStore, AdviserConfig]:
    store = AssetStore(tmp_path)
    store.ensure_asset(make_asset())
    if snapshots:
        _seed_snapshots(store, n=snapshots, newest_status=status)
    store.append_feedback("pump1", note, timestamp=_TS)
    return store, make_config(tmp_path)


def test_rejected_rewrite_still_lands_feedback(tmp_path: Path) -> None:
    store, cfg = _setup(tmp_path)
    store.write_memory_md("pump1", _GOOD_MEMORY)
    bad = _GOOD_MEMORY + "\n## 维护与运行关联分析\n\n- 保养后设备状态良好，需持续观察温升。\n"
    gw = CaptureGateway(content=bad)
    res = _learn(Learner(cfg, store, gw), make_asset())
    assert res.error and res.error.startswith("learn_validation_failed")
    mem = store.read_memory_md("pump1")
    assert _MAINT_NOTE in mem and f"## {FEEDBACK_HEADING}" in mem
    assert "维护与运行关联分析" not in mem    # model fabrication kept out
    assert "62.1" in mem                     # prior knowledge untouched
    rows = store.read_runlog("pump1")
    assert any(r["kind"] == "learn" and r["outcome"] == "feedback_ledger"
               for r in rows)
    # next pass: record already landed → no duplicate, cursor may advance
    gw2 = CaptureGateway(content=_GOOD_MEMORY)
    res2 = _learn(Learner(cfg, store, gw2), make_asset())
    assert not res2.error
    mem2 = store.read_memory_md("pump1")
    assert mem2.count(_MAINT_NOTE) == 1
    assert store.read_learn_state("pump1").get("last_feedback_ts") == _TS


def test_valid_rewrite_carries_ledger_and_hides_it_from_model(tmp_path: Path) -> None:
    store, cfg = _setup(tmp_path)
    gw = CaptureGateway(content=_GOOD_MEMORY)
    res = _learn(Learner(cfg, store, gw), make_asset())
    assert not res.error
    mem = store.read_memory_md("pump1")
    assert _MAINT_NOTE in mem and "62.1" in mem
    prompt = gw.prompts[0]
    assert _MAINT_NOTE in prompt             # feedback still evidence material
    assert "FEEDBACK INSIGHTS" in prompt     # anchoring discipline present
    # second pass: the ledger section never re-enters the model's view
    gw2 = CaptureGateway(content=_GOOD_MEMORY)
    _learn(Learner(cfg, store, gw2), make_asset())
    existing = gw2.prompts[0].split("## Existing MEMORY.md")[1].split("## Evidence")[0]
    assert FEEDBACK_HEADING not in existing


def test_model_forged_ledger_is_replaced_by_system_rows(tmp_path: Path) -> None:
    store, cfg = _setup(tmp_path)
    forged = (_GOOD_MEMORY
              + f"\n## {FEEDBACK_HEADING}\n- [{_TS}] 模型编造的保养记录，温度降到 12 度。\n")
    gw = CaptureGateway(content=forged)
    res = _learn(Learner(cfg, store, gw), make_asset())
    assert not res.error
    mem = store.read_memory_md("pump1")
    assert "模型编造的保养记录" not in mem    # forged copy stripped
    assert mem.count(f"## {FEEDBACK_HEADING}") == 1
    assert _MAINT_NOTE in mem                # real record re-injected


def test_no_snapshots_still_lands_feedback(tmp_path: Path) -> None:
    store, cfg = _setup(tmp_path, snapshots=0)
    gw = CaptureGateway(content=_GOOD_MEMORY)
    res = _learn(Learner(cfg, store, gw), make_asset())
    assert res.error                         # honest no-data result kept
    assert gw.calls == 0
    assert _MAINT_NOTE in store.read_memory_md("pump1")


def test_gated_input_still_lands_feedback(tmp_path: Path) -> None:
    store, cfg = _setup(tmp_path, status="offline")
    gw = CaptureGateway(content=_GOOD_MEMORY)
    res = _learn(Learner(cfg, store, gw), make_asset())
    assert res.error and res.error.startswith("insufficient_data")
    assert gw.calls == 0
    assert _MAINT_NOTE in store.read_memory_md("pump1")


def test_provider_failure_still_lands_feedback(tmp_path: Path) -> None:
    store, cfg = _setup(tmp_path)
    gw = CaptureGateway(content="", error="connection refused")
    res = _learn(Learner(cfg, store, gw), make_asset())
    assert res.error
    assert _MAINT_NOTE in store.read_memory_md("pump1")


def test_repeated_note_different_timestamp_lands_once(tmp_path: Path) -> None:
    """Live finding (feedback_ledger_v1): an operator re-submitting the SAME
    note gets a fresh server timestamp — the ledger must dedup by note text
    (the most recent record wins), not mirror every jsonl row."""
    store = AssetStore(tmp_path)
    store.ensure_asset(make_asset())
    _seed_snapshots(store, n=3)
    store.append_feedback("pump1", _MAINT_NOTE, timestamp="2026-11-21T10:00:00+00:00")
    store.append_feedback("pump1", _MAINT_NOTE, timestamp="2026-11-21T12:00:00+00:00")
    cfg = make_config(tmp_path)
    gw = CaptureGateway(content=_GOOD_MEMORY)
    _learn(Learner(cfg, store, gw), make_asset())
    mem = store.read_memory_md("pump1")
    assert mem.count(_MAINT_NOTE) == 1
    assert "2026-11-21T12:00:00" in mem      # latest submission wins
    assert "2026-11-21T10:00:00" not in mem
    # a further pass must not resurrect the older duplicate
    gw2 = CaptureGateway(content=_GOOD_MEMORY)
    _learn(Learner(cfg, store, gw2), make_asset())
    assert store.read_memory_md("pump1").count(_MAINT_NOTE) == 1


def test_legacy_note_without_timestamp_lands_once(tmp_path: Path) -> None:
    store = AssetStore(tmp_path)
    store.ensure_asset(make_asset())
    _seed_snapshots(store, n=3)
    store.append_feedback("pump1", "夜间异响，请关注", timestamp=None)
    cfg = make_config(tmp_path)
    gw = CaptureGateway(content=_GOOD_MEMORY)
    _learn(Learner(cfg, store, gw), make_asset())
    mem = store.read_memory_md("pump1")
    assert "夜间异响" in mem and "- [?]" in mem
    gw2 = CaptureGateway(content=_GOOD_MEMORY)
    _learn(Learner(cfg, store, gw2), make_asset())
    assert store.read_memory_md("pump1").count("夜间异响") == 1


def test_soft_stamp_preserved_on_ledger_only_write(tmp_path: Path) -> None:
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
    store.append_feedback("pump1", _MAINT_NOTE, timestamp=_TS)
    store.write_memory_md("pump1", "[confidence: low]\n" + _GOOD_MEMORY)
    cfg = make_config(tmp_path, learn_gate="soft")
    gw = CaptureGateway(content="", error="provider down")
    _learn(Learner(cfg, store, gw), make_asset())
    mem = store.read_memory_md("pump1")
    assert mem.startswith("[confidence: low]")   # caveat carried through
    assert _MAINT_NOTE in mem
"""Learn output validation gate: deterministic checks before MEMORY.md lands."""

from __future__ import annotations

from oxpecker.core.numeric_evidence import evidence_values_from_snapshot
from oxpecker.learn.validator import build_evidence_pack, validate_memory


def _snapshot(mean: float = 62.1, cov: float = 0.97) -> dict:
    return {
        "window_start": "2026-11-30T02:00:00+00:00",
        "window_end": "2026-11-30T02:01:00+00:00",
        "status": "healthy", "overall_level": "info",
        "coverage": cov, "sample_count": 58, "expected_samples": 60,
        "metrics": [{"key": "temp", "unit": "degC", "n": 58, "mean": mean,
                     "std": 1.2, "min": 59.9, "max": 64.0, "p50": 62.0,
                     "p95": 63.5, "slope": 1.5, "level": "info"}],
    }


OLD_MEMORY = "# 泵1 运行记忆\n\n## 运行洞察\n\n- 轴承温度长期在 62.0 到 64.0 度之间。\n\n## 阈值校准\n\n- 当前报警阈值基本匹配实际波动。\n"


def _md(*sections: tuple[str, str]) -> str:
    parts = ["# 设备记忆"]
    for title, body in sections:
        parts.append(f"\n## {title}\n\n{body}")
    return "\n".join(parts) + "\n"


def _pack(**kw) -> object:
    snaps = kw.pop("snapshots", [_snapshot()])
    return build_evidence_pack(
        snapshots=snaps,
        old_memory=kw.pop("old_memory", OLD_MEMORY),
        feedback=kw.pop("feedback", []),
        prev_conclusion=kw.pop("prev_conclusion", ""),
    )


_GOOD_SECTIONS = [
    ("运行洞察", "- 轴承温度均值 62.1 度，最大 64.0 度，波动 span 4.1。"),
    ("阈值校准", "- 当前报警阈值基本匹配实际波动。"),
]


def test_valid_memory_passes() -> None:
    new = _md(*_GOOD_SECTIONS)
    r = validate_memory(new, old_md=OLD_MEMORY, pack=_pack(),
                        tol_abs=0.5, tol_rel=0.05,
                        max_untraceable=3, max_untraceable_ratio=0.15,
                        max_section_deletion=0.34, max_growth=3.0)
    assert r.ok, r.issues
    assert r.issues == []


def test_untraceable_number_rejected() -> None:
    new = _md(*_GOOD_SECTIONS, ("维护记录", "- 振动峰值 123.4 mm/s 需要关注。"))
    r = validate_memory(new, old_md=OLD_MEMORY, pack=_pack(),
                        tol_abs=0.5, tol_rel=0.05,
                        max_untraceable=3, max_untraceable_ratio=0.15,
                        max_section_deletion=0.34, max_growth=3.0)
    assert r.ok is False
    codes = [i.code for i in r.issues]
    assert "untraceable_number" in codes
    issue = next(i for i in r.issues if i.code == "untraceable_number")
    assert "123.4" in issue.detail


def test_carryover_numbers_allowed() -> None:
    # numbers that only exist in OLD memory are continuity, not hallucination
    new = _md(("运行洞察", "- 轴承温度长期在 62.0 到 64.0 度之间。"),
              ("阈值校准", "- 温度上限 64 度维持不变。"))
    r = validate_memory(new, old_md=OLD_MEMORY, pack=_pack(),
                        tol_abs=0.5, tol_rel=0.05,
                        max_untraceable=3, max_untraceable_ratio=0.15,
                        max_section_deletion=0.34, max_growth=3.0)
    assert r.ok, r.issues


def test_percent_form_allowed() -> None:
    new = _md(*_GOOD_SECTIONS, ("数据质量", "- 覆盖率 97% 达标。"))
    r = validate_memory(new, old_md=OLD_MEMORY, pack=_pack(),
                        tol_abs=0.5, tol_rel=0.05,
                        max_untraceable=3, max_untraceable_ratio=0.15,
                        max_section_deletion=0.34, max_growth=3.0)
    assert r.ok, r.issues


def test_feedback_numbers_allowed() -> None:
    pack = _pack(feedback=[{"timestamp": "2026-11-30T10:00:00",
                            "note": "维修后温度降到 55 度左右"}])
    new = _md(*_GOOD_SECTIONS, ("维护动作", "- 维修后温度 55 度，恢复正常。"))
    r = validate_memory(new, old_md=OLD_MEMORY, pack=pack,
                        tol_abs=0.5, tol_rel=0.05,
                        max_untraceable=3, max_untraceable_ratio=0.15,
                        max_section_deletion=0.34, max_growth=3.0)
    assert r.ok, r.issues


def test_section_deletion_over_ratio_rejected() -> None:
    new = _md(("运行洞察", "- 轴承温度均值 62.1 度，最大 64.0 度。"))
    r = validate_memory(new, old_md=OLD_MEMORY, pack=_pack(),
                        tol_abs=0.5, tol_rel=0.05,
                        max_untraceable=3, max_untraceable_ratio=0.15,
                        max_section_deletion=0.34, max_growth=3.0)
    assert r.ok is False
    assert any(i.code == "section_deleted" for i in r.issues)


def test_section_deletion_within_ratio_allowed() -> None:
    # 2 of 3 old sections kept: 1/3 deletion <= 0.34
    new = _md(("运行洞察", "- 轴承温度均值 62.1 度。"),
              ("阈值校准", "- 阈值基本匹配。"))
    r = validate_memory(new, old_md=OLD_MEMORY, pack=_pack(),
                        tol_abs=0.5, tol_rel=0.05,
                        max_untraceable=3, max_untraceable_ratio=0.15,
                        max_section_deletion=0.34, max_growth=3.0)
    assert r.ok, r.issues


def test_duplicate_heading_rejected() -> None:
    new = _md(("运行洞察", "- 温度均值 62.1 度。"),
              ("运行洞察", "- 又一个温度节 64.0 度。"))
    r = validate_memory(new, old_md=OLD_MEMORY, pack=_pack(),
                        tol_abs=0.5, tol_rel=0.05,
                        max_untraceable=3, max_untraceable_ratio=0.15,
                        max_section_deletion=0.34, max_growth=3.0)
    assert r.ok is False
    assert any(i.code == "duplicate_heading" for i in r.issues)


def test_no_sections_rejected() -> None:
    refusal = ("很抱歉，我无法根据提供的信息生成完整的记忆文档，"
               "因为输入数据中缺少足够的运行指标和反馈记录，无法得出可靠结论。"
               "请提供更多窗口数据后再试。")
    r = validate_memory(refusal,
                        old_md=OLD_MEMORY, pack=_pack(),
                        tol_abs=0.5, tol_rel=0.05,
                        max_untraceable=3, max_untraceable_ratio=0.15,
                        max_section_deletion=0.34, max_growth=3.0)
    assert r.ok is False
    assert any(i.code == "no_sections" for i in r.issues)


def test_too_short_rejected() -> None:
    new = _md(("运行洞察", "- ok"))
    r = validate_memory(new, old_md=OLD_MEMORY, pack=_pack(),
                        tol_abs=0.5, tol_rel=0.05,
                        max_untraceable=3, max_untraceable_ratio=0.15,
                        max_section_deletion=0.34, max_growth=3.0)
    assert r.ok is False
    assert any(i.code == "too_short" for i in r.issues)


def test_size_explosion_rejected() -> None:
    # long memory so the 4000-char baseline doesn't mask the growth rule
    long_old = OLD_MEMORY + "\n".join(
        f"\n## 历史记录{i}\n\n- 温度均值 62.1 度，最大 64.0 度。" for i in range(1, 25))
    pack = _pack(old_memory=long_old)
    new = _md(*[("运行洞察", f"- 温度均值 62.1 度，第 {i} 次观察，最大 64.0 度。")
                for i in range(1, 25)],
              *[("运行洞察", f"- 温度均值 62.1 度，第 {i} 次观察，最大 64.0 度。")
                for i in range(25, 140)])
    r = validate_memory(new, old_md=long_old, pack=pack,
                        tol_abs=0.5, tol_rel=0.05,
                        max_untraceable=200, max_untraceable_ratio=1.0,
                        max_section_deletion=1.0, max_growth=3.0)
    assert r.ok is False
    assert any(i.code == "size_explosion" for i in r.issues)


def test_ratio_cap_tolerates_paraphrase() -> None:
    # one rounded/paraphrased number among many: within the count+ratio cap
    sections = [
        ("运行洞察", "- 温度均值 62.1 度，最小 59.9 度，最大 64.0 度，p95 63.5 度。"),
        ("阈值校准", "- 标准差 1.2，趋势 1.5 度每小时。"),
        ("数据质量", "- 覆盖率 97%，样本数 58 条，期望 60 条。"),
        ("维护动作", "- 检查周期约 63.4 度。"),  # paraphrased (63.5→63.4 is within tol)
    ]
    new = _md(*sections)
    r = validate_memory(new, old_md=OLD_MEMORY, pack=_pack(),
                        tol_abs=0.5, tol_rel=0.05,
                        max_untraceable=3, max_untraceable_ratio=0.15,
                        max_section_deletion=0.34, max_growth=3.0)
    assert r.ok, r.issues


def test_evidence_pack_tracks_sources() -> None:
    pack = _pack(feedback=[{"timestamp": "2026-11-30T10:00:00", "note": "降到 55 度"}],
                 prev_conclusion="本窗口温度 62.1 度，正常。")
    assert "snapshot" in pack.sources
    assert "memory" in pack.sources
    assert "feedback" in pack.sources
    assert "conclusion" in pack.sources
    assert 55.0 in pack.allowed
    assert evidence_values_from_snapshot(_snapshot())[0] in pack.allowed or pack.allowed


# --------------------------------------------------------------------------- #
# R7 (v0.8.7) no_evidence_numbers — number-free fabrication burst
# --------------------------------------------------------------------------- #
def test_number_free_fabrication_rejected() -> None:
    """A confident hallucination writing NO numbers passes R6 by construction
    ("nothing untraceable") — the burst-level check rejects a write whose
    NEW sections cite zero evidence numbers."""
    new = _md(("运行展望", "- 设备运行稳定，预计下月可能出现故障，需要持续观察。"))
    r = validate_memory(new, old_md=OLD_MEMORY, pack=_pack(),
                        tol_abs=0.5, tol_rel=0.05,
                        max_untraceable=3, max_untraceable_ratio=0.15,
                        max_section_deletion=0.34, max_growth=3.0)
    assert r.ok is False
    assert any(i.code == "no_evidence_numbers" for i in r.issues)


def test_qualitative_sections_allowed_alongside_evidence() -> None:
    """Qualitative sections are legitimate — a write that ALSO anchors one
    new section in evidence numbers passes (per-section policing was too
    strict and rejected honest rewrites)."""
    new = _md(
        ("运行洞察", "- 轴承温度均值 62.1 度，最大 64.0 度。"),
        ("阈值校准", "- 当前报警阈值基本匹配实际波动。"),
        ("维护动作", "- 检查周期调整为每 58 个采样窗口一次。"),
        ("运行展望", "- 设备运行稳定，需要持续观察。"),
    )
    r = validate_memory(new, old_md=OLD_MEMORY, pack=_pack(),
                        tol_abs=0.5, tol_rel=0.05,
                        max_untraceable=3, max_untraceable_ratio=0.15,
                        max_section_deletion=0.34, max_growth=3.0)
    assert r.ok, r.issues


def test_carried_over_sections_not_policed_by_r7() -> None:
    """Sections already in old memory keep old behavior — R7 only judges what
    this pass NEWLY adds (a pure carry-forward rewrite must still pass)."""
    r = validate_memory(OLD_MEMORY, old_md=OLD_MEMORY, pack=_pack(),
                        tol_abs=0.5, tol_rel=0.05,
                        max_untraceable=3, max_untraceable_ratio=0.15,
                        max_section_deletion=0.0, max_growth=3.0)
    assert r.ok, r.issues


# --------------------------------------------------------------------------- #
# evidence-pack context budget: prompt and allowed set trim together
# --------------------------------------------------------------------------- #
def _fleet_snapshots(n: int, metrics: int = 30) -> list[dict]:
    snaps = []
    for i in range(n):
        s = _snapshot(mean=60.0 + i)
        s["window_start"] = f"2026-12-{10 + i:02d}T02:00:00+00:00"
        s["window_end"] = f"2026-12-{10 + i:02d}T02:01:00+00:00"
        s["metrics"] = [
            {"key": f"m{j:02d}", "unit": "A", "n": 60, "mean": 100.0 + j + i,
             "std": 1.0, "min": 90.0 + j, "max": 110.0 + j, "p50": 100.0 + j,
             "p95": 108.0 + j, "slope": 0.5, "level": "info"}
            for j in range(metrics)
        ]
        snaps.append(s)
    return snaps


def test_pack_budget_drops_oldest_windows_and_keeps_feedback() -> None:
    snaps = _fleet_snapshots(6)
    feedback = [{"timestamp": "2026-12-17T10:00:00+00:00", "note": "压力已校准到 5.8 bar"}]
    full = build_evidence_pack(snaps, "", feedback, "", max_snapshots=6)
    budgeted = build_evidence_pack(snaps, "", feedback, "",
                                   max_snapshots=6, max_chars=len(full.text) // 4)
    assert len(budgeted.text) < len(full.text)
    assert "预算裁剪" in budgeted.text
    # only the newest window survives, older ones are gone
    assert "2026-12-15" in budgeted.text
    assert "2026-12-14" not in budgeted.text
    assert "2026-12-10" not in budgeted.text
    # operator feedback is never trimmed away
    assert "压力已校准到 5.8 bar" in budgeted.text
    # allowed set is built from the SAME trimmed windows: an oldest-only
    # value (m00 mean of window 0 = 100.0) is no longer allowed via snapshot
    newest_only = build_evidence_pack(snaps[-1:], "", feedback, "", max_snapshots=6)
    assert budgeted.allowed == newest_only.allowed


def test_pack_budget_zero_is_legacy_unbounded() -> None:
    snaps = _fleet_snapshots(6)
    a = build_evidence_pack(snaps, "", [], "", max_snapshots=6)
    b = build_evidence_pack(snaps, "", [], "", max_snapshots=6, max_chars=0)
    assert a.text == b.text and a.allowed == b.allowed
    assert "预算裁剪" not in a.text


def test_pack_budget_keeps_single_window_even_if_oversized() -> None:
    snaps = _fleet_snapshots(2, metrics=60)
    pack = build_evidence_pack(snaps, "", [], "", max_snapshots=6, max_chars=100)
    # one window always survives — the caller's pre-flight is the final guard
    assert pack.text.count("### 窗口") == 1
    assert "2026-12-11" in pack.text

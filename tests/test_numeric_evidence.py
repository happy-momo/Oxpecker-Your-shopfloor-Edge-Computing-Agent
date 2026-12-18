"""Shared numeric-evidence helpers: extraction, tolerance matching, evidence sets."""

from __future__ import annotations

from oxpecker.core.numeric_evidence import (
    evidence_lines,
    evidence_values_from_snapshot,
    extract_numbers,
    matches,
)


def _snapshot() -> dict:
    """Minimal realistic snapshot, shaped like real analyze() output."""
    return {
        "asset_id": "pump1",
        "window_start": "2026-11-30T02:00:00+00:00",
        "window_end": "2026-11-30T02:01:00+00:00",
        "status": "healthy",
        "overall_level": "warn",
        "coverage": 0.97,
        "sample_count": 58,
        "expected_samples": 60,
        "actual_span_s": 59.0,
        "duration_s": 60.0,
        "headline": "temp 越限",
        "metrics": [
            {"key": "temp", "unit": "degC", "n": 58, "mean": 62.1, "std": 1.2,
             "min": 59.9, "max": 64.0, "p50": 62.0, "p95": 63.5,
             "over_warn_runs": 1, "over_warn_samples": 3, "slope": 1.5,
             "level": "warn"},
            {"key": "vibration", "unit": "mm/s", "n": 58, "mean": 3.2, "std": 0.4,
             "min": 2.6, "max": 4.1, "p50": 3.1, "p95": 3.9, "slope": 0.0,
             "level": "info"},
        ],
    }


# --------------------------------------------------------------------------- #
# extract_numbers
# --------------------------------------------------------------------------- #
def test_extract_numbers_basic() -> None:
    assert extract_numbers("均值 62.1，最大 64.0 mm/s") == [62.1, 64.0]


def test_extract_numbers_ignores_list_markers() -> None:
    text = "1. 第一条建议\n2. 第二条建议\n均值 62.1"
    assert extract_numbers(text) == [62.1]


def test_extract_numbers_strips_html_comments() -> None:
    text = "<!-- oxpecker: numbers-unverified n=2 -->\n均值 62.1"
    assert extract_numbers(text) == [62.1]


def test_extract_numbers_strips_data_scope_frontmatter() -> None:
    text = ("---\nprovider: mock\ntokens: 4096\n---\n--- end data-scope ---\n"
            "均值 62.1")
    assert extract_numbers(text) == [62.1]


def test_extract_numbers_handles_negatives() -> None:
    assert extract_numbers("温度 -3.5 度，阈值 0.5") == [-3.5, 0.5]


# --------------------------------------------------------------------------- #
# matches
# --------------------------------------------------------------------------- #
def test_matches_exact_and_abs_tolerance() -> None:
    assert matches(62.1, [62.1])
    assert matches(62.0, [62.1])          # within tol_abs=0.5
    assert not matches(999.0, [62.1])


def test_matches_relative_tolerance() -> None:
    # 5% of 200 is 10, so 209 matches but 211 does not
    assert matches(209.0, [200.0])
    assert not matches(211.0, [200.0])


def test_matches_percent_form() -> None:
    assert matches(97.0, [0.97])          # coverage stated as percent
    assert matches(0.97, [97.0])


def test_matches_signed_equivalence() -> None:
    assert matches(1.5, [-1.5])
    assert matches(-1.5, [1.5])


# --------------------------------------------------------------------------- #
# evidence_values_from_snapshot
# --------------------------------------------------------------------------- #
def test_evidence_values_from_snapshot() -> None:
    vals = evidence_values_from_snapshot(_snapshot())
    vset = set(vals)
    # metric stats
    for v in (62.1, 64.0, 3.2, 4.1, 63.5, 1.5, 1.2, 2.6, 3.9):
        assert v in vset, f"missing {v}"
    # snapshot-level
    for v in (0.97, 97.0, 58.0, 60.0, 59.0, 60.0):
        assert v in vset, f"missing {v}"
    # derived spans: max-min for both metrics
    assert 4.1 in vset and 1.5 in vset    # 64.0-59.9=4.1, 4.1-2.6=1.5


def test_evidence_values_includes_window_digits() -> None:
    vals = evidence_values_from_snapshot(_snapshot())
    vset = set(vals)
    assert 2026.0 in vset
    assert 2.0 in vset                    # hour from window timestamps


def test_evidence_values_handles_empty_snapshot() -> None:
    vals = evidence_values_from_snapshot({"metrics": [], "coverage": 0.0})
    assert 0.0 in vals


# --------------------------------------------------------------------------- #
# evidence_lines
# --------------------------------------------------------------------------- #
def test_evidence_lines_lists_metrics_and_spans() -> None:
    lines = evidence_lines([_snapshot()])
    text = "\n".join(lines)
    assert "temp" in text and "vibration" in text
    assert "span" in text                 # derived range line
    assert "62.1" in text and "3.2" in text


def test_evidence_lines_newest_window_first() -> None:
    s1 = _snapshot()
    s2 = dict(_snapshot())
    s2["window_end"] = "2026-11-30T02:02:00+00:00"
    lines = evidence_lines([s1, s2])
    idx1 = "\n".join(lines)
    # newest (s2, 02:02) appears before older (s1, 02:01)
    assert idx1.index("02:02") < idx1.index("02:01")


def test_evidence_lines_respects_limit() -> None:
    snaps = [_snapshot() for _ in range(10)]
    lines = evidence_lines(snaps, limit=3)
    assert len([l for l in lines if l.startswith("### 窗口")]) == 3


def test_evidence_lines_expose_fit_quality_r2() -> None:
    """Trend significance evidence: slope alone misleads — the rendered line
    must carry slope_r2 so prompts can discipline '明显趋势' claims."""
    snap = _snapshot()
    snap["metrics"][0]["slope_r2"] = 0.031
    text = "\n".join(evidence_lines([snap]))
    assert "r2=0.031" in text
    # missing r2 renders as —, never a fabricated number
    snap["metrics"][0].pop("slope_r2")
    text = "\n".join(evidence_lines([snap]))
    assert "r2=—" in text


# --------------------------------------------------------------------------- #
# B4: deterministic direction words — the machine decides 上升/下降/波动, the
# model only quotes. Live review caught "从346下降至360" and r2=0.142 called
# "显著"; prompt discipline alone did not hold on a 4B model.
# --------------------------------------------------------------------------- #
def test_trend_word_missing_fit_is_unknown() -> None:
    from oxpecker.core.numeric_evidence import trend_word
    assert trend_word({"key": "temp"}) == "趋势未知"
    assert trend_word({"slope": 1.5}) == "趋势未知"   # r2 missing


def test_trend_word_weak_fit_is_fluctuation() -> None:
    from oxpecker.core.numeric_evidence import trend_word
    m = {"slope": 120.0, "slope_r2": 0.142, "std": 1.0,
         "window_start": "2026-11-30T02:00:00+00:00",
         "window_end": "2026-11-30T03:00:00+00:00"}
    assert trend_word(m) == "波动（拟合弱）"


def test_trend_word_strong_material_fit_gives_direction() -> None:
    from oxpecker.core.numeric_evidence import trend_word
    base = {"slope_r2": 0.9, "std": 1.0,
            "window_start": "2026-11-30T02:00:00+00:00",
            "window_end": "2026-11-30T03:00:00+00:00"}
    assert trend_word(dict(base, slope=120.0)) == "上升"
    assert trend_word(dict(base, slope=-120.0)) == "下降"


def test_trend_word_immaterial_change_is_fluctuation() -> None:
    """Strong fit but the fitted change is smaller than the noise (std) —
    statistically real, operationally meaningless: no direction claim."""
    from oxpecker.core.numeric_evidence import trend_word
    m = {"slope": 1.5, "slope_r2": 0.9, "std": 5.0,
         "window_start": "2026-11-30T02:00:00+00:00",
         "window_end": "2026-11-30T02:01:00+00:00"}
    assert trend_word(m) == "波动（拟合弱）"


def test_trend_word_without_window_is_conservative() -> None:
    """No parseable window → materiality cannot be sized → no direction."""
    from oxpecker.core.numeric_evidence import trend_word
    assert trend_word({"slope": 120.0, "slope_r2": 0.9, "std": 1.0}) == "波动（拟合弱）"


def test_evidence_lines_carry_direction_word() -> None:
    snap = _snapshot()
    snap["metrics"][0]["slope_r2"] = 0.031   # weak fit despite slope=1.5
    text = "\n".join(evidence_lines([snap]))
    assert "方向=波动（拟合弱）" in text
    # missing fit renders 趋势未知, never a fabricated direction
    snap["metrics"][1].pop("slope", None)
    text = "\n".join(evidence_lines([snap]))
    assert "方向=趋势未知" in text

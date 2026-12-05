"""Shared numeric-evidence helpers — the deterministic truth set for prompts.

One direction of the v0.8 trust chain: everything a prompt shows the model is
machine-generated number material; the learn validator and the report number
verifier both compare the model's output numbers against the same evidence set
(built from snapshots). Anything the model writes that is not in the set — nor
in old memory, feedback, or the previous conclusion — is not a fact it was
given, i.e. a fabrication candidate.

All functions are pure and deterministic: no LLM, no clock, no randomness.
"""

from __future__ import annotations

import re
from typing import Any, Iterable

_NUM_RE = re.compile(r"-?\d+(?:\.\d+)?")
_LIST_MARKER_RE = re.compile(r"^\s*\d+\.\s")
_HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
_DATA_SCOPE_END = "--- end data-scope ---"


def _strip_machine_regions(text: str) -> str:
    """Remove text regions stamped by machines, not written by the model.

    * HTML comments (DATA-SCOPE badges, oxpecker stamps, token counts)
    * everything before the data-scope end marker (front-matter the archive
      path prepends after generation)
    * markdown ordered-list markers ("1. ", "2. ") — enumeration, not facts
    """
    text = _HTML_COMMENT_RE.sub(" ", text)
    idx = text.find(_DATA_SCOPE_END)
    if idx >= 0:
        text = text[idx + len(_DATA_SCOPE_END):]
    lines = [
        _LIST_MARKER_RE.sub("", line) if _LIST_MARKER_RE.match(line) else line
        for line in text.splitlines()
    ]
    return "\n".join(lines)


def extract_numbers(text: str) -> list[float]:
    """All numbers the *model* wrote in ``text`` (machine regions stripped)."""
    out: list[float] = []
    for m in _NUM_RE.finditer(_strip_machine_regions(text)):
        try:
            out.append(float(m.group(0)))
        except ValueError:  # pragma: no cover — regex guarantees parseable
            continue
    return out


def matches(value: float, allowed: Iterable[float], *,
            tol_abs: float = 0.5, tol_rel: float = 0.05) -> bool:
    """True when ``value`` matches some allowed number within tolerance.

    Equivalences accepted (deterministic, documented):
    * tolerance: |value - a| <= max(tol_abs, tol_rel * |value|) — models round
    * percent form: 97.0 vs 0.97 (coverage stated as percent)
    * sign: |value| — fields may be reported with or without sign
    """
    for a in allowed:
        # candidate equivalences. Sign/abs use the normal tolerance.
        for a2 in (a, -a, abs(a)):
            if abs(value - a2) <= max(tol_abs, tol_rel * abs(value)):
                return True
        # percent form (coverage 0.97 ↔ 97%): exactly one side carries the
        # ×100 scale, and the scaled side lands in 0–100+ε. Tight tolerance so
        # a stray small evidence number cannot "scale up" to excuse a large
        # fabricated one, and a value/100 can never re-match the same small
        # evidence number.
        pct_tol = 0.11
        if abs(a) <= 1.0 < abs(value) and abs(value) <= 100.0 + pct_tol:
            if abs(value - a * 100.0) <= pct_tol:
                return True
        elif abs(value) <= 1.0 < abs(a):
            if abs(value * 100.0 - a) <= pct_tol:
                return True
    return False


def _numbers_of(obj: Any) -> Iterable[float]:
    """Yield every numeric leaf value of a nested dict/list structure."""
    if isinstance(obj, bool):  # bool is an int subclass — not metric data
        return
    if isinstance(obj, (int, float)):
        yield float(obj)
        return
    if isinstance(obj, dict):
        for v in obj.values():
            yield from _numbers_of(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _numbers_of(v)


def evidence_values_from_snapshot(snapshot: dict[str, Any]) -> list[float]:
    """Every deterministic number a report/learn prompt was shown.

    Includes metric stats, snapshot-level coverage/counts, derived spans
    (max-min, max-mean) so comparisons like "温度上升了 X 度" stay traceable,
    plus the digits embedded in window timestamps (windows/dates the model
    legitimately cites).
    """
    out: list[float] = list(_numbers_of(snapshot))
    for m in snapshot.get("metrics") or []:
        mx, mn, mean = m.get("max"), m.get("min"), m.get("mean")
        if isinstance(mx, (int, float)) and isinstance(mn, (int, float)):
            out.append(float(mx) - float(mn))            # span
        if isinstance(mx, (int, float)) and isinstance(mean, (int, float)):
            out.append(float(mx) - float(mean))          # peak above mean
    cov = snapshot.get("coverage")
    if isinstance(cov, (int, float)):
        out.append(float(cov) * 100.0)                   # percent form
    # timestamp digits: 2026-11-30T02:01:00+00:00 → 2026, 11, 30, 2, 1, 0
    for key in ("window_start", "window_end"):
        for part in re.findall(r"\d+", str(snapshot.get(key, ""))):
            out.append(float(part))
    return out


def evidence_values_from_asset(asset: Any) -> list[float]:
    """Every deterministic number the *asset spec* injects into prompts.

    Report prompts render ASSET.md, whose parameter bands come from the asset
    spec (loader.asset_to_asset_md: normal=[...] warn=[...] critical=[...]).
    A model that cites those thresholds is quoting the prompt's own material —
    that is legitimate reference, not fabrication. But the verifier's allowed
    set was built only from snapshot values, so such citations were flagged
    untraceable and the conclusion withheld from learning.

    This closes the gap: the config thresholds are part of the evidence the
    model was given, so they belong in the allowed-number set. The learn path
    does NOT inject ASSET.md, so its validator is unaffected unless the caller
    opts in by passing this asset's values too — see builder callers.
    """
    out: list[float] = []
    for m in asset.metrics:
        for key in ("norm_min", "norm_max", "warn_min", "warn_max",
                    "crit_min", "crit_max"):
            v = getattr(m, key, None)
            if isinstance(v, (int, float)):
                out.append(float(v))
    return out


def evidence_lines(snapshots: list[dict[str, Any]], limit: int = 6) -> list[str]:
    """Render the deterministic evidence block injected into learn prompts.

    ``snapshots`` must be chronological (oldest first); the newest ``limit``
    windows are shown newest-first so the model sees the latest state on top.
    """
    lines: list[str] = []
    for snap in list(snapshots)[-limit:][::-1]:
        lines.append(
            f"### 窗口 {snap.get('window_start', '?')} ~ {snap.get('window_end', '?')}")
        lines.append(
            f"- 状态 {snap.get('status', '?')}, 级别 {snap.get('overall_level', '?')}, "
            f"覆盖率 {snap.get('coverage', 0.0)}, 样本数 {snap.get('sample_count', 0)}")
        for m in snap.get("metrics") or []:
            slope = m.get("slope")
            slope_txt = "—" if slope is None else f"{slope:.4f}/h"
            lines.append(
                f"- {m.get('key')}[{m.get('unit', '')}]: n={m.get('n')} "
                f"mean={m.get('mean')} min={m.get('min')} max={m.get('max')} "
                f"p95={m.get('p95')} std={m.get('std')} trend={slope_txt} "
                f"level={m.get('level')}")
            mx, mn = m.get("max"), m.get("min")
            if isinstance(mx, (int, float)) and isinstance(mn, (int, float)):
                lines.append(f"- {m.get('key')} span={float(mx) - float(mn):.4f}")
        lines.append("")
    return lines

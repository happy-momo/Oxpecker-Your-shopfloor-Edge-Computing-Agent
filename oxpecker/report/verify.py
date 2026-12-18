"""Deterministic verification of numbers in model-generated reports."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from ..core.numeric_evidence import (
    evidence_values_from_asset,
    evidence_values_from_snapshot,
    extract_numbers,
    matches,
)

# A real report carries the prompt's mandated section skeleton. A chat-style
# acknowledgment ("报告已生成并发送。") has none — and with zero numbers it
# would otherwise pass verification vacuously and feed the learn loop.
_SECTION_RE = re.compile(r"(?:^|\n)#{1,2} ")
_MIN_REPORT_CHARS = 200

# B5: the prompt mandates EXACT section headers, but the structural gate only
# checked "has any #/## heading" — live review found renamed sections
# ("Anomalies and Observations"/"Conclusion") sailing through. Missing the
# mandated skeleton and a non-Chinese body are *warnings*: observable stamps,
# never numeric-truth claims, so they do not flip ``ok`` (stamp mode must not
# block, and the learn gate keys off numbers_verified, not structure).
_REQUIRED_SECTIONS = (
    "Executive Summary",
    "Key Metrics",
    "Anomalies & Detections",
    "Assessment",
    "Recommendations",
    "Confidence & Data Scope",
)
_HEADING_RE = re.compile(r"(?:^|\n)#{1,6}\s+(.+)")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_LETTER_RE = re.compile(r"[A-Za-z]")
_MIN_CJK_RATIO = 0.3
_MIN_LETTERS_FOR_RATIO = 50


@dataclass(frozen=True)
class ReportVerification:
    ok: bool
    total_numbers: int
    untraceable_numbers: list[float]
    issues: tuple[str, ...] = ()
    # B5: structural-discipline warnings (missing mandated sections, low CJK
    # ratio). Deliberately separate from ``issues``/``ok`` — archived as a
    # stamp so drift is observable without blocking stamp-mode reports.
    warnings: tuple[str, ...] = ()

    def __bool__(self) -> bool:
        return self.ok


def verify_report_numbers(
    report_md: str,
    snapshot: dict[str, Any],
    *,
    asset: Any = None,
    tol_abs: float = 0.5,
    tol_rel: float = 0.05,
) -> ReportVerification:
    """Check model-written report numbers against the snapshot evidence set.

    ``asset`` (optional) adds the asset-spec thresholds (normal/warn/critical
    bands) to the allowed set — those bands are rendered into ASSET.md and the
    report prompt, so a model citing them is referencing prompt material, not
    fabricating. Without it the previously-observed false positives stay
    (a model quoting its own prompt's thresholds reads as untraceable).
    """
    values = extract_numbers(report_md)
    allowed = evidence_values_from_snapshot(snapshot)
    if asset is not None:
        allowed.extend(evidence_values_from_asset(asset))
    untraceable = [
        value for value in values
        if not matches(value, allowed, tol_abs=tol_abs, tol_rel=tol_rel)
    ]
    issues = [f"untraceable_number:{value:g}" for value in untraceable]
    body = report_md.strip()
    if len(body) < _MIN_REPORT_CHARS:
        issues.append(f"degenerate_report:length {len(body)} < {_MIN_REPORT_CHARS}")
    if not _SECTION_RE.search(body):
        issues.append("degenerate_report:no_sections")
    warnings = _structure_warnings(body)
    return ReportVerification(
        ok=not issues,
        total_numbers=len(values),
        untraceable_numbers=untraceable,
        issues=tuple(issues),
        warnings=warnings,
    )


def _structure_warnings(body: str) -> tuple[str, ...]:
    """B5 structural drift checks — warnings only, never gate ``ok``.

    * every mandated section header must appear (case-insensitive match on
      the heading text, so trailing prompt annotations don't false-flag)
    * the body must be Chinese-dominant: CJK chars / (CJK + ASCII letters).
      Metric keys and units are ASCII, so a healthy Chinese report still
      clears 0.3 comfortably; an English body lands near 0.
    """
    out: list[str] = []
    headings = [h.strip().lower() for h in _HEADING_RE.findall(body)]
    for section in _REQUIRED_SECTIONS:
        if not any(section.lower() in h for h in headings):
            out.append(f"missing_section:{section}")
    cjk = len(_CJK_RE.findall(body))
    letters = len(_LETTER_RE.findall(body))
    if cjk + letters >= _MIN_LETTERS_FOR_RATIO:
        ratio = cjk / (cjk + letters)
        if ratio < _MIN_CJK_RATIO:
            out.append(f"low_cjk_ratio:{ratio:.2f}")
    return tuple(out)


verify_report = verify_report_numbers

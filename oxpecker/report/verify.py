"""Deterministic verification of numbers in model-generated reports."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ..core.numeric_evidence import (
    evidence_values_from_asset,
    evidence_values_from_snapshot,
    extract_numbers,
    matches,
)


@dataclass(frozen=True)
class ReportVerification:
    ok: bool
    total_numbers: int
    untraceable_numbers: list[float]
    issues: tuple[str, ...] = ()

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
    issues = (
        tuple(f"untraceable_number:{value:g}" for value in untraceable)
        if untraceable else ()
    )
    return ReportVerification(
        ok=not untraceable,
        total_numbers=len(values),
        untraceable_numbers=untraceable,
        issues=issues,
    )


verify_report = verify_report_numbers

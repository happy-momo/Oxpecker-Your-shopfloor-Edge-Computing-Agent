"""Deterministic, complete threshold candidates for measured calibration."""

from __future__ import annotations

import math

from .band_check import validate_band_overlap

FIELDS = ("norm_min", "norm_max", "warn_min", "warn_max", "crit_min", "crit_max")
_FIELDS = FIELDS


def _gap(p50: float, std: float) -> float:
    """Keep a measurable band width for rounded or nearly constant signals."""
    return max(abs(std) * 0.5, abs(p50) * 0.02, 1e-4)


def _high_bounds(p95: float, std: float) -> tuple[float, float]:
    warning = round(p95 + 0.5 * std, 4)
    critical = round(p95 + 2.0 * std, 4)
    if critical <= warning:
        critical = round(warning + _gap(p95, std), 4)
    return warning, critical


def _low_bounds(observed_min: float, std: float, *, non_negative: bool) -> tuple[float, float]:
    floor = 0.0 if non_negative else -math.inf
    warning = round(max(floor, observed_min - 0.5 * std), 4)
    critical = round(max(floor, observed_min - 2.0 * std), 4)
    if critical >= warning:
        critical = round(warning - _gap(observed_min, std), 4)
    return warning, critical


def _valid(candidate: dict[str, float | None]) -> bool:
    for lower, upper in (("norm_min", "norm_max"), ("warn_min", "warn_max"),
                         ("crit_min", "crit_max")):
        lo, hi = candidate[lower], candidate[upper]
        if lo is not None and hi is not None and lo > hi:
            return False
    return validate_band_overlap(candidate) is None


def _normal_inside_bands(*, p50: float, std: float, observed_min: float | None,
                         warn_min: float | None, warn_max: float,
                         crit_min: float | None, crit_max: float,
                         ) -> tuple[float, float] | None:
    """Keep the p50 ± 0.5σ normal range inside the candidate's evidence bands."""
    lower = warn_min if warn_min is not None else crit_min
    spread = 0.5 * std
    if std <= max(abs(p50) * 1e-4, 1e-6):
        spread = max(spread, 0.5 * _gap(p50, std))
    lo = p50 - spread
    hi = min(p50 + spread, warn_max)
    if lower is not None:
        lo = max(lo, lower)
    if observed_min is not None and observed_min >= 0:
        lo = max(0.0, lo)
    lo, hi = round(lo, 4), round(hi, 4)
    if lo >= hi:
        return None
    candidate = {
        "norm_min": lo, "norm_max": hi,
        "warn_min": warn_min, "warn_max": warn_max,
        "crit_min": crit_min, "crit_max": crit_max,
    }
    return (lo, hi) if _valid(candidate) else None


def complete_calibration_candidate(*, p50: float, p95: float, std: float,
                                   observed_min: float | None,
                                   low_side: bool) -> tuple[dict[str, float | None] | None, str]:
    """Return six explicit finite bounds, or a stable machine-readable refusal."""
    if not all(math.isfinite(v) and v >= 0 for v in (std,)) \
            or not all(math.isfinite(v) for v in (p50, p95)) \
            or (observed_min is not None and not math.isfinite(observed_min)) \
            or p95 < p50:
        return None, "calibration_no_valid_candidate"
    if observed_min is not None and observed_min > p50:
        return None, "calibration_no_valid_candidate"

    warn_max, crit_max = _high_bounds(p95, std)
    warn_min: float | None = None
    crit_min: float | None = None
    # A low-side threshold requires room below the observed central range;
    # zero and near-zero observed values must not invent an alarm at zero.
    if low_side and observed_min is not None \
            and observed_min > max(1e-9, p50 * 0.01) \
            and p50 - observed_min > _gap(p50, std):
        warn_min, crit_min = _low_bounds(
            observed_min, std, non_negative=observed_min >= 0)

    normal = _normal_inside_bands(
        p50=p50, std=std, observed_min=observed_min,
        warn_min=warn_min, warn_max=warn_max,
        crit_min=crit_min, crit_max=crit_max)
    if normal is None:
        return None, "calibration_no_valid_candidate"
    candidate: dict[str, float | None] = {
        "norm_min": normal[0], "norm_max": normal[1],
        "warn_min": warn_min, "warn_max": warn_max,
        "crit_min": crit_min, "crit_max": crit_max,
    }
    if not _valid(candidate):
        return None, "calibration_no_valid_candidate"
    return {name: candidate[name] for name in _FIELDS}, ""

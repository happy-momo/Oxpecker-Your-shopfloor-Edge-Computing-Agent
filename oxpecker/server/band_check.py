"""Shared threshold-band validation for metric alarm bands.

The weld-line simulation test (2026-12-19) found the threshold PATCH accepted
a crit bound below the norm bound (crit_max=2.0 with norm_max=3.0), which
re-tagged a healthy robot's vibration as critical. Both the PATCH endpoint
and the asset CRUD validator need the same rules, so they live here once and
callers map messages to their own error style (``fail(...)`` vs ``OxError``).

Rule shape: SAME-SIDE ORDERING. The engine's ``_band_exceedance`` masks are
independent per side (over/under), so a legal layout only needs the crit
bound to not invert the escalation order on the side it lives on:

  * high-side only (norm_max <= warn_max <= crit_max, lower bounds unset)
  * nested two-sided (norm [1200,1600] ⊂ warn [1250,1620] ⊂ crit [1200,1700]
    on rpm-type metrics — over/under masks escalate these correctly)
  * low-side crit entirely below warn/norm (pressure collapse)
  * low-side crit below an UNBOUNDED-below reference (warn_min=None): legal
    when the crit band itself is bounded (crit_lo set) — the reference makes
    no claim on the low side, so a bounded crit band below its upper bound is
    a plain low-side trip

A reference band with BOTH bounds unset makes no claim on either side — it
is skipped entirely (live-journey regression: an unset warn band paired with
a two-sided crit band was rejected because crit_min>None-default comparisons
treated the absent reference as a claim).

A HIGH-SIDE-ONLY reference (warn_min unset, warn_max set) claims the range
(-inf, warn_max]: a crit_min at/below warn_max is the standard escalation
point, and anything starting at/above warn_max sits outside the claimed
range — neither inverts. (The mirror image of _crit_upper_inverted's
"bounded crit band below an unbounded-below reference" escape.)

Illegal: on a given side, the crit bound not reaching the milder band's bound
while the crit band also covers that side — samples trip critical while still
inside the milder band's range, inverting the escalation:

  * crit_max < warn_max/norm_max without sitting entirely below that band
    (an unbounded crit_min with an unbounded-below reference is exactly the
    weld-line bug: every in-norm sample above crit_max trips critical)
  * crit_min > warn_min/norm_min without sitting entirely above that band

Equality passes (escalating exactly at the milder bound is intended).
Pairwise min<=max ordering (warn_min<=warn_max etc.) stays at the call sites
— those carry their own error codes/messages.
"""

from __future__ import annotations

from typing import Any


def _crit_upper_inverted(crit_hi: float | None, crit_lo: float | None,
                         ref_lo: float | None, ref_hi: float | None) -> bool:
    """True when crit_max inverts the escalation order of the reference band."""
    if crit_hi is None or ref_hi is None or crit_hi >= ref_hi:
        return False
    if ref_lo is not None and crit_hi <= ref_lo:
        return False  # whole crit band below a bounded reference: low-side trip
    if ref_lo is None and crit_lo is not None:
        return False  # bounded crit band below an unbounded-below reference
    return True


def _crit_lower_inverted(crit_lo: float | None, crit_hi: float | None,
                         ref_lo: float | None, ref_hi: float | None) -> bool:
    """True when crit_min inverts the escalation order of the reference band."""
    if crit_lo is None:
        return False
    if ref_lo is not None and crit_lo <= ref_lo:
        return False
    if ref_lo is None and ref_hi is not None:
        # reference claims (-inf, ref_hi]; anything starting at/above its
        # upper bound escalates cleanly (the reference claims nothing above
        # it), and a crit_min below that bound is the escalation point itself
        return False
    if ref_hi is not None and crit_lo >= ref_hi:
        return False  # whole crit band above a bounded reference: high-side trip
    if ref_hi is None and crit_hi is not None:
        return False  # bounded crit band above an unbounded-above reference
    return True


def validate_band_overlap(bands: dict[str, Any], *, metric_key: str = "") -> str | None:
    """Return an error message for inverted/overlapping alarm bands, or None.

    Checks crit bounds against both the warn band and the norm band (same-side
    ordering — see module docstring). Pairwise min<=max ordering stays at the
    call sites.
    """
    crit_lo, crit_hi = bands.get("crit_min"), bands.get("crit_max")
    for ref_lo_key, ref_hi_key, name in (("warn_min", "warn_max", "warn"),
                                         ("norm_min", "norm_max", "normal")):
        ref_lo, ref_hi = bands.get(ref_lo_key), bands.get(ref_hi_key)
        if ref_lo is None and ref_hi is None:
            continue  # unset band claims nothing — crit may bound either side
        if _crit_upper_inverted(crit_hi, crit_lo, ref_lo, ref_hi):
            msg = (f"crit_max ({crit_hi}) is below the {name} upper bound "
                   f"({ref_hi}) — critical must escalate at or beyond the "
                   f"{name} bound, or the crit band must sit entirely below it")
            return f"{msg} (metric {metric_key})" if metric_key else msg
        if _crit_lower_inverted(crit_lo, crit_hi, ref_lo, ref_hi):
            msg = (f"crit_min ({crit_lo}) is above the {name} lower bound "
                   f"({ref_lo}) — critical must escalate at or beyond the "
                   f"{name} bound, or the crit band must sit entirely above it")
            return f"{msg} (metric {metric_key})" if metric_key else msg
    return None

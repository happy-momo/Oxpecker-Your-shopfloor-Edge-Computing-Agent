"""Deterministic data-integrity gates — pure logic, no LLM.

These functions decide, from the data itself and the scheduler context, whether a
snapshot / sample batch is trustworthy enough to drive model interpretation:
  * snapshot freshness (P1) used by the read gates (ask/monitor/report),
  * coverage / data-state classification (N2/N3),
  * the machine/run state machine (N4): planned downtime vs transient gap vs
    abnormal disconnection (OFFLINE).

Every verdict here is reproducible and unit-testable offline. The LLM only ever
sees the *outputs* of these gates; it never decides trust.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, UTC
from typing import Any

from ..config.model import AdviserConfig, AssetSpec, AssetState, TrustLevel
from ..core.asset_store import AssetStore


# --------------------------------------------------------------------------- #
# gate result
# --------------------------------------------------------------------------- #
@dataclass
class GateResult:
    ok: bool
    snapshot: dict[str, Any] | None
    state: AssetState
    reason: str


# --------------------------------------------------------------------------- #
# freshness helpers
# --------------------------------------------------------------------------- #
def _safe_iso(s: Any) -> str:
    if not isinstance(s, str):
        return str(s) if s is not None else ""
    return s


def snapshot_age_s(snapshot: dict[str, Any], now: datetime | None = None) -> float:
    """Age in seconds of a snapshot's window_end vs ``now``.

    Returns inf when the window_end is absent/unparseable so it is treated as
    stale. A FUTURE window_end (clock-skewed device, out-of-window samples) is
    also inf: clamping a negative age to 0 would let a bad snapshot read as
    "eternally fresh" and bypass the freshness gate entirely (P0 fix).
    """
    end = _safe_iso(snapshot.get("window_end"))
    if not end:
        return float("inf")
    now = now or datetime.now(UTC)
    try:
        ts = datetime.fromisoformat(end)
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=UTC)
        age = (now - ts).total_seconds()
        if age < 0:
            return float("inf")  # future-dated: cannot be trusted as fresh
        return age
    except ValueError:
        return float("inf")


def is_fresh(snapshot: dict[str, Any], now: datetime, freshness_s: int) -> bool:
    return snapshot_age_s(snapshot, now) <= freshness_s


# --------------------------------------------------------------------------- #
# state machine (N4 + scheduler context)
# --------------------------------------------------------------------------- #
def in_planned_downtime(asset: AssetSpec, now: datetime) -> bool:
    """True when ``now`` falls inside a configured planned-downtime window."""
    for w in asset.downtime_windows:
        try:
            start = datetime.fromisoformat(_safe_iso(w.get("start")))
            end = datetime.fromisoformat(_safe_iso(w.get("end")))
        except ValueError:
            continue
        if start.tzinfo is None:
            start = start.replace(tzinfo=UTC)
        if end.tzinfo is None:
            end = end.replace(tzinfo=UTC)
        if start <= now <= end:
            return True
    return False


def classify_snapshot_state(
    asset: AssetSpec,
    snap: dict[str, Any],
    consecutive_empty: int,
    now: datetime,
    config: AdviserConfig,
) -> AssetState:
    """Classify an asset's runtime state from data + scheduler context.

    Precedence: planned downtime > offline (consecutive empties) > freshness
    > data-state. Planned downtime counts as the only "expected empty" state and
    is therefore NOT an anomaly.
    """
    if in_planned_downtime(asset, now):
        return AssetState.PLANNED_DOWNTIME
    sample_count = int(snap.get("sample_count", snap.get("expected_samples", 0)))
    if snap.get("metrics") is None and snap.get("status") is None:
        sample_count = 0
    if sample_count == 0:
        # a truly empty window: offline once we've seen enough consecutive ones
        if consecutive_empty >= config.max_empty_windows:
            return AssetState.OFFLINE
        return AssetState.INSUFFICIENT
    if snapshot_age_s(snap, now) > config.data_freshness_s:
        return AssetState.STALE
    # else trust the data-state already computed into the snapshot — but a
    # missing or unrecognizable status must FAIL CLOSED (unknown), never be
    # promoted to healthy.
    state = snap.get("status")
    try:
        return AssetState(state) if state else AssetState.UNKNOWN
    except ValueError:
        return AssetState.UNKNOWN


def trust_from_state(state: AssetState) -> TrustLevel:
    """Deterministic trust mapping (kept here as the single public source)."""
    if state == AssetState.HEALTHY:
        return TrustLevel.FULL
    if state == AssetState.PARTIAL:
        return TrustLevel.PARTIAL
    if state == AssetState.INSUFFICIENT:
        return TrustLevel.LOW
    return TrustLevel.NONE


# --------------------------------------------------------------------------- #
# read gate (P1): what consumers ask before interpreting a snapshot
# --------------------------------------------------------------------------- #
def has_real_alert(snapshot: dict[str, Any]) -> bool:
    """True when the snapshot's deterministic layer recorded a genuine
    warn/critical verdict on at least one metric.

    Metric levels are computed by the engine's band-exceedance pass over
    ACTUAL samples — never by the LLM. A data-coverage verdict (INSUFFICIENT)
    describes how much data arrived; it must not bury a real alarm computed
    from the data that did (MED-6).
    """
    for m in snapshot.get("metrics") or []:
        if not isinstance(m, dict):
            continue
        if str(m.get("level", "")).lower() in ("warn", "warning", "critical"):
            return True
        # engine persistence fields: a metric may carry exceedance runs while
        # a coverage gate re-tagged its level (defensive; analyze() only does
        # that for INSUFFICIENT/UNKNOWN, but stored snapshots may vary)
        if any(int(m.get(k) or 0) > 0 for k in
               ("over_crit_runs", "under_crit_runs")):
            return True
    return False


# states where degraded pass is allowed: data arrived and was analyzed, just
# below the confidence bar. OFFLINE/UNKNOWN mean NO usable data at all — no
# alarm can exist in an empty window, so there is nothing to degrade to.
_DEGRADABLE_STATES = (AssetState.INSUFFICIENT,)


def gate_snapshot_for_read(
    store: AssetStore,
    asset: AssetSpec,
    config: AdviserConfig,
    now: datetime | None = None,
) -> GateResult:
    """Return whether the latest snapshot is fresh enough to interpret.

    The read gates (ask/monitor/report) call this FIRST and refuse to drive the
    model when it returns ok=False, so "no fresh data" is decided in the
    deterministic layer rather than left to LLM honesty.

    MED-6 degraded pass: a snapshot classified INSUFFICIENT (or below the
    coverage threshold) that nonetheless carries a REAL warn/critical metric
    verdict passes with ``reason="degraded:<cause>"`` instead of being
    rejected — a genuine alarm computed by the deterministic layer must reach
    the operator even when the window is thin. The pass is annotated (the
    reason is non-empty, QA/monitor surface it with the answer) and the
    snapshot's own status/trust stay honest (insufficient/low). Hard states
    (OFFLINE / UNKNOWN / STALE / PLANNED_DOWNTIME) still reject: their windows
    contain no analyzable data, so no alert can exist.
    """
    now = now or datetime.now(UTC)
    # v0.8.4: mtime-keyed cache inside the store — the hot read path (every
    # QA ask / monitor / report) no longer re-reads + re-parses the snapshot
    # file on each call; "latest" is still exactly what is on disk.
    snap = store.latest_snapshot(asset.asset_id)
    if snap is None:
        return GateResult(False, None, AssetState.UNKNOWN, "no_snapshot")
    if not _safe_iso(snap.get("window_end")):
        return GateResult(False, snap, AssetState.UNKNOWN, "empty_window_end")
    if not is_fresh(snap, now, config.data_freshness_s):
        return GateResult(False, snap, AssetState.STALE, "stale")
    state = snap.get("status")
    try:
        st = AssetState(state) if state else AssetState.UNKNOWN
    except ValueError:
        st = AssetState.UNKNOWN  # fail closed: unrecognized status ≠ healthy
    if getattr(config, "read_gate", "strict") == "strict":
        if st in _DEGRADABLE_STATES and has_real_alert(snap):
            return GateResult(True, snap, st, f"degraded:{st.value}_with_real_alert")
        if st in (
            AssetState.OFFLINE,
            AssetState.UNKNOWN,
            AssetState.INSUFFICIENT,
            AssetState.PLANNED_DOWNTIME,
        ):
            return GateResult(False, snap, st, st.value)
        try:
            coverage = float(snap.get("coverage", 0.0))
        except (TypeError, ValueError):
            coverage = 0.0
        if coverage < float(config.coverage_threshold):
            if has_real_alert(snap):
                return GateResult(True, snap, st,
                                  "degraded:low_coverage_with_real_alert")
            return GateResult(False, snap, st, "low_coverage")
    return GateResult(True, snap, st, "")
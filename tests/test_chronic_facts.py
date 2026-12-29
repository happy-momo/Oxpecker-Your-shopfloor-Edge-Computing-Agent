"""Unit tests for the cross-window chronic-facts engine (C1).

Pure-function discipline: every fact must be recomputable from the inputs;
insufficient evidence yields NO fact (empty arrays / None), never a guess.
"""

from __future__ import annotations

from datetime import UTC, datetime

from oxpecker.analytics.chronic import chronic_facts

# fixed reference clock — no wall-clock dependence in any assertion
NOW_DT = datetime(2026, 12, 29, 12, 0, 0, tzinfo=UTC)
NOW = NOW_DT.timestamp()
DAY = 86400.0


def _iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, UTC).isoformat()


def _snap(end_epoch: float, *, metrics: dict[str, tuple[float, str]] | None = None,
          status: str = "healthy", level: str = "info") -> dict:
    """metrics: key → (mean, level)."""
    return {
        "asset_id": "a1",
        "window_start": _iso(end_epoch - 600),
        "window_end": _iso(end_epoch),
        "status": status,
        "overall_level": level,
        "metrics": [
            {"key": k, "unit": "°C", "mean": mean, "level": lv, "n": 30}
            for k, (mean, lv) in (metrics or {}).items()
        ],
    }


def _alert(ts: float, subject: str = "warn", *, window_end: float | None = None,
           acked: bool = False) -> dict:
    return {
        "asset_id": "a1", "subject": subject, "ts": ts, "acked": acked,
        "window_end": _iso(window_end if window_end is not None else ts),
        "overall_level": "warn", "state": "healthy",
    }


# --------------------------------------------------------------------------- #
# empty / insufficient evidence
# --------------------------------------------------------------------------- #
def test_empty_inputs_yield_no_facts():
    facts = chronic_facts([], [], now=NOW)
    assert facts["window_count"] == 0
    assert facts["span_days"] is None
    assert facts["recurrences"] == []
    assert facts["drifts"] == []
    assert facts["recoveries"] == []


def test_single_window_no_drift_no_span():
    facts = chronic_facts([_snap(NOW, metrics={"temp": (70.0, "warn")})], [], now=NOW)
    assert facts["window_count"] == 1
    assert facts["span_days"] is None
    assert facts["drifts"] == []


def test_malformed_rows_are_ignored():
    facts = chronic_facts(
        ["junk", None, {"window_end": "not-a-date"}],  # type: ignore[list-item]
        [{"subject": "warn"}, {"ts": "bad", "subject": "warn"}],  # type: ignore[list-item]
        now=NOW)
    assert facts["recurrences"] == []
    assert facts["recoveries"] == []


# --------------------------------------------------------------------------- #
# recurrences: counts + interval trend
# --------------------------------------------------------------------------- #
def test_recurrence_counts_week_and_total():
    alerts = [
        _alert(NOW - 10 * DAY),                 # outside the 7d week
        _alert(NOW - 3 * DAY),
        _alert(NOW - 2 * DAY),
        _alert(NOW - 1 * DAY),
    ]
    facts = chronic_facts([], alerts, now=NOW)
    rec = facts["recurrences"][0]
    assert rec["subject"] == "warn"
    assert rec["count_7d"] == 3
    assert rec["count_total"] == 4
    assert rec["last_ts"] == NOW - 1 * DAY


def test_interval_shortening():
    # gaps: 4d then 1d → ratio 0.25 <= 0.7
    alerts = [_alert(NOW - 6 * DAY), _alert(NOW - 2 * DAY), _alert(NOW - 1 * DAY)]
    rec = chronic_facts([], alerts, now=NOW)["recurrences"][0]
    assert rec["interval_trend"] == "shortening"


def test_interval_lengthening():
    # gaps: 1d then 4d → ratio 4 >= 1.4
    alerts = [_alert(NOW - 5 * DAY), _alert(NOW - 4 * DAY), _alert(NOW)]
    rec = chronic_facts([], alerts, now=NOW)["recurrences"][0]
    assert rec["interval_trend"] == "lengthening"


def test_interval_steady():
    alerts = [_alert(NOW - 4 * DAY), _alert(NOW - 2 * DAY), _alert(NOW)]
    rec = chronic_facts([], alerts, now=NOW)["recurrences"][0]
    assert rec["interval_trend"] == "steady"


def test_interval_unknown_with_two_alerts():
    alerts = [_alert(NOW - 2 * DAY), _alert(NOW)]
    rec = chronic_facts([], alerts, now=NOW)["recurrences"][0]
    assert rec["interval_trend"] == "unknown"


def test_recurrence_grouped_by_subject():
    alerts = [_alert(NOW - 2 * DAY, "warn"), _alert(NOW - DAY, "offline"),
              _alert(NOW, "warn")]
    recs = chronic_facts([], alerts, now=NOW)["recurrences"]
    by = {r["subject"]: r for r in recs}
    assert by["warn"]["count_total"] == 2
    assert by["offline"]["count_total"] == 1
    # warn (2 this week) sorts before offline (1)
    assert recs[0]["subject"] == "warn"


# --------------------------------------------------------------------------- #
# drifts: significance-gated cross-window direction
# --------------------------------------------------------------------------- #
def _climb_snaps(means: list[float], *, step_s: float = DAY) -> list[dict]:
    start = NOW - (len(means) - 1) * step_s
    return [_snap(start + i * step_s, metrics={"temp": (m, "info")})
            for i, m in enumerate(means)]


def test_drift_rising_significant():
    facts = chronic_facts(_climb_snaps([50.0, 53.0, 56.0, 59.0, 62.0]), [], now=NOW)
    d = facts["drifts"][0]
    assert d["metric"] == "temp"
    assert d["direction"] == "rising"
    assert d["windows"] == 5
    assert d["first"] == 50.0 and d["last"] == 62.0
    assert d["change"] == 12.0
    assert d["r2"] >= 0.5
    assert d["span_days"] == 4.0


def test_drift_falling_significant():
    facts = chronic_facts(_climb_snaps([80.0, 76.0, 72.0, 68.0]), [], now=NOW)
    assert facts["drifts"][0]["direction"] == "falling"


def test_drift_weak_fit_no_direction():
    # noisy zig-zag: r2 well below 0.5 → NO entry, not a "rising" guess
    facts = chronic_facts(_climb_snaps([50.0, 62.0, 51.0, 63.0, 52.0]), [], now=NOW)
    assert facts["drifts"] == []


def test_drift_flat_series_no_direction():
    # a constant series has zero noise budget to size a change against —
    # no drift claim (std == 0 guard)
    flat = chronic_facts(_climb_snaps([50.0, 50.0, 50.0, 50.0]), [], now=NOW)
    assert flat["drifts"] == []


def test_drift_immaterial_change_no_direction():
    # strong fit (r2 ~ 1) but the fitted climb (0.03) is far below the
    # series' own noise (std ~ 0.47) — materiality gate must withhold it
    facts = chronic_facts(_climb_snaps([50.0, 51.0, 49.0, 50.03]), [], now=NOW)
    assert facts["drifts"] == []


def test_drift_needs_four_windows():
    facts = chronic_facts(_climb_snaps([50.0, 56.0, 62.0]), [], now=NOW)
    assert facts["drifts"] == []


def test_drift_missing_means_skipped():
    snaps = _climb_snaps([50.0, 53.0, 56.0, 59.0])
    snaps[1]["metrics"] = [{"key": "temp", "mean": None, "level": "info"}]
    facts = chronic_facts(snaps, [], now=NOW)
    # 3 usable points < 4 → no drift claim
    assert facts["drifts"] == []


# --------------------------------------------------------------------------- #
# recoveries: data self-evidence after an alert
# --------------------------------------------------------------------------- #
def test_recovery_metric_back_to_info():
    snaps = [
        _snap(NOW - 3 * DAY, metrics={"temp": (75.0, "warn")}, level="warn"),
        _snap(NOW - 2 * DAY, metrics={"temp": (74.0, "warn")}, level="warn"),
        _snap(NOW - 1 * DAY, metrics={"temp": (55.0, "info")}),
    ]
    alerts = [_alert(NOW - 3 * DAY, window_end=NOW - 3 * DAY)]
    rec = chronic_facts(snaps, alerts, now=NOW)["recoveries"][0]
    assert rec["recovered"] is True
    assert rec["recovery_windows"] == 2
    assert rec["recovery_s"] == 2 * DAY


def test_recovery_not_yet():
    snaps = [
        _snap(NOW - 2 * DAY, metrics={"temp": (75.0, "warn")}, level="warn"),
        _snap(NOW - 1 * DAY, metrics={"temp": (76.0, "warn")}, level="warn"),
    ]
    alerts = [_alert(NOW - 2 * DAY)]
    rec = chronic_facts(snaps, alerts, now=NOW)["recoveries"][0]
    assert rec["recovered"] is False
    assert rec["recovery_windows"] is None


def test_recovery_unknown_without_later_window():
    snaps = [_snap(NOW, metrics={"temp": (75.0, "warn")}, level="warn")]
    alerts = [_alert(NOW)]
    rec = chronic_facts(snaps, alerts, now=NOW)["recoveries"][0]
    assert rec["recovered"] is None


def test_recovery_offline_subject_needs_real_status():
    snaps = [
        _snap(NOW - 2 * DAY, status="offline"),
        _snap(NOW - DAY, status="insufficient"),   # no confident facts yet
        _snap(NOW, status="healthy"),
    ]
    alerts = [_alert(NOW - 2 * DAY, "offline")]
    rec = chronic_facts(snaps, alerts, now=NOW)["recoveries"][0]
    assert rec["recovered"] is True
    assert rec["recovery_windows"] == 2


def test_recovery_alert_before_all_windows_skipped():
    snaps = [_snap(NOW, metrics={"temp": (55.0, "info")})]
    alerts = [_alert(NOW - 30 * DAY)]
    assert chronic_facts(snaps, alerts, now=NOW)["recoveries"] == []


def test_recovery_requires_all_offenders_info():
    snaps = [
        _snap(NOW - 2 * DAY, metrics={"temp": (75.0, "warn"), "vib": (9.0, "critical")},
              level="critical"),
        _snap(NOW - DAY, metrics={"temp": (55.0, "info"), "vib": (9.0, "critical")},
              level="critical"),
    ]
    alerts = [_alert(NOW - 2 * DAY, "critical")]
    rec = chronic_facts(snaps, alerts, now=NOW)["recoveries"][0]
    assert rec["recovered"] is False  # vib still critical: no partial recovery


def test_recovery_newest_alert_first():
    snaps = [
        _snap(NOW - 4 * DAY, metrics={"temp": (75.0, "warn")}, level="warn"),
        _snap(NOW - 3 * DAY, metrics={"temp": (55.0, "info")}),
        _snap(NOW - 2 * DAY, metrics={"temp": (76.0, "warn")}, level="warn"),
        _snap(NOW - DAY, metrics={"temp": (54.0, "info")}),
    ]
    alerts = [_alert(NOW - 4 * DAY), _alert(NOW - 2 * DAY)]
    recs = chronic_facts(snaps, alerts, now=NOW)["recoveries"]
    assert recs[0]["alert_ts"] == NOW - 2 * DAY
    assert recs[1]["alert_ts"] == NOW - 4 * DAY


def test_span_days_from_window_ends():
    facts = chronic_facts(_climb_snaps([50.0, 51.0, 52.0, 53.0]), [], now=NOW)
    assert facts["span_days"] == 3.0
    assert facts["window_count"] == 4


def test_z_suffix_window_stamps_parse():
    # helpers accept ISO stamps with Z suffix too
    s = _snap(NOW)
    s["window_end"] = datetime.fromtimestamp(NOW, UTC).isoformat().replace("+00:00", "Z")
    facts = chronic_facts([s, _snap(NOW + DAY)], [], now=NOW + DAY)
    assert facts["span_days"] == 1.0
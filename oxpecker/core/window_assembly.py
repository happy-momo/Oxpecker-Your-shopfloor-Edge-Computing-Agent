"""Watermarked window assembly — one sample, exactly one analysis window.

The legacy scheduler asks every source for the FULL ``[now - window_s, now)``
window on every tick. For buffered connectors (MQTT / OPC UA) whose ``pull``
is a destructive drain, that is only correct when ``monitor_interval_s >=
window_s``: with ``interval < window_s`` the requested windows overlap, and
every overlapping sample is consumed by the FIRST pull that covers it — the
next window is silently short. A 60 s window polled every 30 s reads as a
permanent coverage of 0.5 no matter how healthy the device is.

Watermark mode fixes the accounting without touching any connector:

  * every tick pulls only ``[last_pull_end, now)`` — non-overlapping by
    construction, so a drain consumes each sample exactly once;
  * the pulled samples are appended to a per-asset bounded buffer;
  * the analysis window is ASSEMBLED from the buffer as ``[now - window_s,
    now)`` — full depth, no double-count, no gaps between pulls.

Consequences that are deliberate:

  * the drain interval and the analysis window are decoupled — any
    ``sample_freq_s`` vs ``monitor_interval_s`` vs ``window_s`` combination now
    produces the arithmetic coverage the data actually justifies;
  * a window whose pull failed keeps its buffered history (the failed span is
    simply absent — same visible outcome as legacy), and the watermark only
    advances on a successful pull, so a mid-pull crash loses nothing;
  * a window whose latest samples are missing reads honestly as PARTIAL —
    the trust vocabulary, not this module, owns how that is displayed.

The functions here are pure / deterministic (``WindowBuffer`` is a bounded
deque plus a watermark) so the assembly rules can be unit-tested without any
asyncio, connector or clock dependency.
"""

from __future__ import annotations

import datetime as _dt
from collections import deque
from typing import Any

Sample = dict[str, Any]


def compute_pull_bounds(last_pull_end: _dt.datetime | None,
                        now: _dt.datetime,
                        window_s: float,
                        *,
                        mode: str = "watermark") -> tuple[_dt.datetime, _dt.datetime]:
    """Return the (pull_start, pull_end) interval for this tick.

    * ``legacy`` — the full ``[now - window_s, now)`` window (old behavior).
    * ``watermark`` — since the last drain. ``last_pull_end`` is the max
      SAMPLE timestamp observed so far (the device clock domain), NOT the
      wall clock: buffered connectors stamp samples with SourceTimestamp /
      message time, which can lag the local clock by hundreds of ms — cutting
      the drain at the wall clock would permanently drop the one straddling
      sample at every tick boundary. Cutting at the observed-sample max makes
      the drain contiguous in the device clock domain instead. A watermark
      AHEAD of the wall clock (device clock running fast) drains
      ``[now, last_pull_end)`` rather than stalling. ``None``
      (first pull ever) anchors to the full window so the first snapshot
      still has depth instead of a sliver of "now".
    """
    if mode != "watermark":
        return now - _dt.timedelta(seconds=window_s), now
    if last_pull_end is None:
        return now - _dt.timedelta(seconds=window_s), now
    if last_pull_end > now:
        # device clock AHEAD of the local clock (OPC UA SourceTimestamp on a
        # device with a wrong wall clock): cutting at ``now`` would stall the
        # drain — start==now violates the connectors' positive-span contract
        # and the watermark cannot advance until the wall clock catches up
        # (an hour of empty windows for a +1 h skew). Drain the ahead-stamped
        # span ``[now, last_pull_end)`` instead: the accounting stays
        # contiguous in the device domain, the ahead-stamped samples land in
        # the buffer now and appear in analysis windows once the wall clock
        # reaches them (honest — no sample is silently dropped).
        return now, last_pull_end
    if last_pull_end == now:
        # same-instant rerun: nothing new to drain (zero span would violate
        # connector contracts)
        return now, now
    return last_pull_end, now


class WindowBuffer:
    """Bounded per-asset sample buffer feeding window assembly.

    Keeps samples for at most ``window_s + slack_s`` — one full analysis
    window plus drain slack — so long outages, restyled windows and clock
    adjustments cannot grow memory unboundedly. Pruning is lazy (on append)
    and timestamp-based, not count-based: what matters is window depth.
    """

    __slots__ = ("window_s", "slack_s", "_samples", "_last_pull_end")

    def __init__(self, window_s: float, slack_s: float = 120.0):
        self.window_s = float(window_s)
        self.slack_s = float(slack_s)
        # (parsed_ts, sample) pairs; deque gives O(1) left-pops while pruning
        self._samples: deque[tuple[_dt.datetime, Sample]] = deque()
        self._last_pull_end: _dt.datetime | None = None

    # ------------------------------------------------------------------ #
    @property
    def last_pull_end(self) -> _dt.datetime | None:
        """Drain watermark: max SAMPLE timestamp observed so far, or the wall
        clock of the first (empty) pull. Device-clock domain by design."""
        return self._last_pull_end

    def record_pull(self, pull_end: _dt.datetime) -> None:
        """Advance the watermark to an observed boundary (samples or wall)."""
        if self._last_pull_end is None or pull_end > self._last_pull_end:
            self._last_pull_end = pull_end

    @staticmethod
    def parse_ts(sample: Sample) -> _dt.datetime | None:
        raw = sample.get("ts")
        if not isinstance(raw, str) or not raw:
            return None
        try:
            ts = _dt.datetime.fromisoformat(raw)
        except ValueError:
            return None
        return ts if ts.tzinfo else ts.replace(tzinfo=_dt.UTC)

    def extend(self, samples: list[Sample], *, now: _dt.datetime,
               pull_end: _dt.datetime | None = None) -> int:
        """Buffer pulled samples; returns how many were actually kept.

        Samples with an unparseable/missing ``ts`` cannot be windowed and are
        dropped here (the analytics sanitizer would drop them anyway — this
        keeps the buffer honest). The drain watermark advances to the max
        observed SAMPLE timestamp (device clock), NOT the wall clock — a
        device clock lagging the local clock would otherwise lose the
        straddling sample at every drain boundary. An empty pull leaves the
        watermark untouched (the span is retried next tick); only a first-ever
        empty pull anchors to the wall clock so the drain is not stuck at the
        initial full-window anchor.
        """
        kept = 0
        max_ts: _dt.datetime | None = None
        for s in samples:
            ts = self.parse_ts(s)
            if ts is None:
                continue
            self._samples.append((ts, s))
            kept += 1
            if max_ts is None or ts > max_ts:
                max_ts = ts
        if max_ts is not None:
            self.record_pull(max_ts)
        elif pull_end is not None and self._last_pull_end is None:
            self.record_pull(pull_end)
        self._prune(now)
        return kept

    def _prune(self, now: _dt.datetime) -> None:
        horizon = now - _dt.timedelta(seconds=self.window_s + self.slack_s)
        while self._samples and self._samples[0][0] < horizon:
            self._samples.popleft()

    # ------------------------------------------------------------------ #
    def assemble(self, window_start: _dt.datetime,
                 window_end: _dt.datetime) -> list[Sample]:
        """Samples in ``[window_start, window_end)``, sorted by timestamp.

        The buffer is pruned to ``window_s + slack_s`` depth but assembly
        still clips to the exact requested window — slack never leaks into
        a snapshot. Duplicates (identical timestamps) are dropped: a repeated
        manual rerun must not double-count samples in one window.
        """
        selected: list[tuple[_dt.datetime, Sample]] = [
            (ts, s) for ts, s in self._samples
            if window_start <= ts < window_end
        ]
        selected.sort(key=lambda p: p[0])
        out: list[Sample] = []
        seen: set[_dt.datetime] = set()
        for ts, s in selected:
            if ts in seen:
                continue
            seen.add(ts)
            out.append(s)
        return out

    def depth_s(self, now: _dt.datetime) -> float:
        """Seconds of buffered history up to ``now`` (0 when empty)."""
        if not self._samples:
            return 0.0
        last_ts = self._samples[-1][0]
        return max(0.0, (min(now, last_ts) - self._samples[0][0]).total_seconds())

"""Data source abstraction.

A DataSource yields a batch of samples for one asset. Each sample is a dict of metric key -> numeric value attached to a timestamp.
The REST, MQTT, OPC UA and Modbus TCP adapters implement this contract
so the rest of the pipeline is transport-agnostic.
"""

from __future__ import annotations

import abc
import asyncio
from collections import deque
from collections.abc import AsyncIterator
from datetime import datetime, UTC
from typing import Any

from loguru import logger

from ..config.model import SourceSpec
from ..errors import OxError

Sample = dict[str, Any]  # {"ts": iso string, "<metric>": value, ...}

_MAX_BUFFERED_SAMPLES = 10_000


class DataSource(abc.ABC):
    kind: str = "base"

    def __init__(self, spec: SourceSpec):
        self.spec = spec
        self.asset_id = spec.asset_id

    @abc.abstractmethod
    async def pull(self, window_start: datetime, window_end: datetime) -> list[Sample]:
        """Return all samples in the semi-open window [window_start, window_end)."""

    async def aclose(self) -> None:  # pragma: no cover - default no-op
        pass


class PollingSource(DataSource):
    """Shared backbone for poll-style sources (OPC UA, Modbus).

    P3 (scale-out): both connectors used to hand-roll their own "background
    loop + bounded deque + pull drains the window" machinery — the OPC UA
    implementation was deadline-anchored while Modbus had NO background loop
    at all (every pull opened a fresh TCP client and returned a single row,
    so a 60 s window at 1 Hz sample_freq measured coverage 1/60 and the read
    gates rejected the asset as INSUFFICIENT: parameter-semantics collapse).

    This base class owns the whole pattern once:

    * ``_poll_loop`` — one background task per source instance (a coroutine,
      NOT a thread), started lazily on first pull, deadline-anchored cadence
      (sleep-until-next-deadline, so the average period is exact — a
      sleep-after-read loop drifts by the read latency and silently skips
      device updates), exponential backoff 1s→30s on failure.
    * ``_buffer`` — deque(maxlen=_MAX_BUFFERED_SAMPLES) of (dt, sample).
    * ``pull`` — validates the window, awaits first connect, drains
      [start, end) out of the buffer (older samples are dropped; newer ones
      retained for the next pull).

    Subclasses implement exactly two hooks:

    * ``_read_one_sample()`` — read all mapped points once, return one Sample
      (dict with "ts"). Called inside the poll loop; any exception triggers
      reconnect backoff. The timestamp SHOULD be wall-clock (read-completion
      time) for bus-style protocols without device clocks (Modbus), or the
      device SourceTimestamp where the protocol provides one (OPC UA).
    * ``_open_session()`` / ``_close_session()`` — connection lifecycle.
      ``_open_session`` returns an opaque client object; a failed open or a
      read exception means the session is closed and reopened with backoff.
      Sessions stay open ACROSS polls (long-lived connection).
    """

    def __init__(self, spec: SourceSpec):
        super().__init__(spec)
        self._poll_interval_s = float(spec.poll_interval_s)
        if not (0.1 <= self._poll_interval_s <= 3600):
            raise OxError("ingest_poll_interval", cls=type(self).__name__)
        # subclasses override this in their own __init__ validation blocks
        # (OPC UA / Modbus both range-check 1..30 s against their params)
        self._timeout_s: float = 10.0
        self._buffer: deque[tuple[datetime, Sample]] = deque(
            maxlen=_MAX_BUFFERED_SAMPLES)
        self._connected = asyncio.Event()
        self._consumer: asyncio.Task[None] | None = None
        self._closed = False

    # ---- subclass hooks ---------------------------------------------------

    async def _open_session(self) -> Any:
        """Open (or re-open) the transport session; returns a client object."""
        raise NotImplementedError

    async def _close_session(self, session: Any) -> None:
        """Close a session (best-effort; must not raise)."""

    async def _read_one_sample(self, session: Any) -> Sample:
        """Read all mapped points once; returns one Sample with an iso "ts"."""
        raise NotImplementedError

    def _connect_timeout_error(self) -> Exception:
        """Error raised when pull's first-connect wait expires.

        Subclasses that classify connection failures (Modbus) override this
        to surface their stable OxError code instead of the generic timeout.
        """
        return TimeoutError(f"{self._poll_kind} server connection timed out")

    # ---- shared machinery -------------------------------------------------

    @property
    def _poll_kind(self) -> str:
        return type(self).__name__

    async def _poll_loop(self) -> None:
        """Deadline-anchored background acquisition loop with backoff."""
        delay_s = 1.0
        while not self._closed:
            session = None
            try:
                session = await self._open_session()
                # Deadline-anchored cadence: sleep-until-the-next-deadline,
                # NOT sleep-after-read. A sleep-after-read loop has an
                # effective period of poll_interval_s + read latency; against
                # a device updating exactly every poll_interval_s that drift
                # accumulates and silently skips one device update per window.
                # Anchoring to fixed deadlines makes the average period
                # exact; residual jitter re-reads an update twice (deduped
                # downstream) instead of skipping one.
                next_at = asyncio.get_running_loop().time() + self._poll_interval_s
                while not self._closed:
                    sample = await self._read_one_sample(session)
                    self._buffer.append((
                        datetime.fromisoformat(sample["ts"]),
                        sample,
                    ))
                    self._connected.set()
                    delay_s = 1.0
                    now = asyncio.get_running_loop().time()
                    sleep_for = next_at - now
                    if sleep_for <= 0:
                        # fell behind (slow read / pause): resynchronize to
                        # the next full interval instead of bursting
                        next_at = now + self._poll_interval_s
                        sleep_for = self._poll_interval_s
                    await asyncio.sleep(sleep_for)
                    next_at += self._poll_interval_s
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning(
                    "{kind} connection or read failed for asset {asset}: {error}",
                    kind=self._poll_kind,
                    asset=self.asset_id,
                    error=type(exc).__name__,
                )
            finally:
                self._connected.clear()
                if session is not None:
                    try:
                        await self._close_session(session)
                    except Exception:  # noqa: BLE001 — close is best-effort
                        pass
            if not self._closed:
                await asyncio.sleep(delay_s)
                delay_s = min(delay_s * 2, 30.0)

    def _ensure_loop(self) -> None:
        if self._consumer is None and not self._closed:
            self._consumer = asyncio.create_task(self._poll_loop())

    async def pull(self, window_start: datetime, window_end: datetime) -> list[Sample]:
        if window_start.tzinfo is None or window_end.tzinfo is None:
            raise ValueError(f"{self._poll_kind} sample windows must include a timezone")
        if window_end <= window_start:
            raise ValueError(f"{self._poll_kind} sample window end must be after its start")
        if self._closed:
            raise RuntimeError(f"{self._poll_kind} source is closed")
        self._ensure_loop()
        try:
            await asyncio.wait_for(self._connected.wait(), timeout=self._timeout_s)
        except TimeoutError as exc:
            raise self._connect_timeout_error() from exc

        start = window_start.astimezone(UTC)
        end = window_end.astimezone(UTC)
        selected: list[tuple[datetime, Sample]] = []
        retained: deque[tuple[datetime, Sample]] = deque(
            maxlen=_MAX_BUFFERED_SAMPLES)
        for timestamp, sample in self._buffer:
            if timestamp < start:
                continue
            if timestamp < end:
                selected.append((timestamp, sample))
            else:
                retained.append((timestamp, sample))
        self._buffer = retained
        return [sample for _, sample in sorted(selected, key=lambda item: item[0])]

    async def aclose(self) -> None:
        self._closed = True
        self._connected.clear()
        if self._consumer is not None:
            self._consumer.cancel()
            await asyncio.gather(self._consumer, return_exceptions=True)
            self._consumer = None


class AsyncDataSource(abc.ABC):
    """Alternative streaming interface reserved for future adapters."""

    kind: str = "async"

    @abc.abstractmethod
    def stream(self) -> AsyncIterator[Sample]:  # pragma: no cover
        raise NotImplementedError

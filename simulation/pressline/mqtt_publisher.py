"""MQTT interface for the press-line simulator — a Sparkplug-B-style publisher.

Publishes the SAME PressLineModel physics to an external broker, one topic
per device::

    oxpecker/pressline/{asset_id}
    {"timestamp": <epoch_seconds_float>, "payload": {metric: value, ...,
                                                     "mode": n, "fault_code": n}}

The envelope exercises the Oxpecker MQTT connector's nested-decode path:
``timestamp_field="timestamp"`` (numeric epoch branch — the connector reads
numbers as SECONDS via ``datetime.fromtimestamp``, so the envelope carries
fractional epoch seconds, not milliseconds), ``response_path="payload"``;
field_map may be omitted (remaining keys auto-map).

A device injected with the ``network`` fault stops publishing (subscribers
see a natural stream outage). Reconnects back off 1s→30s, mirroring the
MqttSource discipline. The broker is external — for tests/demos the pure
Python amqtt broker works; production plants use mosquitto/EMQX.
"""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass, field
from urllib.parse import urlparse

import aiomqtt
from loguru import logger

from .model import DEVICES, PressLineModel

TOPIC_PREFIX = "oxpecker/pressline"


def topic_for(asset_id: str) -> str:
    return f"{TOPIC_PREFIX}/{asset_id}"


def build_payload(values: dict[str, float], mode: int, fault_code: int,
                  epoch_s: float | None = None) -> str:
    """One telemetry message (JSON text) — shared by publisher and tests.

    Fractional epoch seconds: truncating to whole seconds would stamp two
    publishes in the same wall second identically — real brokers timestamp
    with sub-second precision.
    """
    document = {
        "timestamp": epoch_s if epoch_s is not None else time.time(),
        "payload": {**values, "mode": mode, "fault_code": fault_code},
    }
    return json.dumps(document, ensure_ascii=False)


@dataclass
class PressLineMqttPublisher:
    """Per-device tick loops publishing to one broker connection."""

    model: PressLineModel
    broker_url: str = "mqtt://127.0.0.1:1883"
    qos: int = 0
    _tasks: list[asyncio.Task] = field(default_factory=list)
    _loop: asyncio.AbstractEventLoop | None = None
    _t0: float = 0.0
    _closed: bool = False
    _host: str = ""
    _port: int = 1883

    def _now(self) -> float:
        assert self._loop is not None, "publisher not started"
        return self._loop.time() - self._t0

    async def start(self) -> None:
        parsed = urlparse(self.broker_url)
        if parsed.scheme != "mqtt" or not parsed.hostname:
            raise ValueError(f"unsupported broker url: {self.broker_url}")
        self._host = parsed.hostname
        self._port = parsed.port or 1883
        self._loop = asyncio.get_running_loop()
        self._t0 = self._loop.time()
        self._tasks.append(asyncio.create_task(self._publish_loop()))

    async def stop(self) -> None:
        self._closed = True
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks = []

    async def _publish_loop(self) -> None:
        delay_s = 1.0
        while not self._closed:
            try:
                async with aiomqtt.Client(
                        hostname=self._host, port=self._port, timeout=10.0
                ) as client:
                    delay_s = 1.0
                    while not self._closed:
                        t = self._now()
                        for dev in DEVICES:
                            if self.model.silent(dev.asset_id):
                                continue
                            values = self.model.values(dev.asset_id, t)
                            payload = build_payload(
                                values,
                                self.model.mode(dev.asset_id, t),
                                self.model.fault_code(dev.asset_id, t))
                            await client.publish(
                                topic_for(dev.asset_id), payload, qos=self.qos)
                        # line cadence: the fastest device tick (1 s); slower
                        # devices (OP50 1.5 s) simply re-publish their current
                        # model value — the broker sees the same physics
                        await asyncio.sleep(1.0)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 — reconnect with backoff
                logger.warning(
                    "[pressline-mqtt] broker connection failed: {error}",
                    error=type(exc).__name__)
            if not self._closed:
                await asyncio.sleep(delay_s)
                delay_s = min(delay_s * 2, 30.0)
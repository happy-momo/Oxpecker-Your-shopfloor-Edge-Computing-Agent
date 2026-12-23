"""REST/historians interface for the press-line simulator.

An aiohttp web server that samples the SAME PressLineModel into per-device
bounded ring buffers (the historians shape: the agent PULLS a past window,
it does not subscribe). Endpoints::

    GET /api/assets                          -> {"data": [device, ...]}
    GET /api/assets/{asset_id}/samples?start=<iso>&end=<iso>
        -> {"data": [{"ts": iso, metric: value, ...}, ...]}   (envelope)

The envelope exercises the Oxpecker REST connector's ``response_path``
decode path (``response_path="data"``). Window filtering is [start, end);
missing/invalid window params answer 400, unknown assets 404. An optional
API key (constructor arg) enforces the ``X-API-Key`` header with 401 —
matching the connector's credential allowlist.

A device injected with the ``network`` fault stops appending: pulls return
empty windows and the agent's offline/stale state machine advances, exactly
like a dead PLC segment behind a live historian.
"""

from __future__ import annotations

import asyncio
import ssl
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, UTC
from typing import Any

from aiohttp import web

from .model import DEVICES, DEVICE_BY_ID, PressLineModel

_BUFFER_LEN = 7200          # ~2 h at the 1 s line tick


def _parse_ts(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


@dataclass
class PressLineRestServer:
    """Owns the aiohttp site and the per-device historian tick loops."""

    model: PressLineModel
    bind: str = "127.0.0.1"
    port: int = 8090
    api_key: str = ""
    # optional TLS termination at the simulator itself (PEM cert + key);
    # default (empty) keeps the plain-HTTP loopback behavior unchanged
    ssl_certfile: str = ""
    ssl_keyfile: str = ""
    _buffers: dict[str, deque[dict[str, Any]]] = field(default_factory=dict)
    _tasks: list[asyncio.Task] = field(default_factory=list)
    _runner: web.AppRunner | None = None
    _loop: asyncio.AbstractEventLoop | None = None
    _t0: float = 0.0

    @property
    def base_url(self) -> str:
        scheme = "https" if self.ssl_certfile else "http"
        return f"{scheme}://{self.bind}:{self.port}"

    def samples_url(self, asset_id: str) -> str:
        return f"{self.base_url}/api/assets/{asset_id}/samples"

    def _now(self) -> float:
        assert self._loop is not None, "server not started"
        return self._loop.time() - self._t0

    async def start(self) -> None:
        if bool(self.ssl_certfile) != bool(self.ssl_keyfile):
            raise ValueError("ssl_certfile and ssl_keyfile must be set together")
        self._loop = asyncio.get_running_loop()
        self._t0 = self._loop.time()
        for dev in DEVICES:
            self._buffers[dev.asset_id] = deque(maxlen=_BUFFER_LEN)
            self._tasks.append(asyncio.create_task(self._tick_device(dev)))
        app = web.Application()
        app.router.add_get("/api/assets", self._handle_assets)
        app.router.add_get("/api/assets/{asset_id}/samples", self._handle_samples)
        self._runner = web.AppRunner(app, access_log=None)
        await self._runner.setup()
        ssl_context: ssl.SSLContext | None = None
        if self.ssl_certfile and self.ssl_keyfile:
            ssl_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ssl_context.load_cert_chain(self.ssl_certfile, self.ssl_keyfile)
        site = web.TCPSite(self._runner, self.bind, self.port,
                           ssl_context=ssl_context)
        await site.start()

    async def stop(self) -> None:
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks = []
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None

    async def _tick_device(self, dev) -> None:
        buf = self._buffers[dev.asset_id]
        while True:
            if not self.model.silent(dev.asset_id):
                t = self._now()
                row = {"ts": datetime.now(UTC).isoformat(),
                       **self.model.values(dev.asset_id, t)}
                buf.append(row)
            await asyncio.sleep(dev.tick_s)

    # ---- HTTP handlers -----------------------------------------------------

    def _authorized(self, request: web.Request) -> bool:
        return not self.api_key or request.headers.get("X-API-Key") == self.api_key

    async def _handle_assets(self, request: web.Request) -> web.Response:
        if not self._authorized(request):
            return web.json_response({"error": "invalid API key"}, status=401)
        return web.json_response({"data": [
            {"asset_id": dev.asset_id, "name": dev.display_name,
             "tick_s": dev.tick_s,
             "metrics": [m.key for m in dev.metrics]}
            for dev in DEVICES
        ]})

    async def _handle_samples(self, request: web.Request) -> web.Response:
        if not self._authorized(request):
            return web.json_response({"error": "invalid API key"}, status=401)
        asset_id = request.match_info["asset_id"]
        if asset_id not in DEVICE_BY_ID:
            return web.json_response(
                {"error": f"unknown asset: {asset_id}"}, status=404)
        start_raw = request.query.get("start", "")
        end_raw = request.query.get("end", "")
        try:
            start, end = _parse_ts(start_raw), _parse_ts(end_raw)
        except ValueError:
            return web.json_response(
                {"error": "start/end must be ISO-8601 timestamps"}, status=400)
        if end <= start:
            return web.json_response(
                {"error": "end must be after start"}, status=400)
        rows = [row for row in self._buffers[asset_id]
                if start <= _parse_ts(row["ts"]) < end]
        return web.json_response({"data": rows})
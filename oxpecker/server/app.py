"""FastAPI application for the Oxpecker HMI.

Assembles the same services the CLI drives, starts the Supervisor as a background
asyncio task, hosts the built Vue SPA, and exposes REST + SSE.

Lifecycle (lifespan):
  * on startup: build AppState, start the supervisor (gateway + sources), and run a
    scheduler loop task that periodically pulls a fresh window per asset.
  * on shutdown: cancel the loop, stop the supervisor, close the bus.

The scheduler loop is the web-mode equivalent of ``cli._cmd_serve`` — it is the only
thing here that writes new facts; every REST endpoint reads or triggers deterministically.
"""

from __future__ import annotations

import asyncio
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import mimetypes

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from ..errors import _MSG
from .schemas import envelope

# On Windows (and some minimal conda-forge Python builds) the platform MIME
# registry maps ".js" (and other frontend asset types) to text/plain. Starlette's
# StaticFiles then serves the built SPA's ES modules with Content-Type:
# text/plain and the browser refuses them ("Failed to load module script ...
# MIME type text/plain"). Force the correct types here — unconditionally, since
# the platform default is wrong, not merely missing. Note: the registry is
# process-global and never re-initialized in a normally-running uvicorn process.
_WEB_MIME: dict[str, str] = {
    ".js": "application/javascript",
    ".mjs": "text/javascript",
    ".cjs": "application/javascript",
    ".css": "text/css",
    ".json": "application/json",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
    ".ttf": "font/ttf",
    ".otf": "font/otf",
    ".wasm": "application/wasm",
    ".map": "application/json",
    ".txt": "text/plain",
}
for _ext, _mime in _WEB_MIME.items():
    mimetypes.add_type(_mime, _ext)
del _ext, _mime

from .alerts import publish_alert
from .deps import AppState, build_state
from .router_actions import router as actions_router
from .router_assets import router as assets_router
from .router_overview import router as overview_router
from .router_reports import router as reports_router
from .router_runlog import router as runlog_router
from .router_stats import router as stats_router
from .security import load_or_create_secret, token_for, token_status, PinRateLimiter

def _resolve_hmi_dist() -> Path:
    """Locate the built HMI bundle.

    Resolution order:
    1. ``OXPECKER_HMI_DIST`` env override — the documented escape hatch for
       container installs where the bundle lives outside site-packages
       (the Docker image sets it to /app/hmi/dist).
    2. Repo checkout layout: <repo>/hmi/dist (three parents above this file).
    3. Editable/pip install: package-relative sibling, e.g. an editable
       install rooted at <repo>/oxpecker keeps the same parent chain, while a
       non-editable install puts ``hmi/dist`` next to the ``oxpecker``
       package directory (Dockerfile COPYs it to /app/hmi/dist with the
       package at /app/oxpecker).
    """
    env = os.environ.get("OXPECKER_HMI_DIST")
    if env:
        candidate = Path(env)
        if candidate.exists():
            return candidate
    here = Path(__file__).resolve().parent
    for candidate in (here.parent.parent, here.parent):
        dist = candidate / "hmi" / "dist"
        if (dist / "index.html").exists():
            return dist
    return here.parent.parent / "hmi" / "dist"


_DIST = _resolve_hmi_dist()

# Module-level so FastAPI can resolve the annotation under
# `from __future__ import annotations` (a class defined inside create_app is
# only visible as a string name and the body param silently becomes required
# query arg → 422 on every PIN exchange).
from pydantic import BaseModel


class PinIn(BaseModel):
    pin: str


class ChangePinIn(BaseModel):
    current_pin: str
    new_pin: str


# Minimum length enforced when SETTING a new PIN at runtime. Legacy short PINs
# in existing configs keep working (an upgrade must not lock out a live plant),
# but rotation is the documented path to a credential worth the name.
NEW_PIN_MIN_LEN = 8


async def _scheduler_loop(state: AppState) -> None:
    """Periodically run one analysis window per asset, broadcast + alert.

    Mirrors cli._cmd_serve but bus-aware: each fresh window is announced on the
    event bus (so Monitor pages update live) and fed through alert derivation
    (so alerts fire only on real state transitions).

    P2: asset runs are sharded in parallel via supervisor.run_tick (asyncio
    gather over max_shard_size assets); bus publish + alert derivation happen
    in the on_snapshot callback, which run_tick awaits AFTER each asset's
    snapshot exists — ordering per asset is unchanged, only wall-clock time
    stops scaling linearly with the fleet. Cron jobs stay fire-and-forget
    background tasks (P0).
    """
    from ..core.bus import make_snapshot_event
    import datetime as _dt

    async def _deliver(asset, snap):
        # A snapshot with an "error" note is still a fact (e.g. an
        # OFFLINE verdict after repeated pull failures) — it must be
        # broadcast and fed to alert derivation, not skipped, or a
        # disconnected asset would never raise an alert.
        try:
            await state.bus.publish(
                "snapshot", asset.asset_id,
                payload=make_snapshot_event(asset.asset_id, snap),
            )
        except Exception:  # noqa: BLE001
            pass
        await publish_alert(state, asset.asset_id, snap)

    while True:
        state.heartbeat()  # scheduler liveness for /api/health
        await state.supervisor.run_tick(on_snapshot=_deliver)
        # cron-scheduled deep report / learn / eval fire here, at most once per
        # matching minute-slot, as fire-and-forget background tasks (P0)
        for asset in state.config.assets:
            if not asset.enabled:
                continue
            try:
                await state.supervisor.run_due_jobs(
                    asset, _dt.datetime.now(_dt.UTC))
            except Exception:  # noqa: BLE001
                pass
        # W2: self-checks + disk-budget sweep (internally rate-limited; never
        # raises — a broken watcher must not take down machine monitoring)
        await state.self_monitor.maybe_check()
        await asyncio.sleep(state.config.monitor_interval_s)


def create_app(config_path: str | Path, gateway: Any | None = None,
               demo: bool | None = None) -> FastAPI:
    # demo must be applied before build_state: the MockGateway-vs-LLMGateway
    # choice happens inside the service graph, so flipping config.demo afterwards
    # would leave a real gateway wired while claiming to be a demo run.
    state = build_state(config_path, gateway=gateway, demo=demo)
    # Persist the HMAC secret next to the workspace so issued tokens survive a
    # restart — an ephemeral secret silently invalidates every open session and
    # leaves already-authenticated clients in an endless 401 retry loop.
    secret = load_or_create_secret(Path(state.config.workspace) / ".hmi_secret")
    state.auth_secret = secret
    pin = state.config.hmi_pin
    pin_enabled = pin not in ("", "none", None)
    # brute-force guard for the PIN exchange (a shared 4-6 digit PIN on 0.0.0.0
    # is otherwise guessable without bound)
    pin_limiter = PinRateLimiter()
    # expose on state so /api/version can carry the brute-force observability
    # counters (an operator should SEE the attempts, not just suffer lockouts)
    state.pin_limiter = pin_limiter
    # auth middleware + SSE liveness read state.auth_pin/auth_gen (initialized
    # in AppState) so runtime PIN rotation takes effect without a restart.

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        await state.start()
        # Journal recovery: tasks left `running` by a previous process get an
        # honest terminal failed event on the bus BEFORE the scheduler starts
        # (so replay subscribers see the closure, not a phantom in-flight task).
        from .router_actions import recover_pending_tasks
        await recover_pending_tasks(state)
        # Demo mode: seed a rich workspace (snapshots/reports/alerts/audit) so
        # every page has data on first load, before the scheduler starts writing.
        if state.config.demo:
            from .demo import seed_demo_workspace
            await seed_demo_workspace(state)
        loop_task = asyncio.create_task(_scheduler_loop(state))
        try:
            yield
        finally:
            loop_task.cancel()
            try:
                await loop_task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
            await state.stop()

    app = FastAPI(title="Oxpecker HMI", lifespan=lifespan)
    app.state.edge = state

    # Optional Host-header allowlist ([] = disabled; the LAN is the boundary).
    if state.config.trusted_hosts:
        from starlette.middleware.trustedhost import TrustedHostMiddleware
        app.add_middleware(TrustedHostMiddleware,
                           allowed_hosts=state.config.trusted_hosts)

    # --- optional shared PIN gate ---------------------------------------
    def check_auth(auth_value: str | None) -> JSONResponse | None:
        """Return an error response if the request lacks a valid token, else None.

        stale (rotated generation, signature still valid) → 403: the SPA only
        re-PINs on 401, so a tab that raced a rotation surfaces a readable
        error instead of hijacking the shell. invalid → 401 (re-PIN flow).
        """
        if not pin_enabled:
            return None
        status = token_status(auth_value or "", secret, gen=state.auth_gen)
        if status == "ok":
            return None
        if status == "stale":
            return envelope(False, error=_MSG["http_session_revoked"],
                            status=403, code="http_session_revoked")
        return envelope(False, error=_MSG["http_unauthorized"],
                        status=401, code="http_unauthorized")

    if pin_enabled:
        # Middleware (not per-route Depends) so every current and future /api and
        # /stream endpoint is covered without each router remembering to opt in.
        # Exempt: the PIN exchange itself, health/version probes, and anything
        # outside the API/SSE surface (the SPA + /dist assets). `?token=` is only
        # accepted on GET/SSE because EventSource cannot send an Authorization
        # header — a query token in a URL leaks (logs, history) and must never be
        # replayable against state-changing POSTs.
        _EXEMPT_PATHS = {"/api/health", "/api/version"}

        @app.middleware("http")
        async def pin_gate(request: Request, call_next):
            p = request.url.path
            protected = p.startswith("/api") or p.startswith("/stream")
            exempt = (not protected
                      or p.startswith("/api/auth/pin")
                      or p in _EXEMPT_PATHS)
            if not exempt:
                auth = request.headers.get("authorization", "")
                token = auth[7:] if auth.lower().startswith("bearer ") else ""
                if not token and request.method in ("GET", "HEAD"):
                    token = request.query_params.get("token", "")
                resp = check_auth(token)
                if resp is not None:
                    return resp
            return await call_next(request)
    else:
        # No PIN: the LAN is the boundary, but even so the unauthenticated
        # surface must stay read-only + locally safe. Three policies:
        #
        # 1. CONFIGURATION: device/connector CRUD and credential endpoints can
        #    expose topology and bind existing vault credentials to an outbound
        #    destination — unavailable without a PIN, period.
        # 2. STATE-CHANGING WRITES without a PIN are refused for REMOTE
        #    callers: the write surface includes threshold PATCH (equipment
        #    behavior), fleet ack-all, feedback (poisons learning) and LLM
        #    spend (report/learn/ask). Read-only monitoring stays open so an
        #    operator's dashboard works out of the box. Loopback (the host
        #    itself, e.g. a local reverse proxy) keeps full access.
        # 3. NETWORK SCANS (connectors/scan|suggest) probe the plant network —
        #    loopback-only, same rationale as configuration.
        @app.middleware("http")
        async def configuration_pin_required(request: Request, call_next):
            path = request.url.path
            method = request.method
            protected_config = (
                path in {"/api/configuration", "/api/connectors/test"}
                or path.startswith("/api/connector-credentials/")
                # v0.11: notification channels bind vault secrets to an outbound
                # destination — same class as connector configuration, no PIN →
                # no access, not even reads (channel list exposes topology).
                or path == "/api/notifications"
                or path.startswith("/api/notifications/")
                # W3: the knowledge bundle IS the product's accumulated asset
                # (operator notes, learned maintenance knowledge) — same class
                # as per-asset backup.json: no PIN → no export, not even reads.
                or path == "/api/workspace/knowledge.json"
                or (path == "/api/assets" and method == "POST")
                or (
                    path.startswith("/api/assets/")
                    and (path.endswith("/configuration") or path.endswith("/backup.json"))
                )
            )
            protected_scan = (
                path.startswith("/api/connectors/")
                and path.rstrip("/").endswith(("scan", "suggest"))
                and method == "POST"
            )
            protected_write = (
                not protected_config
                and not protected_scan
                and path.startswith("/api")
                and method in {"POST", "PUT", "DELETE", "PATCH"}
            )
            if not (protected_config or protected_scan or protected_write):
                return await call_next(request)
            # Configuration CRUD is refused without a PIN for EVERYONE — it can
            # expose connector topology and rebind vault credentials to a new
            # outbound destination, so there is no loopback exception (the
            # original contract: no PIN → no device configuration, period).
            if protected_config:
                return envelope(
                    False,
                    error=_MSG["http_pin_required_configuration"],
                    status=403, code="http_pin_required_configuration",
                )
            # Scans and state-changing writes keep one narrow exemption:
            # loopback callers on a LOOPBACK-BOUND server (local CLI
            # tooling). On a non-loopback bind a loopback source address
            # proves nothing — a co-located reverse proxy presents exactly
            # that face for remote callers, which is the topology the docs
            # recommend, so no-PIN deployments behind a proxy MUST set
            # hmi_pin. `test` client sends no real client host — treated
            # as loopback so the suite exercises the business logic.
            bind_loopback = (state.config.hmi_host or "").lower() in {
                "127.0.0.1", "localhost", "::1"}
            allow_open = os.environ.get("OXPECKER_ALLOW_OPEN_HMI") == "1"
            client = request.client.host if request.client else "127.0.0.1"
            is_local = client in {"127.0.0.1", "::1", "testclient", "localhost"}
            trusted_caller = (
                allow_open
                or (is_local and (bind_loopback or bool(state.config.demo)))
            )
            if trusted_caller:
                return await call_next(request)
            if protected_scan:
                return envelope(
                    False,
                    error=_MSG["http_pin_required_scan"],
                    status=403, code="http_pin_required_scan",
                )
            return envelope(
                False,
                error=_MSG["http_pin_required_write"],
                status=403, code="http_pin_required_write",
            )

    app.include_router(assets_router)
    app.include_router(reports_router)
    app.include_router(runlog_router)
    app.include_router(overview_router)
    app.include_router(actions_router)
    app.include_router(stats_router)
    from .router_configuration import router as configuration_router
    app.include_router(configuration_router)
    from .router_notifications import router as notifications_router
    app.include_router(notifications_router)
    from .router_discovery import router as discovery_router
    app.include_router(discovery_router)
    from .router_metrics import router as metrics_router
    app.include_router(metrics_router)

    if state.config.demo and not pin_enabled:
        # Demo mode ships with hmi_pin="none" — every write endpoint would be
        # open to the LAN. Browsers always send Origin on cross-site writes, so
        # refusing state-changing requests that carry a foreign Origin blocks
        # other web pages from driving the demo (the classic CSRF surface).
        # Same-origin SPA fetches and non-browser clients without Origin pass.
        _WRITE_METHODS = {"POST", "PUT", "DELETE", "PATCH"}

        @app.middleware("http")
        async def demo_origin_gate(request: Request, call_next):
            if request.method in _WRITE_METHODS:
                origin = request.headers.get("origin")
                if origin:
                    host = request.headers.get("host", "")
                    try:
                        from urllib.parse import urlparse
                        o = urlparse(origin)
                        origin_host = o.netloc
                    except ValueError:
                        origin_host = origin
                    if origin_host and origin_host != host:
                        return envelope(
                            False,
                            error=_MSG["http_demo_cross_origin"],
                            status=403, code="http_demo_cross_origin")
            return await call_next(request)

    # --- PIN exchange ---------------------------------------------------
    @app.post("/api/auth/pin")
    async def pin_login(body: PinIn) -> Any:
        if not pin_enabled:
            return JSONResponse({"ok": True, "data": {"enabled": False,
                                                      "token": ""}})
        # brute-force guard: refuse exchanges while locked out, count failures
        remaining = pin_limiter.locked()
        if remaining > 0:
            return envelope(
                False,
                error=f"too many attempts; retry in {int(remaining) + 1}s",
                status=429, code="http_rate_limited")
        if body.pin == state.auth_pin:
            pin_limiter.record_success()
            return JSONResponse({
                "ok": True,
                "data": {"enabled": True,
                         "token": token_for(secret, gen=state.auth_gen)},
            })
        pin_limiter.record_failure()
        return envelope(False, error=_MSG["http_bad_pin"],
                        status=401, code="http_bad_pin")

    # --- credential rotation + session revocation --------------------------
    # Single-user model: rotating the PIN (or logging out) bumps auth_gen,
    # which invalidates EVERY issued token — the rotation caller alone gets a
    # fresh-generation token so their own session survives the change.
    @app.post("/api/auth/change-pin")
    async def change_pin(body: ChangePinIn, request: Request) -> Any:
        if not pin_enabled:
            return envelope(False, error=_MSG["auth_pin_disabled"],
                            status=400, code="auth_pin_disabled")
        remaining = pin_limiter.locked()
        if remaining > 0:
            return envelope(
                False,
                error=f"too many attempts; retry in {int(remaining) + 1}s",
                status=429, code="http_rate_limited")
        if body.current_pin != state.auth_pin:
            pin_limiter.record_failure()
            return envelope(False, error=_MSG["auth_current_pin_wrong"],
                            status=401, code="auth_current_pin_wrong")
        new_pin = body.new_pin.strip()
        if len(new_pin) < NEW_PIN_MIN_LEN:
            return envelope(False, error=_MSG["auth_new_pin_weak"],
                            status=400, code="auth_new_pin_weak")
        if new_pin == state.auth_pin:
            return envelope(False, error=_MSG["auth_new_pin_same"],
                            status=400, code="auth_new_pin_same")
        # persist first: a failed write must leave the live credential intact
        from .router_configuration import _read_raw, _write_raw
        async with state.configuration_lock:
            try:
                raw = _read_raw(state)
                raw["hmi_pin"] = new_pin
                _write_raw(state, raw)
            except RuntimeError as exc:
                return envelope(False, error=str(exc),
                                status=409, code="auth_config_unavailable")
            state.auth_pin = new_pin
            state.config.hmi_pin = new_pin
            state.auth_gen += 1
        pin_limiter.record_success()
        return JSONResponse({
            "ok": True,
            "data": {"token": token_for(secret, gen=state.auth_gen)},
        })

    @app.post("/api/auth/logout")
    async def logout() -> Any:
        # bump even when the gate is disabled: harmless, and keeps semantics
        # uniform for clients that always call logout on sign-out
        state.auth_gen += 1
        return JSONResponse({"ok": True, "data": {"revoked": True}})

    # --- static SPA (only when built) -----------------------------------
    dist = _DIST
    if dist.exists():
        app.mount("/dist", StaticFiles(directory=dist, html=True), name="dist")

        # SPA deep-link fallback: a history-mode route like /dist/monitor/press_op20
        # matches no file on disk (StaticFiles html=True only maps physical
        # <dir>/index.html), so extension-less /dist/* misses are rewritten to the
        # app shell and the router takes over. Real asset misses still 404.
        @app.exception_handler(404)
        async def spa_fallback(request: Request, exc: Any) -> Any:
            if request.url.path.startswith("/dist/") and \
                    "." not in Path(request.url.path).name:
                return FileResponse(dist / "index.html",
                                    headers={"Cache-Control": "no-cache"})
            return envelope(False, error=_MSG["http_not_found"],
                            status=404, code="http_not_found")

        @app.get("/")
        async def root() -> Response:
            # Never cache index.html: its chunk hashes change on every rebuild, and
            # a stale cache referencing deleted chunks cascades into 404s for every
            # lazy-loaded route. The hashed assets themselves keep long caching.
            return FileResponse(dist / "index.html",
                                headers={"Cache-Control": "no-cache"})
    else:
        @app.get("/", response_class=HTMLResponse)
        async def root() -> Response:
            # Frontend not built: serve a self-contained guidance page instead
            # of a bare JSON hint — a first-time user opening :8000 in a browser
            # should see what to do next, not a payload. The API is fully
            # usable either way (/docs).
            return HTMLResponse(
                "<!doctype html><html><head><meta charset='utf-8'>"
                "<meta name='viewport' content='width=device-width,initial-scale=1'>"
                "<title>Oxpecker — HMI not built</title><style>"
                "body{font-family:system-ui,sans-serif;max-width:44rem;margin:4rem auto;"
                "padding:0 1rem;line-height:1.6;color:#1a2332}"
                "code,pre{background:#f2f4f8;border-radius:6px}"
                "code{padding:.1rem .35rem}pre{padding:.8rem 1rem;overflow-x:auto}"
                "h1{font-size:1.4rem}a{color:#0b6bcb}"
                "</style></head><body>"
                "<h1>Oxpecker backend is running — the browser HMI is not built yet</h1>"
                "<p>The REST API and interactive docs are available now: "
                "<a href='/docs'>/docs</a> · <a href='/api/health'>/api/health</a></p>"
                "<p>To get the browser UI, either build it once (needs Node.js):</p>"
                "<pre>cd hmi &amp;&amp; npm ci &amp;&amp; npm run build</pre>"
                "<p>then restart this server — or use the published Docker image, "
                "which bundles the built HMI:</p>"
                "<pre>docker run -d -p 8000:8000 "
                "-v ./config.json:/app/config.json -v ./data:/data "
                "ghcr.io/happy-momo/oxpecker:latest</pre>"
                f"<p>Expected bundle location: <code>{dist}</code></p>"
                "</body></html>",
                headers={"Cache-Control": "no-cache"},
            )

    return app


# uvicorn target: build the app lazily using an env-var config path.
def app_factory() -> FastAPI:
    cfg = os.environ.get("OXPECKER_CONFIG", "config.sample.json")
    return create_app(cfg)


app = app_factory  # exposes an object for `uvicorn oxpecker.server:app`
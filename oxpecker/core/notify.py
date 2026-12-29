"""Outbound alert notifications — generic JSON webhook channels (v0.11).

The product's first purchase motivation is "know about a machine fault in
time"; until now alerts only reached an OPEN browser (SSE). This dispatcher
pushes every new alert to the configured webhook destinations (DingTalk /
WeCom / mail gateways via a user-supplied POST template), on BOTH the web
loop and headless serve — the night shift with no HMI open still gets pushed.

Design contract:
  * Fire-and-forget: dispatch never blocks or breaks the alert pipeline
    (same discipline as publish_alert's bus broadcast).
  * Honest failure: retries are bounded (2 retries, 2s/8s backoff); a final
    failure lands in the runlog (kind="notify") — never silently dropped.
  * Secrets stay in the CredentialVault: the config JSON only carries
    ``secret_ref``; the URL (which may embed a DingTalk access_token) and
    auth headers are read from the vault at send time.
  * Template values are JSON-escaped before substitution so operator-facing
    free text (headline/reason) can never break out of the JSON body.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from datetime import datetime, UTC
from typing import Any, Callable

import httpx
from loguru import logger

from ..config.model import NotificationChannelSpec
from .runlog import log_run_event

# placeholder whitelist — anything else in a template is a configuration
# error caught at save/load time, not a KeyError at 03:00.
PLACEHOLDERS = frozenset({
    "asset_id", "asset_name", "subject", "level", "headline", "reason",
    "window_end", "ts_iso", "hmi_url",
})
_PLACEHOLDER_RE = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")

# Built-in default body: a plain text-message shape WeCom group robots accept
# as-is; the fixed "Oxpecker" keyword also satisfies DingTalk's keyword-based
# security mode. Other destinations override via channel.template.
DEFAULT_TEMPLATE = (
    '{"msgtype":"text","text":{"content":'
    '"[Oxpecker {level}] {asset_name}({asset_id}) {headline} @{ts_iso}"}}'
)

_SUBJECTS = ("warn", "critical", "offline", "stale")
_RETRY_DELAYS_S = (2.0, 8.0)

# Reserved pseudo-asset for agent-self alerts (core.selfmon). Machine-scoped
# channels must not receive them by default — an agent incident is not a
# machine fault — but an explicitly "self"-scoped channel opts in.
_SYSTEM_ASSET_ID = "_system"


def validate_template(template: str) -> None:
    """Raise OxError on an oversized template or an unknown placeholder."""
    from ..errors import OxError
    if len(template) > 8192:
        raise OxError("notify_template_size")
    for name in _PLACEHOLDER_RE.findall(template):
        if name not in PLACEHOLDERS:
            raise OxError("notify_template_placeholder", name=name)


def render_body(channel: NotificationChannelSpec, alert: dict[str, Any],
                asset_name: str = "", hmi_url: str = "") -> str:
    """Render the channel's JSON body for one alert record.

    Values are substituted JSON-escaped (quotes/backslashes/newlines) so a
    headline containing ``"`` can never break the body structure. The result
    is parsed once to guarantee valid JSON before it goes on the wire.
    """
    from ..errors import OxError
    template = channel.template or DEFAULT_TEMPLATE
    ts = alert.get("ts")
    try:
        ts_iso = datetime.fromtimestamp(float(ts), UTC).isoformat(timespec="seconds")
    except (TypeError, ValueError, OSError):
        ts_iso = ""
    values = {
        "asset_id": str(alert.get("asset_id", "")),
        "asset_name": asset_name or str(alert.get("asset_id", "")),
        "subject": str(alert.get("subject", "")),
        "level": str(alert.get("subject") or alert.get("overall_level", "")),
        "headline": str(alert.get("headline", "")),
        "reason": str(alert.get("reason", "")),
        "window_end": str(alert.get("window_end", "")),
        "ts_iso": ts_iso,
        "hmi_url": hmi_url,
    }

    def _sub(m: re.Match[str]) -> str:
        # json.dumps yields the quoted form; strip the quotes to embed the
        # ESCAPED value inside the template's own string literals.
        return json.dumps(values.get(m.group(1), ""), ensure_ascii=False)[1:-1]

    body = _PLACEHOLDER_RE.sub(_sub, template)
    try:
        json.loads(body)
    except json.JSONDecodeError as exc:
        raise OxError("notify_template_json") from exc
    return body


def channel_matches(channel: NotificationChannelSpec, alert: dict[str, Any]) -> bool:
    """Routing: enabled + asset scope + subject scope + minimum level.

    offline/stale data faults pass BOTH min levels (a dead connection is
    always worth a push); an explicit ``subjects`` list narrows everything.
    """
    if not channel.enabled:
        return False
    asset_id = str(alert.get("asset_id", ""))
    if asset_id == _SYSTEM_ASSET_ID:
        # self alerts (subject "self") route ONLY to channels that explicitly
        # scope the system pseudo-asset or the "self" subject — an agent
        # incident must not spam machine-fault channels by default. The
        # subject check below still enforces the subjects list when present.
        if channel.assets and _SYSTEM_ASSET_ID not in channel.assets:
            return False
        if not channel.assets and "self" not in channel.subjects:
            return False
        # opted in — the machine min_level ladder below knows nothing about
        # the "self" subject; severity lives in overall_level instead.
        if channel.subjects:
            return "self" in channel.subjects
        level = str(alert.get("overall_level", "critical"))
        return level == "critical" or channel.min_level == "warn"
    elif channel.assets and asset_id not in channel.assets:
        return False
    subject = str(alert.get("subject", ""))
    if channel.subjects:
        return subject in channel.subjects
    if subject in ("offline", "stale"):
        return True
    if channel.min_level == "warn":
        return subject in ("warn", "critical")
    return subject == "critical"


class NotificationDispatcher:
    """Deliver alerts to webhook channels; audit every outcome.

    ``vault_get`` is CredentialVault.get (duck-typed for tests). The channel
    list is read from ``config`` on EVERY dispatch so HMI edits take effect
    without a restart.
    """

    def __init__(self, config: Any, store: Any,
                 vault_get: Callable[[str], dict[str, str]]):
        self.config = config
        self.store = store
        self._vault_get = vault_get
        # (channel_id, dedup_key) -> last successful send (monotonic-ish wall time)
        self._last_sent: dict[tuple[str, str], float] = {}
        self._tasks: set[asyncio.Task] = set()

    # ------------------------------------------------------------------ #
    # public entry points
    # ------------------------------------------------------------------ #
    def dispatch(self, alert: dict[str, Any]) -> None:
        """Fire-and-forget delivery from the alert pipeline (never raises)."""
        channels = [c for c in getattr(self.config, "notification_channels", [])
                    if channel_matches(c, alert)]
        if not channels:
            return
        try:
            task = asyncio.get_running_loop().create_task(self._dispatch(alert, channels))
        except RuntimeError:
            return  # no loop (sync context) — the ledger still holds the alert
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def send_test(self, channel: NotificationChannelSpec) -> dict[str, Any]:
        """One immediate sample delivery for the HMI 测试发送 button.

        Synchronous (the operator is waiting); bypasses cooldown/routing but
        uses the exact same render + retry + audit path as a real alert.
        """
        sample = {
            "asset_id": (channel.assets[0] if channel.assets
                         else (self.config.assets[0].asset_id
                               if self.config.assets else "sample")),
            "subject": "critical", "overall_level": "critical",
            "headline": "[TEST] Oxpecker 告警通知测试 / notification test",
            "reason": "manual test from the HMI", "window_end": "",
            "ts": time.time(), "dedup_key": f"test:{channel.id}",
        }
        return await self._send_one(channel, sample)

    # ------------------------------------------------------------------ #
    # internals
    # ------------------------------------------------------------------ #
    async def _dispatch(self, alert: dict[str, Any],
                        channels: list[NotificationChannelSpec]) -> None:
        for channel in channels:
            try:
                key = (channel.id, str(alert.get("dedup_key", "")))
                last = self._last_sent.get(key)
                if last is not None and time.time() - last < channel.cooldown_s:
                    continue  # channel-level suppression on top of ledger dedup
                result = await self._send_one(channel, alert)
                if result["ok"]:
                    self._last_sent[key] = time.time()
            except Exception as exc:  # noqa: BLE001 — one channel must not kill the rest
                logger.warning("notify channel {c} failed: {e}", c=channel.id, e=exc)

    async def _send_one(self, channel: NotificationChannelSpec,
                        alert: dict[str, Any]) -> dict[str, Any]:
        from ..errors import OxError
        asset_id = str(alert.get("asset_id", ""))
        asset = self.config.asset(asset_id)
        hmi_url = f"http://{self.config.hmi_host}:{self.config.hmi_port}"
        try:
            secret = self._vault_get(channel.secret_ref) if channel.secret_ref else {}
        except (KeyError, RuntimeError, ValueError) as exc:
            self._audit(asset_id, channel, False, f"vault: {exc}")
            return {"ok": False, "status_code": None, "error": str(exc)}
        url = secret.get("url", "")
        if not url:
            self._audit(asset_id, channel, False, "no webhook URL configured")
            return {"ok": False, "status_code": None, "error": "no webhook URL configured"}
        asset_name = asset.name if asset else (
            "Oxpecker 自身" if asset_id == _SYSTEM_ASSET_ID else "")
        try:
            headers = json.loads(secret.get("headers", "") or "{}")
            if not isinstance(headers, dict):
                headers = {}
        except json.JSONDecodeError:
            headers = {}
        try:
            body = render_body(channel, alert,
                               asset_name=asset_name, hmi_url=hmi_url)
        except OxError as exc:
            self._audit(asset_id, channel, False, str(exc))
            return {"ok": False, "status_code": None, "error": str(exc)}

        last_error = ""
        status_code: int | None = None
        async with httpx.AsyncClient(timeout=channel.timeout_s) as client:
            for attempt in range(1 + len(_RETRY_DELAYS_S)):
                try:
                    resp = await client.post(
                        url, content=body.encode("utf-8"),
                        headers={"Content-Type": "application/json", **headers})
                    status_code = resp.status_code
                    if 200 <= resp.status_code < 300:
                        self._audit(asset_id, channel, True, f"HTTP {resp.status_code}")
                        return {"ok": True, "status_code": status_code, "error": ""}
                    last_error = f"HTTP {resp.status_code}"
                except (httpx.HTTPError, OSError) as exc:
                    last_error = f"{type(exc).__name__}: {exc}"
                if attempt < len(_RETRY_DELAYS_S):
                    await asyncio.sleep(_RETRY_DELAYS_S[attempt])
        self._audit(asset_id, channel, False, last_error)
        return {"ok": False, "status_code": status_code, "error": last_error}

    def _audit(self, asset_id: str, channel: NotificationChannelSpec,
               ok: bool, detail: str) -> None:
        try:
            log_run_event(self.store, asset_id, "notify", "ok" if ok else "failed",
                          actor="system", reason=channel.id, detail=detail[:200])
        except OSError as exc:
            logger.error("notify audit write failed for {a}: {e}", a=asset_id, e=exc)
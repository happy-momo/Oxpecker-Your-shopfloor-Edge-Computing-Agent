"""Notification channel configuration APIs (v0.11).

The outbound alert webhook is the product's push outlet — the night shift
does not watch the HMI. Channels are configured LIVE from the Settings page
following the exact connector-configuration discipline:

  * configuration_lock serializes read→modify→write of the config JSON
  * secrets (URL with embedded token, auth headers) go to the CredentialVault
    under ``notify-{id}`` and are NEVER echoed back (masked host only)
  * every mutation lands in the runlog (kind="notify_config", actor="hmi")
  * a test-send button gives immediate, honest delivery feedback
"""

from __future__ import annotations

import ipaddress
import json
from typing import Any
from urllib.parse import urlparse

from fastapi import APIRouter, Request
from loguru import logger
from pydantic import BaseModel, Field

from ..config.loader import notification_channel_from_dict
from ..config.model import NotificationChannelSpec
from ..core.runlog import log_run_event
from ..errors import OxError, _MSG
from .deps import AppState
from .router_configuration import _read_raw, _write_raw
from .schemas import fail, ok

router = APIRouter(prefix="/api", tags=["notifications"])

_SECRET_PREFIX = "notify-"


async def _state(request: Request) -> AppState:
    return request.app.state.edge


class ChannelInput(BaseModel):
    id: str
    name: str
    enabled: bool = True
    min_level: str = "critical"
    assets: list[str] = Field(default_factory=list)
    subjects: list[str] = Field(default_factory=list)
    template: str = Field(default="", max_length=8192)
    timeout_s: float = 10.0
    cooldown_s: int = 300
    # secret material — write-only; empty on update keeps the stored values
    url: str = ""
    headers: dict[str, str] = Field(default_factory=dict)


def _validate_url(url: str) -> None:
    """http(s) + no embedded credentials/fragment + no link-local targets.

    The query string IS allowed (DingTalk's access_token lives there) — the
    whole URL is treated as a secret and stored in the vault, never in the
    config JSON or an API response.
    """
    parsed = urlparse(url)
    if len(url) > 2048 or parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise OxError("notify_url_invalid")
    try:
        port = parsed.port
    except ValueError as exc:
        raise OxError("notify_url_invalid") from exc
    if port is not None and not 1 <= port <= 65535:
        raise OxError("notify_url_invalid")
    if parsed.username or parsed.password or parsed.fragment:
        raise OxError("notify_url_parts")
    if parsed.hostname.lower() == "metadata.google.internal":
        raise OxError("notify_url_target")
    try:
        address = ipaddress.ip_address(parsed.hostname)
    except ValueError:
        address = None
    if address and (address.is_link_local or address.is_unspecified or address.is_multicast):
        raise OxError("notify_url_target")


def _validate_headers(headers: dict[str, str]) -> dict[str, str]:
    cleaned: dict[str, str] = {}
    for name, value in headers.items():
        if not name.strip() or not value or len(name) > 256 or len(value) > 4096 \
                or "\r" in name or "\n" in name or "\r" in value or "\n" in value:
            raise OxError("notify_header_invalid")
        cleaned[name.strip()] = value
    return cleaned


def _channel_record(state: AppState, channel: NotificationChannelSpec) -> dict[str, Any]:
    """Public shape: routing fields verbatim + masked secret presence."""
    url_masked = ""
    secret_configured = False
    if channel.secret_ref:
        try:
            secret = state.credential_vault.get(channel.secret_ref)
            url = secret.get("url", "")
            if url:
                secret_configured = True
                parsed = urlparse(url)
                # host only — path/query may carry the access_token
                url_masked = f"{parsed.scheme}://{parsed.hostname}/…****"
        except (KeyError, RuntimeError, ValueError):
            pass  # locked/missing vault: report unconfigured, never raise on read
    return {
        **channel.to_dict(),
        "url_masked": url_masked,
        "secret_configured": secret_configured,
    }


def _audit(state: AppState, reason: str) -> None:
    try:
        log_run_event(state.store, "", "notify_config", "ok", actor="hmi", reason=reason)
    except OSError as exc:
        logger.error("notification config audit write failed: {e}", e=exc)


def _spec_from_body(state: AppState, body: ChannelInput, secret_ref: str) -> NotificationChannelSpec:
    spec = notification_channel_from_dict({
        "id": body.id, "name": body.name, "enabled": body.enabled,
        "min_level": body.min_level, "assets": body.assets,
        "subjects": body.subjects, "template": body.template,
        "timeout_s": body.timeout_s, "cooldown_s": body.cooldown_s,
        "secret_ref": secret_ref,
    })
    # "_system" is the reserved self-monitor pseudo-asset — same exemption
    # as the loader path (both validation sites must stay in sync).
    from ..core.selfmon import SYSTEM_ASSET_ID
    unknown = (set(spec.assets) - {a.asset_id for a in state.config.assets}
               - {SYSTEM_ASSET_ID})
    if unknown:
        raise OxError("notify_assets_unknown", ids=", ".join(sorted(unknown)))
    return spec


@router.get("/notifications")
async def list_channels(request: Request) -> Any:
    state = await _state(request)
    return ok(data={
        "channels": [_channel_record(state, c) for c in state.config.notification_channels],
        "credential_store_available": state.credential_vault.available,
    })


@router.post("/notifications")
async def create_channel(request: Request, body: ChannelInput) -> Any:
    state = await _state(request)
    if not body.url:
        return fail(_MSG["notify_url_required"], status=400, code="notify_url_required")
    try:
        _validate_url(body.url)
        headers = _validate_headers(body.headers)
        spec = _spec_from_body(state, body, secret_ref=f"{_SECRET_PREFIX}{body.id}")
    except (OxError, ValueError) as exc:
        return fail(str(exc), status=400, code=getattr(exc, "code", None))
    async with state.configuration_lock:
        if any(c.id == spec.id for c in state.config.notification_channels):
            return fail(_MSG["notify_id_exists"], status=409, code="notify_id_exists")
        try:
            state.credential_vault.put(spec.secret_ref,
                                       {"url": body.url, "headers": json.dumps(headers)})
            raw = _read_raw(state)
            raw.setdefault("notification_channels", [])
            raw["notification_channels"].append(spec.to_dict())
            _write_raw(state, raw)
        except (RuntimeError, ValueError, OSError) as exc:
            return fail(str(exc), status=400, code=getattr(exc, "code", None))
        state.config.notification_channels.append(spec)
        _audit(state, f"channel created: {spec.id}")
    return ok(data={"id": spec.id})


@router.put("/notifications/{channel_id}")
async def update_channel(request: Request, channel_id: str, body: ChannelInput) -> Any:
    state = await _state(request)
    if channel_id != body.id:
        return fail("URL channel ID does not match the body", status=400,
                    code="notify_id_mismatch")
    try:
        if body.url:
            _validate_url(body.url)
        headers = _validate_headers(body.headers)
    except (OxError, ValueError) as exc:
        return fail(str(exc), status=400, code=getattr(exc, "code", None))
    async with state.configuration_lock:
        old = next((c for c in state.config.notification_channels if c.id == channel_id), None)
        if old is None:
            return fail(_MSG["notify_unknown_channel"], status=404,
                        code="notify_unknown_channel")
        try:
            spec = _spec_from_body(state, body, secret_ref=old.secret_ref
                                   or f"{_SECRET_PREFIX}{channel_id}")
            if body.url or headers:
                # merge over the stored secret: an update without url keeps
                # the saved one (the HMI never receives the plaintext)
                try:
                    existing = state.credential_vault.get(old.secret_ref) if old.secret_ref else {}
                except KeyError:
                    existing = {}
                merged = {
                    "url": body.url or existing.get("url", ""),
                    "headers": json.dumps(headers) if headers else existing.get("headers", "{}"),
                }
                if not merged["url"]:
                    return fail(_MSG["notify_url_required"], status=400,
                                code="notify_url_required")
                state.credential_vault.put(spec.secret_ref, merged)
            raw = _read_raw(state)
            channels = raw.setdefault("notification_channels", [])
            raw["notification_channels"] = [
                spec.to_dict() if c.get("id") == channel_id else c for c in channels
            ]
            _write_raw(state, raw)
        except (OxError, ValueError) as exc:
            return fail(str(exc), status=400, code=getattr(exc, "code", None))
        except (RuntimeError, OSError) as exc:
            return fail(str(exc), status=400, code=getattr(exc, "code", None))
        index = state.config.notification_channels.index(old)
        state.config.notification_channels[index] = spec
        _audit(state, f"channel updated: {channel_id}")
    return ok(data={"id": channel_id})


@router.delete("/notifications/{channel_id}")
async def delete_channel(request: Request, channel_id: str) -> Any:
    state = await _state(request)
    async with state.configuration_lock:
        old = next((c for c in state.config.notification_channels if c.id == channel_id), None)
        if old is None:
            return fail(_MSG["notify_unknown_channel"], status=404,
                        code="notify_unknown_channel")
        try:
            raw = _read_raw(state)
            raw["notification_channels"] = [
                c for c in raw.get("notification_channels", []) if c.get("id") != channel_id
            ]
            _write_raw(state, raw)
        except (RuntimeError, ValueError, OSError) as exc:
            return fail(str(exc), status=400, code=getattr(exc, "code", None))
        state.config.notification_channels = [
            c for c in state.config.notification_channels if c.id != channel_id
        ]
        warnings: list[str] = []
        if old.secret_ref:
            try:
                state.credential_vault.delete(old.secret_ref)
            except (RuntimeError, ValueError, OSError) as exc:
                logger.warning("orphaned notification secret could not be removed: {e}", e=exc)
                warnings.append("Webhook secret could not be cleaned up; check the vault")
        _audit(state, f"channel removed: {channel_id}")
    return ok(data={"deleted": True, "warnings": warnings})


@router.post("/notifications/{channel_id}/test")
async def test_channel(request: Request, channel_id: str) -> Any:
    """Send one sample alert through the channel — immediate honest feedback."""
    state = await _state(request)
    channel = next((c for c in state.config.notification_channels if c.id == channel_id), None)
    if channel is None:
        return fail(_MSG["notify_unknown_channel"], status=404,
                    code="notify_unknown_channel")
    result = await state.notifier.send_test(channel)
    return ok(data=result)
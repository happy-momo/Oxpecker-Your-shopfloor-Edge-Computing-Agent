"""OPC UA client with periodic reads and a bounded time-window buffer.

P3: OpcUaSource now derives from PollingSource (ingest/base.py), which owns
the background poll loop / bounded deque / pull draining once shared with
Modbus. The connector keeps only its protocol-specific parts: endpoint
validation, security config, session open/close, and one-node-set reads with
device SourceTimestamp semantics (clock-domain behavior unchanged).
"""

from __future__ import annotations

import asyncio
import ipaddress
import math
from datetime import datetime, UTC
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from asyncua import Client, ua
from asyncua.crypto.security_policies import SecurityPolicyBasic256Sha256
from asyncua.ua.uaerrors import UaStringParsingError

from ..config.model import SourceKind, SourceSpec
from .base import PollingSource, Sample

_SECURITY_MODES = {
    "sign": ua.MessageSecurityMode.Sign,
    "sign_and_encrypt": ua.MessageSecurityMode.SignAndEncrypt,
}


class OpcUaSource(PollingSource):
    """Poll configured OPC UA nodes at the asset sampling interval."""

    kind = SourceKind.OPCUA.value

    def __init__(self, spec: SourceSpec):
        super().__init__(spec)
        parsed = urlparse(spec.url)
        if parsed.scheme != "opc.tcp" or not parsed.hostname:
            raise ValueError("OPC UA 地址必须是有效的 opc.tcp:// URL")
        if parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError("OPC UA 地址不能包含凭据、查询参数或片段")
        if parsed.port is not None and not 1 <= parsed.port <= 65535:
            raise ValueError("OPC UA 地址端口无效")
        if parsed.hostname.lower() == "metadata.google.internal":
            raise ValueError("OPC UA 地址不允许指向云元数据服务")
        try:
            address = ipaddress.ip_address(parsed.hostname)
        except ValueError:
            address = None
        if address and (
            address.is_link_local or address.is_unspecified or address.is_multicast
        ):
            raise ValueError("OPC UA 地址不允许使用链路本地、未指定或组播地址")

        params = spec.params
        node_map = params.get("node_map", {})
        if not isinstance(node_map, dict) or not node_map:
            raise ValueError("OPC UA 节点映射不能为空")
        if any(
            not isinstance(metric, str)
            or not isinstance(node_id, str)
            or not node_id.strip()
            for metric, node_id in node_map.items()
        ):
            raise ValueError("OPC UA 节点映射必须是指标键到 NodeId 的字符串映射")
        self._nodes = {metric: node_id.strip() for metric, node_id in node_map.items()}
        try:
            for node_id in self._nodes.values():
                ua.NodeId.from_string(node_id)
        except (ValueError, UaStringParsingError) as exc:
            raise ValueError("OPC UA NodeId 格式无效") from exc

        self._poll_interval_s = spec.poll_interval_s
        if not math.isfinite(self._poll_interval_s) or not 0.1 <= self._poll_interval_s <= 3600:
            raise ValueError("OPC UA 采集间隔须在 0.1 到 3600 秒之间")
        self._timeout_s = float(params.get("timeout_s", 10))
        if not math.isfinite(self._timeout_s) or not 1 <= self._timeout_s <= 30:
            raise ValueError("OPC UA 连接超时须在 1 到 30 秒之间")

        self._security_mode = str(params.get("security_mode", "none"))
        if self._security_mode not in {"none", *_SECURITY_MODES}:
            raise ValueError("OPC UA 安全模式无效")
        self._certificate = str(params.get("client_certificate", ""))
        self._private_key = str(params.get("client_private_key", ""))
        self._server_certificate = str(params.get("server_certificate", ""))
        if self._security_mode == "none":
            if any((self._certificate, self._private_key, self._server_certificate)) \
                    or spec.credentials.get("private_key_password"):
                raise ValueError("OPC UA 无安全模式不能配置证书路径")
        else:
            if not all((self._certificate, self._private_key, self._server_certificate)):
                raise ValueError("OPC UA 安全连接需要客户端证书、私钥和可信服务器证书")
            for path in (self._certificate, self._private_key, self._server_certificate):
                if not Path(path).is_file():
                    raise ValueError("OPC UA 证书路径必须指向可读取的现有文件")
            try:
                for path in (self._certificate, self._private_key, self._server_certificate):
                    with Path(path).open("rb") as file:
                        if not file.read(1):
                            raise ValueError("OPC UA 证书和私钥文件不能为空")
            except ValueError:
                raise
            except OSError as exc:
                raise ValueError("OPC UA 客户端私钥不可读取") from exc

        credentials = spec.credentials
        if set(credentials) - {"username", "password", "private_key_password"}:
            raise ValueError("OPC UA 凭据类型无效")
        username = credentials.get("username")
        password = credentials.get("password")
        if (username is None) != (password is None) or (
            username is not None
            and (
                not username
                or not password
                or any(
                    len(value) > 4096 or "\r" in value or "\n" in value
                    for value in (username, password)
                )
            )
        ):
            raise ValueError("OPC UA 用户名和密码必须同时有效填写")
        if username and self._security_mode == "none":
            raise ValueError("OPC UA 用户名密码认证必须使用签名或签名加密安全连接")

        self._endpoint = spec.url
        self._username = username
        self._password = password

    async def _open_session(self) -> Client:
        """Open one secure/anonym session; the poll loop owns it until it dies."""
        client = Client(self._endpoint, timeout=self._timeout_s)
        if self._security_mode != "none":
            await client.set_security(
                SecurityPolicyBasic256Sha256,
                self._certificate,
                self._private_key,
                private_key_password=self.spec.credentials.get("private_key_password"),
                server_certificate=self._server_certificate,
                mode=_SECURITY_MODES[self._security_mode],
            )
        if self._username and self._password:
            client.set_user(self._username)
            client.set_password(self._password)
        await client.connect()
        return client

    async def _close_session(self, session: Client) -> None:
        try:
            await session.disconnect()
        except Exception:  # noqa: BLE001 — close is best-effort
            pass

    async def _read_one_sample(self, session: Client) -> Sample:
        # P1 (v0.8.7) single-node fault isolation: one dead/misconfigured node
        # used to raise out of _read_one_sample, which the poll loop treats as a
        # CONNECTION failure — session torn down, backoff, and a fully empty
        # window even though the other nodes answered fine. Now a failing node
        # is skipped and recorded in the sample's "metric_errors"; only a
        # total read failure (no node produced a usable value+timestamp)
        # still raises so the reconnect machinery sees a real outage.
        values: dict[str, Any] = {}
        timestamps: list[datetime] = []
        errors: list[str] = []
        for metric, node_id in self._nodes.items():
            try:
                data_value = await session.get_node(node_id).read_data_value()
                if not data_value.StatusCode.is_good():
                    raise RuntimeError(
                        f"bad status 0x{data_value.StatusCode.value():08X}")
                value = data_value.Value.Value
                if (
                    isinstance(value, bool)
                    or not isinstance(value, (int, float))
                    or not math.isfinite(value)
                ):
                    raise ValueError("value is not a finite number")
                if data_value.SourceTimestamp is None:
                    raise ValueError("node has no source timestamp")
                timestamp = data_value.SourceTimestamp
                if timestamp.tzinfo is None:
                    timestamp = timestamp.replace(tzinfo=UTC)
                timestamps.append(timestamp.astimezone(UTC))
                values[metric] = value
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 — isolate per-node faults
                errors.append(f"{metric}: {type(exc).__name__}")
        if not timestamps:
            raise RuntimeError(
                f"OPC UA node read failed for all mapped nodes: {', '.join(errors)}")
        sample: Sample = {"ts": max(timestamps).isoformat(), **values}
        if errors:
            sample["metric_errors"] = errors
        return sample


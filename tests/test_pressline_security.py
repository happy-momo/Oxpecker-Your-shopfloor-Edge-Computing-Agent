"""Real encrypted network paths for the press-line simulator.

Certificates are generated per test session in pytest's temporary directory;
no private keys or trust exceptions are persisted in the repository.
"""
from __future__ import annotations

import asyncio
import ipaddress
import socket
import ssl
from datetime import UTC, datetime, timedelta
from pathlib import Path

import aiohttp
import pytest
import pytest_asyncio
from asyncua.crypto.cert_gen import setup_self_signed_certificate
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from conftest import collect_window
from oxpecker.config.model import SourceKind, SourceSpec
from oxpecker.ingest.opcua import OpcUaSource
from simulation.pressline.model import PressLineModel
from simulation.pressline.rest_server import PressLineRestServer
from simulation.pressline.server import PressLineServer, node_id_for


def _free_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return int(listener.getsockname()[1])


# session loop scope matches the session fixture scope — pytest-asyncio's
# function-scoped default runner cannot serve a session-scoped async fixture
@pytest_asyncio.fixture(scope="session", loop_scope="session")
async def simulator_certificates(
        tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    directory = tmp_path_factory.mktemp("pressline-certificates")

    async def generate() -> dict[str, Path]:
        paths = {name: directory / name for name in (
            "server_key.pem", "server_cert.der",
            "client_key.pem", "client_cert.der",
        )}
        names = {"countryName": "CN", "organizationName": "oxpecker-test"}
        # asyncua's client URI is part of its certificate identity. The
        # simulator deliberately trusts these self-signed test identities.
        await setup_self_signed_certificate(
            paths["server_key.pem"], paths["server_cert.der"],
            "urn:freeopcua:python:server", socket.gethostname(),
            [ExtendedKeyUsageOID.SERVER_AUTH], names)
        await setup_self_signed_certificate(
            paths["client_key.pem"], paths["client_cert.der"],
            "urn:example.org:FreeOpcUa:opcua-asyncio", socket.gethostname(),
            [ExtendedKeyUsageOID.CLIENT_AUTH], names)
        return paths

    return await generate()


@pytest.fixture
def https_certificate(tmp_path: Path) -> tuple[Path, Path]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")])
    now = datetime.now(UTC)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([
            x509.IPAddress(ipaddress.ip_address("127.0.0.1")),
        ]), critical=False)
        .sign(key, hashes.SHA256())
    )
    cert_path = tmp_path / "https-cert.pem"
    key_path = tmp_path / "https-key.pem"
    cert_path.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ))
    return cert_path, key_path


async def test_opcua_sign_and_encrypt_pulls_real_samples(
        simulator_certificates: dict[str, Path]) -> None:
    certificates = simulator_certificates
    server = PressLineServer(
        model=PressLineModel(scenario="healthy", seed=42),
        port=_free_port(),
        certificate=str(certificates["server_cert.der"]),
        private_key=str(certificates["server_key.pem"]),
    )
    await server.start()
    source = OpcUaSource(SourceSpec(
        kind=SourceKind.OPCUA,
        asset_id="press_op20",
        url=server.endpoint,
        poll_interval_s=0.2,
        params={
            "timeout_s": 10,
            "security_mode": "sign_and_encrypt",
            "client_certificate": str(certificates["client_cert.der"]),
            "client_private_key": str(certificates["client_key.pem"]),
            "server_certificate": str(certificates["server_cert.der"]),
            "node_map": {"slide_vibration": node_id_for(
                "OP20_DrawPress", "SlideVibration")},
        },
    ))
    try:
        rows = await collect_window(source, seconds=2.0)
        assert len(rows) >= 5
        assert all(0 < row["slide_vibration"] < 10 for row in rows)
        assert all(datetime.fromisoformat(row["ts"]).tzinfo is not None
                   for row in rows)
    finally:
        await source.aclose()
        await server.stop()


@pytest.mark.parametrize("protocol", ["opcua", "rest"])
async def test_security_requires_certificate_and_key(protocol: str) -> None:
    model = PressLineModel(scenario="healthy", seed=42)
    if protocol == "opcua":
        server = PressLineServer(model=model, port=_free_port(),
                                 certificate="server.der")
    else:
        server = PressLineRestServer(model=model, port=_free_port(),
                                     ssl_certfile="server.pem")
    with pytest.raises(ValueError, match="must be set together"):
        await server.start()


async def test_rest_tls_serves_samples_and_rejects_untrusted_client(
        https_certificate: tuple[Path, Path]) -> None:
    cert_path, key_path = https_certificate
    server = PressLineRestServer(
        model=PressLineModel(scenario="healthy", seed=42),
        port=_free_port(), api_key="sim-secret",
        ssl_certfile=str(cert_path), ssl_keyfile=str(key_path),
    )
    await server.start()
    trust = ssl.create_default_context(cafile=str(cert_path))
    params = {
        "start": (datetime.now(UTC) - timedelta(seconds=5)).isoformat(),
        "end": (datetime.now(UTC) + timedelta(seconds=1)).isoformat(),
    }
    try:
        await asyncio.sleep(1.5)
        async with aiohttp.ClientSession() as session:
            with pytest.raises(aiohttp.ClientConnectorCertificateError):
                await session.get(server.samples_url("press_op20"), params=params)
            async with session.get(
                    server.samples_url("press_op20"), params=params,
                    headers={"X-API-Key": "sim-secret"}, ssl=trust) as response:
                assert response.status == 200
                rows = (await response.json())["data"]
                assert rows
                assert all("slide_vibration" in row for row in rows)
    finally:
        await server.stop()
